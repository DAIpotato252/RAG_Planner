"""Read-only local benchmark document library for the Stage-7 API and page.

The library is a plain folder tree below the project root::

    benchmarks/
      protocols/<document_id>.json
      eval_sets/<document_id>.json
      mappings/<document_id>.json

Documents are loaded exclusively through the strict Stage-7 contract loaders
(byte-size / nesting-depth / duplicate-key / NaN rejection); the API never
accepts a filesystem path, never writes and never follows a symlink out of the
library.  A document id is the file stem and must match
``[A-Za-z0-9][A-Za-z0-9_.-]{0,127}``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.services.benchmark_contracts import (
    BenchmarkContractError,
    load_eval_set,
    load_metric_mapping,
    load_protocol,
)

__all__ = [
    "BenchmarkLibraryError",
    "LIBRARY_KINDS",
    "document_not_found_code",
    "library_dir",
    "list_documents",
    "load_document",
    "summarize_document",
]

LIBRARY_KINDS: tuple[str, ...] = ("protocols", "eval_sets", "mappings")

_FOLDERS: dict[str, str] = {
    "protocols": "protocols",
    "eval_sets": "eval_sets",
    "mappings": "mappings",
}

_NOT_FOUND_CODES: dict[str, str] = {
    "protocols": "protocol_not_found",
    "eval_sets": "eval_set_not_found",
    "mappings": "mapping_not_found",
}

_DOCUMENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_MAX_LIBRARY_DOCUMENTS = 200
_MAX_SKIPPED_DOCUMENTS = 100
_MAX_ISSUES = 10


class BenchmarkLibraryError(Exception):
    """Machine-readable library failure with safe details for API mapping."""

    def __init__(
        self, code: str, message: str, *, details: dict[str, Any] | None = None
    ) -> None:
        self.code = code
        self.message = message
        self.details = dict(details or {})
        super().__init__(f"{code}: {message}")


def _check_kind(kind: str) -> str:
    if kind not in _FOLDERS:
        raise ValueError(f"unknown benchmark library kind: {kind!r}")
    return kind


def document_not_found_code(kind: str) -> str:
    """Return the library failure code used when a document is absent."""
    return _NOT_FOUND_CODES[_check_kind(kind)]


def library_dir(project_root: str | Path, kind: str) -> Path:
    """Return the read-only folder for one document kind."""
    folder = _FOLDERS[_check_kind(kind)]
    return Path(project_root) / "benchmarks" / folder


def _validate_document_id(document_id: str) -> str:
    if not isinstance(document_id, str) or not _DOCUMENT_ID_RE.match(document_id):
        raise BenchmarkLibraryError(
            "document_id_invalid",
            "Benchmark document id must match [A-Za-z0-9][A-Za-z0-9_.-]{0,127}.",
            details={"field": "document_id"},
        )
    return document_id


def _load_model(kind: str, path: Path, document_id: str) -> Any:
    try:
        if kind == "protocols":
            return load_protocol(path)
        if kind == "eval_sets":
            return load_eval_set(path)
        return load_metric_mapping(path)
    except BenchmarkContractError as exc:
        raise BenchmarkLibraryError(
            "document_invalid",
            "Benchmark document failed contract validation.",
            details={
                "document_id": document_id,
                "kind": kind,
                "contract_code": exc.code,
                "issues": [str(issue)[:200] for issue in exc.issues][: _MAX_ISSUES],
            },
        ) from None
    except (OSError, TypeError, ValueError):
        raise BenchmarkLibraryError(
            "document_invalid",
            "Benchmark document could not be loaded as strict JSON.",
            details={"document_id": document_id, "kind": kind},
        ) from None


def _document_path(project_root: str | Path, kind: str, document_id: str) -> Path:
    folder = library_dir(project_root, kind)
    return folder / f"{_validate_document_id(document_id)}.json"


def load_document(
    project_root: str | Path, kind: str, document_id: str
) -> Any:
    """Load one validated library document (protocol, eval set or mapping)."""
    kind = _check_kind(kind)
    path = _document_path(project_root, kind, document_id)
    try:
        if path.is_symlink() or not path.is_file():
            raise BenchmarkLibraryError(
                document_not_found_code(kind),
                f"Benchmark {kind} document not found.",
                details={"document_id": document_id, "kind": kind},
            )
        folder = library_dir(project_root, kind)
        try:
            resolved_parent = path.resolve(strict=True).parent
            if resolved_parent != folder.resolve():
                raise BenchmarkLibraryError(
                    document_not_found_code(kind),
                    f"Benchmark {kind} document not found.",
                    details={"document_id": document_id, "kind": kind},
                )
        except OSError:
            raise BenchmarkLibraryError(
                document_not_found_code(kind),
                f"Benchmark {kind} document not found.",
                details={"document_id": document_id, "kind": kind},
            ) from None
    except BenchmarkLibraryError:
        raise
    except OSError:
        raise BenchmarkLibraryError(
            document_not_found_code(kind),
            f"Benchmark {kind} document not found.",
            details={"document_id": document_id, "kind": kind},
        ) from None
    return _load_model(kind, path, document_id)


def summarize_document(kind: str, document_id: str, document: Any) -> dict[str, Any]:
    """Return a compact, safe list summary for a validated document."""
    kind = _check_kind(kind)
    payload = document.model_dump(mode="json")
    if kind == "protocols":
        dataset = payload.get("dataset") or {}
        return {
            "document_id": document_id,
            "protocol_id": payload.get("protocol_id"),
            "protocol_version": payload.get("protocol_version"),
            "title": payload.get("title"),
            "objective": payload.get("objective"),
            "eval_set_id": dataset.get("eval_set_id"),
            "eval_set_version": dataset.get("eval_set_version"),
            "candidate_ids": [
                candidate.get("candidate_id")
                for candidate in payload.get("candidates") or []
                if isinstance(candidate, dict)
            ],
            "threshold_count": len(payload.get("thresholds", {}).get("pass_criteria") or [])
            if isinstance(payload.get("thresholds"), dict)
            else 0,
            "created_at": payload.get("created_at"),
        }
    if kind == "eval_sets":
        return {
            "document_id": document_id,
            "eval_set_id": payload.get("eval_set_id"),
            "eval_set_version": payload.get("eval_set_version"),
            "title": payload.get("title"),
            "description": payload.get("description"),
            "question_count": len(payload.get("questions") or []),
            "language_count": len(payload.get("languages") or []),
            "created_at": payload.get("created_at"),
        }
    return {
        "document_id": document_id,
        "mapping_id": payload.get("mapping_id"),
        "mapping_version": payload.get("mapping_version"),
        "description": payload.get("description"),
        "entry_count": len(payload.get("entries") or []),
        "created_at": payload.get("created_at"),
    }


def list_documents(project_root: str | Path, kind: str) -> dict[str, Any]:
    """List validated documents of one kind; invalid files are reported safely."""
    kind = _check_kind(kind)
    folder = library_dir(project_root, kind)
    documents: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    available = False
    try:
        if folder.is_dir():
            available = True
            candidates = sorted(
                path
                for path in folder.iterdir()
                if path.is_file()
                and path.suffix.lower() == ".json"
                and not path.is_symlink()
            )
        else:
            candidates = []
    except OSError:
        candidates = []

    for path in candidates:
        document_id = path.stem
        if not _DOCUMENT_ID_RE.match(document_id):
            if len(skipped) < _MAX_SKIPPED_DOCUMENTS:
                skipped.append(
                    {
                        "document_id": path.name[:120],
                        "code": "document_id_invalid",
                        "message": "file name is not a valid document id",
                    }
                )
            continue
        try:
            document = _load_model(kind, path, document_id)
        except BenchmarkLibraryError as exc:
            if len(skipped) < _MAX_SKIPPED_DOCUMENTS:
                skipped.append(
                    {
                        "document_id": document_id,
                        "code": exc.code,
                        "message": exc.message[:200],
                    }
                )
            continue
        if len(documents) >= _MAX_LIBRARY_DOCUMENTS:
            break
        documents.append(summarize_document(kind, document_id, document))

    return {
        "kind": kind,
        "directory": f"benchmarks/{_FOLDERS[kind]}",
        "available": available,
        "documents": documents,
        "skipped": skipped,
        "count": len(documents),
    }
