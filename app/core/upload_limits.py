"""Bounded limits shared by the wizard document upload endpoint and middleware.

A browser may upload several enterprise documents to the local RAG Planner
service for one-shot analysis. The service never reads an arbitrary server
path for this feature; it receives multipart bytes, writes them to an isolated
temporary directory, runs the offline analyzer in an isolated child process, imports the
resulting sanitized statistics and deletes the temporary originals.

Keep the limits here so the request-body guard and the route agree.
"""

from __future__ import annotations

import re

__all__ = [
    "DOCUMENT_UPLOAD_ALLOWED_EXTENSIONS",
    "DOCUMENT_UPLOAD_MAX_FILES",
    "DOCUMENT_UPLOAD_MAX_FILE_BYTES",
    "DOCUMENT_UPLOAD_MAX_REQUEST_BYTES",
    "DOCUMENT_UPLOAD_MAX_TOTAL_BYTES",
    "DOCUMENT_UPLOAD_ROUTE_RE",
    "is_document_upload_path",
]

DOCUMENT_UPLOAD_MAX_FILES = 30
DOCUMENT_UPLOAD_MAX_FILE_BYTES = 20 * 1024 * 1024
DOCUMENT_UPLOAD_MAX_TOTAL_BYTES = 100 * 1024 * 1024
#: 100 MB of document bytes plus multipart boundaries and small form fields.
DOCUMENT_UPLOAD_MAX_REQUEST_BYTES = DOCUMENT_UPLOAD_MAX_TOTAL_BYTES + 1024 * 1024

#: Extensions the offline analyzer knows how to recognise. Legacy Office and
#: currently unsupported formats are accepted so they are reported honestly as
#: unsupported instead of being silently ignored.
DOCUMENT_UPLOAD_ALLOWED_EXTENSIONS = frozenset(
    {
        "pdf",
        "doc",
        "docx",
        "docm",
        "ppt",
        "pptx",
        "pptm",
        "xls",
        "xlsx",
        "xlsm",
        "txt",
        "md",
        "markdown",
        "rst",
        "csv",
        "tsv",
        "log",
        "text",
        "html",
        "htm",
        "xhtml",
        "png",
        "jpg",
        "jpeg",
        "tif",
        "tiff",
        "bmp",
        "gif",
        "webp",
        "eml",
        "msg",
        "rtf",
        "odt",
        "odp",
        "ods",
    }
)

#: Exact multipart analysis route; draft ids are single path segments.
DOCUMENT_UPLOAD_ROUTE_RE = re.compile(
    r"^/api/v1/wizard/drafts/[^/]+/document-profiles/analyze$"
)


def is_document_upload_path(path: str) -> bool:
    """Return whether ``path`` is the exact multipart upload-analysis route."""
    return bool(DOCUMENT_UPLOAD_ROUTE_RE.match(path))
