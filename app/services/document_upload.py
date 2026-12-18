"""One-shot, local-only document upload analysis for wizard step 7.

This service implements the user-confirmed upload boundary:

* the browser sends selected local documents to this (local) RAG Planner
  service as ``multipart/form-data``;
* the upload is copied into an isolated temporary directory under generic
  names (original filenames never touch disk) and analyzed by the existing
  offline analyzer in an **isolated child process** with a hard overall
  timeout; the child can be terminated without affecting the API process;
* the analyzer never makes network calls, never writes into the input
  directory and never returns document text;
* the resulting DocumentProfile is validated and imported through the existing
  immutable stage-5 import service, which bumps the draft revision, keeps
  manual corrections separate from measured values and marks old snapshots
  stale;
* the temporary originals and analyzer work files are deleted immediately in
  every case. No document content, original filename, raw path or analyzer
  stderr is persisted or returned.

The server never reads an arbitrary server-side directory for this feature.
"""

from __future__ import annotations

import logging
import multiprocessing
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Mapping, Sequence

from app.core.config import project_root
from app.core.document_profile_validation import (
    DocumentProfileValidationError,
    parse_document_profile_json,
)
from app.core.errors import (
    DOCUMENT_ANALYSIS_FAILED_ERROR_CODE,
    DOCUMENT_ANALYSIS_TIMEOUT_ERROR_CODE,
    DOCUMENT_UPLOAD_BUSY_ERROR_CODE,
    DOCUMENT_UPLOAD_INVALID_ERROR_CODE,
    WIZARD_OPERATION_FAILED_ERROR_CODE,
)
from app.core.upload_limits import (
    DOCUMENT_UPLOAD_ALLOWED_EXTENSIONS,
    DOCUMENT_UPLOAD_MAX_FILES,
    DOCUMENT_UPLOAD_MAX_FILE_BYTES,
    DOCUMENT_UPLOAD_MAX_TOTAL_BYTES,
)
from app.services import document_analysis

__all__ = [
    "ANALYSIS_CONCURRENCY",
    "ANALYSIS_TIMEOUT_SECONDS",
    "DEFAULT_SEED",
    "DocumentUploadError",
    "UploadOptions",
    "UploadedDocument",
    "analyze_uploaded_documents",
    "parse_upload_options",
]

logger = logging.getLogger("rag_planner.document_upload")

ANALYZER_SCRIPT = project_root() / "tools" / "analyze_documents.py"

#: Overall hard timeout for one upload batch (the analyzer also enforces a
#: per-file parse timeout; the outer limit also covers child process startup).
ANALYSIS_TIMEOUT_SECONDS = 300.0
ANALYSIS_PER_FILE_TIMEOUT_SECONDS = 20.0
#: At most this many upload batches may run the analyzer at the same time.
ANALYSIS_CONCURRENCY = 2
_ANALYSIS_SLOTS = threading.BoundedSemaphore(ANALYSIS_CONCURRENCY)

DEFAULT_SEED = 20261215
DEFAULT_SOURCE_LABEL = "uploaded_documents"
DEFAULT_REPRESENTATIVENESS = "temporary_sample"
DEFAULT_STRATEGY = "full"

#: Optional override used by tests to keep temporary uploads inside a known
#: directory. Production leaves this as ``None`` (system temp directory).
UPLOAD_TEMP_PARENT: Path | None = None

_PROFILE_MAX_BYTES = 4 * 1024 * 1024
_COPY_CHUNK_BYTES = 1024 * 1024
_SEED_RE = re.compile(r"^[0-9]{1,10}$")
_SECRET_LIKE_RE = re.compile(
    r"(?i)(api[_ -]?key|secret|password|passwd|token|sk-[a-z0-9]{8,}|bearer)"
)
_SOURCE_LABEL_RE = re.compile(r'^[^\s/\\:*?"<>|][^/\\:*?"<>|\r\n\t]{0,63}$')
_REPRESENTATIVENESS_VALUES = frozenset(
    {"covers_main_types", "partial_types", "temporary_sample", "unknown"}
)
_STRATEGY_VALUES = frozenset({"full", "stratified"})
_SAFE_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MAX_SEED = 2_147_483_647


@dataclass(frozen=True)
class UploadedDocument:
    """One uploaded document handed to the service (browser file-like)."""

    filename: str
    stream: BinaryIO
    size: int | None = None


@dataclass(frozen=True)
class UploadOptions:
    """Validated analyzer options for one upload batch."""

    source_label: str = DEFAULT_SOURCE_LABEL
    representativeness: str = DEFAULT_REPRESENTATIVENESS
    strategy: str = DEFAULT_STRATEGY
    seed: int = DEFAULT_SEED


class DocumentUploadError(Exception):
    """Safe, client-facing upload/analysis error."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = dict(details) if details else None


def _invalid(message: str, details: Mapping[str, Any] | None = None) -> DocumentUploadError:
    return DocumentUploadError(
        422, DOCUMENT_UPLOAD_INVALID_ERROR_CODE, message, details
    )


def _too_large(details: Mapping[str, Any] | None = None) -> DocumentUploadError:
    merged: dict[str, Any] = {
        "max_files": DOCUMENT_UPLOAD_MAX_FILES,
        "max_file_bytes": DOCUMENT_UPLOAD_MAX_FILE_BYTES,
        "max_total_bytes": DOCUMENT_UPLOAD_MAX_TOTAL_BYTES,
    }
    if details:
        merged.update(details)
    return DocumentUploadError(
        413, "payload_too_large", "Uploaded documents exceed the size limit.", merged
    )


def _internal(message: str = "Document upload analysis failed.") -> DocumentUploadError:
    return DocumentUploadError(
        500, WIZARD_OPERATION_FAILED_ERROR_CODE, message
    )


def _validate_source_label(value: str) -> str:
    if (
        not isinstance(value, str)
        or not _SOURCE_LABEL_RE.match(value)
        or ".." in value
        or not value.strip(". ")
        or _SECRET_LIKE_RE.search(value)
    ):
        raise _invalid(
            "source_label must be a short, path-free, non-secret label.",
            {"field": "source_label"},
        )
    return value


def parse_upload_options(fields: Mapping[str, str]) -> UploadOptions:
    """Validate optional multipart form fields; unknown keys are rejected."""
    allowed = {"source_label", "representativeness", "strategy", "seed"}
    for key in fields:
        if key not in allowed:
            raise _invalid("Unknown upload form field.", {"field": str(key)[:64]})

    source_label = fields.get("source_label", DEFAULT_SOURCE_LABEL)
    if not isinstance(source_label, str) or not source_label.strip():
        raise _invalid(
            "source_label must be a short, path-free, non-secret label.",
            {"field": "source_label"},
        )
    source_label = _validate_source_label(source_label.strip())

    representativeness = fields.get(
        "representativeness", DEFAULT_REPRESENTATIVENESS
    )
    if representativeness not in _REPRESENTATIVENESS_VALUES:
        raise _invalid(
            "representativeness is not an allowed value.",
            {"field": "representativeness"},
        )

    strategy = fields.get("strategy", DEFAULT_STRATEGY)
    if strategy not in _STRATEGY_VALUES:
        raise _invalid("strategy is not an allowed value.", {"field": "strategy"})

    raw_seed = fields.get("seed")
    if raw_seed is None:
        seed = DEFAULT_SEED
    else:
        if not isinstance(raw_seed, str) or not _SEED_RE.match(raw_seed):
            raise _invalid("seed must be a non-negative integer.", {"field": "seed"})
        seed = int(raw_seed)
        if seed > _MAX_SEED:
            raise _invalid("seed is outside the allowed range.", {"field": "seed"})

    return UploadOptions(
        source_label=source_label,
        representativeness=representativeness,
        strategy=strategy,
        seed=seed,
    )


def _basename(filename: str) -> str:
    if not isinstance(filename, str):
        raise _invalid("Every uploaded file needs a filename.", {"field": "files"})
    normalized = filename.replace("\\", "/")
    name = normalized.rsplit("/", 1)[-1]
    if not name or name in {".", ".."} or "\x00" in name or len(name) > 255:
        raise _invalid("An uploaded filename is not valid.", {"field": "files"})
    return name


def _extension(filename: str) -> str:
    name = _basename(filename)
    if "." not in name:
        raise _invalid(
            "An uploaded file has an unsupported or missing extension.",
            {"field": "files", "reason": "unsupported_extension"},
        )
    extension = name.rsplit(".", 1)[-1].lower()
    if extension not in DOCUMENT_UPLOAD_ALLOWED_EXTENSIONS:
        raise _invalid(
            "An uploaded file has an unsupported or missing extension.",
            {"field": "files", "reason": "unsupported_extension"},
        )
    return extension


def _validate_uploads(uploads: Sequence[UploadedDocument]) -> list[str]:
    if not uploads:
        raise _invalid("At least one document is required.", {"field": "files"})
    if len(uploads) > DOCUMENT_UPLOAD_MAX_FILES:
        raise _too_large({"file_count": len(uploads)})
    extensions: list[str] = []
    declared_total = 0
    for document in uploads:
        if not isinstance(document, UploadedDocument):
            raise _invalid("Uploaded document is not valid.", {"field": "files"})
        extensions.append(_extension(document.filename))
        if document.size is not None:
            if isinstance(document.size, bool) or not isinstance(document.size, int):
                raise _invalid("Uploaded file size is not valid.", {"field": "files"})
            if document.size > DOCUMENT_UPLOAD_MAX_FILE_BYTES:
                raise _too_large()
            declared_total += document.size
            if declared_total > DOCUMENT_UPLOAD_MAX_TOTAL_BYTES:
                raise _too_large({"total_bytes": declared_total})
    return extensions


def _copy_uploads(
    uploads: Sequence[UploadedDocument],
    extensions: Sequence[str],
    input_dir: Path,
) -> tuple[list[Path], int]:
    paths: list[Path] = []
    total = 0
    for index, (document, extension) in enumerate(zip(uploads, extensions), start=1):
        target = input_dir / f"{index:04d}.{extension}"
        try:
            document.stream.seek(0)
        except (AttributeError, OSError, ValueError):
            pass
        file_bytes = 0
        with target.open("xb") as handle:
            while True:
                chunk = document.stream.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                file_bytes += len(chunk)
                total += len(chunk)
                if file_bytes > DOCUMENT_UPLOAD_MAX_FILE_BYTES or total > DOCUMENT_UPLOAD_MAX_TOTAL_BYTES:
                    raise _too_large({"total_bytes": total})
                handle.write(chunk)
        paths.append(target)
    return paths, total


def _analyzer_argv(
    input_paths: Sequence[Path],
    output_path: Path,
    work_dir: Path,
    options: UploadOptions,
) -> list[str]:
    args: list[str] = []
    for path in input_paths:
        args.extend(["--input", str(path)])
    args.extend(
        [
            "--output",
            str(output_path),
            "--workdir",
            str(work_dir),
            "--strategy",
            options.strategy,
            "--seed",
            str(options.seed),
            "--source-label",
            options.source_label,
            "--representativeness",
            options.representativeness,
            "--max-selected-files",
            str(DOCUMENT_UPLOAD_MAX_FILES),
            "--max-file-size-bytes",
            str(DOCUMENT_UPLOAD_MAX_FILE_BYTES),
            "--max-total-bytes",
            str(DOCUMENT_UPLOAD_MAX_TOTAL_BYTES),
            "--max-depth",
            "0",
            "--parse-timeout-seconds",
            str(ANALYSIS_PER_FILE_TIMEOUT_SECONDS),
            "--max-scan-entries",
            str(max(64, DOCUMENT_UPLOAD_MAX_FILES + 1)),
        ]
    )
    return args


def _safe_stderr_code(raw: bytes) -> str:
    text = (raw or b"")[:4096].decode("utf-8", errors="replace")
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        match = re.search(r'"code"\s*:\s*"([a-z][a-z0-9_]{0,63})"', line)
        if match:
            return match.group(1)
        if _SAFE_REASON_RE.match(line):
            return line[:64]
        break
    return "analysis_failed"


def _run_analyzer(
    input_paths: Sequence[Path],
    output_path: Path,
    work_dir: Path,
    options: UploadOptions,
) -> None:
    if not ANALYZER_SCRIPT.is_file():
        raise _internal()
    argv = _analyzer_argv(input_paths, output_path, work_dir, options)
    stderr_path = work_dir / "analyzer_stderr.txt"
    from app.services import document_upload_worker

    ctx = multiprocessing.get_context("spawn")
    process = ctx.Process(
        target=document_upload_worker.run_analyzer,
        args=(argv, str(stderr_path)),
    )
    try:
        process.start()
    except OSError:
        logger.warning("document_upload_analysis_spawn_failed")
        raise _internal() from None
    try:
        process.join(ANALYSIS_TIMEOUT_SECONDS)
    except (KeyboardInterrupt, SystemExit):
        process.terminate()
        process.join(5)
        raise
    if process.is_alive():
        process.terminate()
        process.join(5)
        if process.is_alive():
            process.kill()
            process.join(5)
        logger.warning("document_upload_analysis_timeout")
        raise DocumentUploadError(
            504,
            DOCUMENT_ANALYSIS_TIMEOUT_ERROR_CODE,
            "Document analysis timed out; the temporary uploads were discarded.",
            {"reason": "timeout"},
        ) from None
    if process.exitcode != 0:
        try:
            if stderr_path.is_symlink() or not stderr_path.is_file():
                raw = b""
            else:
                with stderr_path.open("rb") as handle:
                    raw = handle.read(4096)
        except OSError:
            raw = b""
        reason = _safe_stderr_code(raw)
        exit_code = process.exitcode
        logger.warning(
            "document_upload_analysis_failed reason=%s exit_code=%s",
            reason,
            exit_code,
        )
        if exit_code == 2:
            raise DocumentUploadError(
                422,
                DOCUMENT_ANALYSIS_FAILED_ERROR_CODE,
                "The uploaded documents could not be analyzed.",
                {"reason": reason},
            )
        raise _internal()


def _load_profile(output_path: Path):
    try:
        if output_path.is_symlink() or not output_path.is_file():
            raise OSError("profile output is not a regular file")
        if output_path.stat().st_size > _PROFILE_MAX_BYTES:
            raise OSError("profile output is too large")
        data = output_path.read_bytes()
    except OSError:
        raise _internal() from None
    try:
        return parse_document_profile_json(
            data, max_bytes=_PROFILE_MAX_BYTES
        )
    except DocumentProfileValidationError:
        raise _internal() from None


def _remove_tree(root: Path) -> bool:
    for _ in range(3):
        shutil.rmtree(root, ignore_errors=True)
        if not root.exists():
            return True
        time.sleep(0.05)
    if root.exists():
        logger.warning("document_upload_temp_cleanup_failed")
        return False
    return True


def analyze_uploaded_documents(
    db_path: str | Path,
    draft_id: str,
    uploads: Sequence[UploadedDocument],
    *,
    expected_revision: int | None = None,
    options: UploadOptions | None = None,
) -> dict[str, Any]:
    """Analyze uploaded documents once and import their sanitized profile.

    Raises :class:`DocumentUploadError` for upload/analyzer failures and the
    existing wizard/document-analysis errors for draft conflicts. Temporary
    files are removed in a ``finally`` block on every path.
    """
    if options is None:
        options = UploadOptions()
    extensions = _validate_uploads(uploads)

    if not _ANALYSIS_SLOTS.acquire(blocking=False):
        raise DocumentUploadError(
            429,
            DOCUMENT_UPLOAD_BUSY_ERROR_CODE,
            "Another document analysis is running; retry shortly.",
        )
    try:
        return _analyze_locked(
            db_path,
            draft_id,
            uploads,
            extensions,
            expected_revision=expected_revision,
            options=options,
        )
    finally:
        _ANALYSIS_SLOTS.release()


def _analyze_locked(
    db_path: str | Path,
    draft_id: str,
    uploads: Sequence[UploadedDocument],
    extensions: Sequence[str],
    *,
    expected_revision: int | None,
    options: UploadOptions,
) -> dict[str, Any]:
    from app.services import wizard_store as ws

    # Fail early (before copying/analyzing) on missing draft or stale revision;
    # the import itself re-checks atomically.
    current = ws.get_draft(db_path, draft_id)
    if current.get("status") == "submitting":
        raise ws.WizardStateConflictError(draft_id, "submitting")
    if expected_revision is not None and int(current.get("revision", 0)) != expected_revision:
        raise ws.WizardRevisionConflictError(draft_id, int(current.get("revision", 0)))

    parent = str(UPLOAD_TEMP_PARENT) if UPLOAD_TEMP_PARENT is not None else None
    try:
        root = Path(tempfile.mkdtemp(prefix="rag_planner_upload_", dir=parent))
    except OSError:
        raise _internal() from None

    try:
        input_dir = root / "input"
        work_dir = root / "work"
        try:
            input_dir.mkdir(mode=0o700)
            work_dir.mkdir(mode=0o700)
        except OSError:
            raise _internal() from None

        try:
            input_paths, total_bytes = _copy_uploads(uploads, extensions, input_dir)
        except DocumentUploadError:
            raise
        except OSError:
            raise _internal() from None

        output_path = work_dir / "document_profile.json"
        _run_analyzer(input_paths, output_path, work_dir, options)
        profile = _load_profile(output_path)

        try:
            result = document_analysis.import_document_profile(
                db_path,
                draft_id,
                profile,
                expected_revision=expected_revision,
            )
        except Exception:
            # Store/validation errors are translated by the API layer; never
            # include raw document data or paths in a response.
            raise

        result["upload"] = {
            "file_count": len(uploads),
            "total_bytes": total_bytes,
            "originals_discarded": _remove_tree(root),
        }
        return result
    finally:
        _remove_tree(root)
