"""Selected-file reading and parser dispatch (never follows links, read-only)."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field

from .config import AnalyzerConfig
from .detection import HEAD_BYTES, detect_format
from .errors import FileFailure, FileSkip
from .metrics import ParsedDocument
from .office_parser import parse_docx, parse_pptx, parse_xlsx
from .pdf_parser import parse_pdf
from .safety import TimeoutGuard, is_link_or_junction
from .text_parser import parse_html, parse_image, parse_text

SUPPORTED_FORMATS = frozenset({"pdf", "word", "ppt", "excel", "txt_markdown", "html", "image_scan"})
UNSUPPORTED_FORMATS = frozenset({"unknown", "other", "email"})


@dataclass
class ExtractedFile:
    status: str  # parsed | failed | skipped
    reason: str | None = None
    code: str | None = None
    detected_format: str | None = None
    size_bytes: int | None = None
    doc: ParsedDocument | None = None
    warnings: list[tuple[str, str]] = field(default_factory=list)


def _failure(exc: FileFailure) -> ExtractedFile:
    return ExtractedFile(status="failed", reason=exc.reason, code=exc.code)


def _skip(exc: FileSkip) -> ExtractedFile:
    return ExtractedFile(status="skipped", reason=exc.reason, code=exc.code)


def extract_file(
    path: str,
    *,
    extension: str,
    detected_format: str,
    legacy: bool,
    encrypted_or_ole: bool,
    size_bytes: int,
    metadata_error: str | None = None,
    cfg: AnalyzerConfig,
) -> ExtractedFile:
    """Read and parse one selected file, classifying failures explicitly."""
    def outcome(out: ExtractedFile, fmt: str | None = None, size: int | None = None) -> ExtractedFile:
        if out.detected_format is None:
            out.detected_format = fmt or detected_format
        if out.size_bytes is None:
            out.size_bytes = size if size is not None else size_bytes
        return out

    if metadata_error:
        reason = "permission_denied" if metadata_error == "permission_denied" else "unreadable"
        return outcome(ExtractedFile(status="failed", reason=reason, code="metadata_unreadable"))
    if legacy:
        return outcome(
            ExtractedFile(status="skipped", reason="unsupported_format", code="legacy_office_unsupported")
        )
    if detected_format in UNSUPPORTED_FORMATS:
        return outcome(
            ExtractedFile(status="skipped", reason="unsupported_format", code="format_not_supported")
        )
    if detected_format not in SUPPORTED_FORMATS:
        return outcome(
            ExtractedFile(status="skipped", reason="unsupported_format", code="format_not_supported")
        )
    if size_bytes > cfg.max_file_size_bytes:
        return outcome(ExtractedFile(status="skipped", reason="too_large", code="file_too_large"))
    if encrypted_or_ole:
        return outcome(
            ExtractedFile(status="failed", reason="encrypted", code="ooxml_encrypted_container")
        )

    guard = TimeoutGuard(cfg.parse_timeout_seconds)
    try:
        guard.check()
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            raise FileFailure("unreadable", "file_disappeared") from None
        except PermissionError:
            raise FileFailure("permission_denied", "file_permission_denied") from None
        except OSError:
            raise FileFailure("unreadable", "file_unreadable") from None
        if is_link_or_junction(path):
            raise FileFailure("other", "file_replaced_by_link")
        if not stat.S_ISREG(info.st_mode):
            raise FileFailure("unreadable", "file_is_not_regular")
        if info.st_size > cfg.max_file_size_bytes:
            raise FileSkip("too_large", "file_too_large")
        try:
            with open(path, "rb") as handle:
                data = handle.read(cfg.max_file_size_bytes + 1)
        except PermissionError:
            raise FileFailure("permission_denied", "file_permission_denied") from None
        except FileNotFoundError:
            raise FileFailure("unreadable", "file_disappeared") from None
        except OSError:
            raise FileFailure("unreadable", "file_unreadable") from None
        if len(data) > cfg.max_file_size_bytes:
            raise FileSkip("too_large", "file_too_large")
        guard.check()

        # The selected file's content is now available: verify / refine the
        # format from magic bytes instead of trusting the extension alone.
        actual = detect_format(extension, data[:HEAD_BYTES])
        actual_format = actual.detected_format
        actual_legacy = actual.legacy
        actual_encrypted = actual.encrypted_or_ole
        if actual_legacy or actual_format not in SUPPORTED_FORMATS:
            code = "legacy_office_unsupported" if actual_legacy else "format_not_supported"
            return outcome(
                ExtractedFile(status="skipped", reason="unsupported_format", code=code),
                actual_format,
                len(data),
            )
        if actual_encrypted:
            return outcome(
                ExtractedFile(status="failed", reason="encrypted", code="ooxml_encrypted_container"),
                actual_format,
                len(data),
            )

        if actual_format == "pdf":
            doc = parse_pdf(
                data,
                guard=guard,
                seed=cfg.seed,
                page_sample_threshold=cfg.page_sample_threshold,
                max_page_samples=cfg.max_page_samples,
            )
        elif actual_format == "word":
            doc = parse_docx(
                data,
                max_entries=cfg.ooxml_max_entries,
                max_uncompressed=cfg.ooxml_max_uncompressed_bytes,
                max_ratio=cfg.ooxml_max_compression_ratio,
                guard=guard,
            )
        elif actual_format == "ppt":
            doc = parse_pptx(
                data,
                max_entries=cfg.ooxml_max_entries,
                max_uncompressed=cfg.ooxml_max_uncompressed_bytes,
                max_ratio=cfg.ooxml_max_compression_ratio,
                guard=guard,
                seed=cfg.seed,
                page_sample_threshold=cfg.page_sample_threshold,
                max_page_samples=cfg.max_page_samples,
            )
        elif actual_format == "excel":
            doc = parse_xlsx(
                data,
                max_entries=cfg.ooxml_max_entries,
                max_uncompressed=cfg.ooxml_max_uncompressed_bytes,
                max_ratio=cfg.ooxml_max_compression_ratio,
                guard=guard,
            )
        elif actual_format == "txt_markdown":
            doc = parse_text(data, extension, guard)
        elif actual_format == "html":
            doc = parse_html(data, guard)
        elif actual_format == "image_scan":
            doc = parse_image(data, extension)
        else:  # defensive: validated above
            raise FileSkip("unsupported_format", "format_not_supported")
        guard.check()
        return outcome(
            ExtractedFile(status="parsed", doc=doc, warnings=list(doc.warnings)),
            actual_format,
            len(data),
        )
    except FileFailure as exc:
        return outcome(_failure(exc))
    except FileSkip as exc:
        return outcome(_skip(exc))
    except RecursionError:
        return outcome(
            ExtractedFile(status="failed", reason="parser_error", code="parser_recursion_limit")
        )
    except MemoryError:
        return outcome(ExtractedFile(status="failed", reason="other", code="parser_memory_limit"))
    except Exception:
        return outcome(
            ExtractedFile(status="failed", reason="parser_error", code="unexpected_parser_error")
        )
