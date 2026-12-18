"""Extension + magic-number format detection (read-only, bounded)."""

from __future__ import annotations

import os
from dataclasses import dataclass

IMAGE_MAGIC = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"BM",
    b"II*\x00",
    b"MM\x00*",
)
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
PDF_MAGIC = b"%PDF-"
ENCRYPTED_PACKAGE = "EncryptedPackage".encode("utf-16-le")
ENCRYPTED_PACKAGE_ASCII = b"EncryptedPackage"
HEAD_BYTES = 65536

WORD_EXTENSIONS = frozenset({"docx", "docm", "doc"})
PPT_EXTENSIONS = frozenset({"pptx", "pptm", "ppt"})
EXCEL_EXTENSIONS = frozenset({"xlsx", "xlsm", "xls"})
TEXT_EXTENSIONS = frozenset({"txt", "md", "markdown", "rst", "csv", "tsv", "log", "text"})
HTML_EXTENSIONS = frozenset({"html", "htm", "xhtml"})
IMAGE_EXTENSIONS = frozenset({"png", "jpg", "jpeg", "tif", "tiff", "bmp", "gif", "webp"})
LEGACY_EXTENSIONS = frozenset({"doc", "ppt", "xls"})
UNSUPPORTED_EXTENSIONS = frozenset({"eml", "msg", "rtf", "odt", "odp", "ods"})

_EXT_LABEL_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789+_-"


@dataclass(frozen=True)
class Detection:
    extension: str
    detected_format: str
    legacy: bool = False
    encrypted_or_ole: bool = False


def extension_label(name: str) -> str:
    """Sanitized, contract-safe extension label (no dot, lowercase, or none)."""
    _, ext = os.path.splitext(name)
    label = ext[1:].lower()
    if not label or len(label) > 16:
        return "none"
    if label[0] not in "abcdefghijklmnopqrstuvwxyz0123456789":
        return "none"
    if any(ch not in _EXT_LABEL_CHARS for ch in label):
        return "none"
    return label


def read_head(path: str, limit: int = HEAD_BYTES) -> bytes:
    with open(path, "rb") as handle:
        return handle.read(limit)


def _looks_like_image(head: bytes) -> bool:
    if any(head.startswith(magic) for magic in IMAGE_MAGIC):
        return True
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return True
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"avif"):
        return True
    return False


def detect_format(extension: str, head: bytes) -> Detection:
    """Detect the high-level format from the extension and magic bytes."""
    if extension in WORD_EXTENSIONS or extension in PPT_EXTENSIONS or extension in EXCEL_EXTENSIONS:
        fmt = (
            "word"
            if extension in WORD_EXTENSIONS
            else "ppt"
            if extension in PPT_EXTENSIONS
            else "excel"
        )
        legacy = extension in LEGACY_EXTENSIONS
        ole = head.startswith(OLE_MAGIC)
        if legacy:
            return Detection(extension, fmt, legacy=True, encrypted_or_ole=ole)
        if ole:
            encrypted = ENCRYPTED_PACKAGE in head or ENCRYPTED_PACKAGE_ASCII in head
            return Detection(extension, fmt, legacy=False, encrypted_or_ole=True if encrypted else False)
        return Detection(extension, fmt)
    if extension == "pdf":
        return Detection(extension, "pdf")
    if extension in TEXT_EXTENSIONS:
        return Detection(extension, "txt_markdown")
    if extension in HTML_EXTENSIONS:
        return Detection(extension, "html")
    if extension in IMAGE_EXTENSIONS:
        return Detection(extension, "image_scan")
    if extension in UNSUPPORTED_EXTENSIONS:
        return Detection(extension, "other")
    if extension == "eml":
        return Detection(extension, "email")

    # Unknown extension: content sniffing can still recognise clearly binary
    # and structured formats; otherwise the file is an explicit unknown format.
    if head.startswith(PDF_MAGIC):
        return Detection(extension, "pdf")
    if _looks_like_image(head):
        return Detection(extension, "image_scan")
    if head.startswith(ZIP_MAGIC):
        return Detection(extension, "other")
    return Detection(extension, "unknown")


def encrypted_ole_marker(head: bytes) -> bool:
    return head.startswith(OLE_MAGIC) and (
        ENCRYPTED_PACKAGE in head or ENCRYPTED_PACKAGE_ASCII in head
    )
