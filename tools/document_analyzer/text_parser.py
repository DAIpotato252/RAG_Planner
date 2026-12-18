"""Pure-stdlib readers for plain text / Markdown, HTML and image scans."""

from __future__ import annotations

import codecs
from html.parser import HTMLParser

from .detection import IMAGE_MAGIC
from .errors import FileFailure
from .metrics import MAX_EXTRACTED_CHARS, ParsedDocument
from .safety import TimeoutGuard

BLOCK_TAGS = frozenset(
    {
        "p", "div", "br", "li", "tr", "table", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "header", "footer", "blockquote", "pre", "hr", "ul", "ol", "dl", "dt", "dd",
    }
)


def decode_text_bytes(data: bytes) -> str:
    """Decode text with BOM awareness and conservative fallbacks."""
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8) :].decode("utf-8", "replace")
    if data.startswith(codecs.BOM_UTF16_LE):
        return data[2:].decode("utf-16-le", "replace")
    if data.startswith(codecs.BOM_UTF16_BE):
        return data[2:].decode("utf-16-be", "replace")
    for encoding in ("utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin1")


def parse_text(data: bytes, extension: str, guard: TimeoutGuard) -> ParsedDocument:
    text = decode_text_bytes(data)
    truncated = False
    if len(text) > MAX_EXTRACTED_CHARS:
        text = text[:MAX_EXTRACTED_CHARS]
        truncated = True
    warnings = []
    if truncated:
        warnings.append(
            ("text_extraction_truncated", "Extracted text exceeded the per-file character cap and was truncated.")
        )
    return ParsedDocument(
        detected_format="txt_markdown",
        text=text,
        scan_classification="text_based",
        scan_basis="inferred",
        table_count=None,
        image_count=None,
        has_complex_layout=False,
        text_truncated=truncated,
        warnings=warnings,
    )


class _TextHTMLParser(HTMLParser):
    def __init__(self, guard: TimeoutGuard) -> None:
        super().__init__(convert_charrefs=True)
        self.guard = guard
        self.pieces: list[str] = []
        self.char_count = 0
        self.skip_depth = 0
        self.table_depth = 0
        self.max_table_depth = 0
        self.tables = 0
        self.images = 0
        self.links = 0
        self.steps = 0
        self.truncated = False

    def _add(self, text: str) -> None:
        if self.truncated or not text:
            return
        remaining = MAX_EXTRACTED_CHARS - self.char_count
        if remaining <= 0:
            self.truncated = True
            return
        if len(text) > remaining:
            text = text[:remaining]
            self.truncated = True
        self.pieces.append(text)
        self.char_count += len(text)

    def handle_starttag(self, tag: str, attrs) -> None:
        self.steps += 1
        if self.steps % 1024 == 0:
            self.guard.check()
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "template"):
            self.skip_depth += 1
            return
        if tag == "table":
            self.tables += 1
            self.table_depth += 1
            self.max_table_depth = max(self.max_table_depth, self.table_depth)
        elif tag == "img":
            self.images += 1
        elif tag == "a":
            self.links += 1
        if tag in BLOCK_TAGS:
            self._add("\n")

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.steps += 1
        tag = tag.lower()
        if tag == "img":
            self.images += 1
        if tag in BLOCK_TAGS:
            self._add("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "template"):
            if self.skip_depth > 0:
                self.skip_depth -= 1
            return
        if tag == "table" and self.table_depth > 0:
            self.table_depth -= 1
        if tag in BLOCK_TAGS:
            self._add("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        self._add(data)


def parse_html(data: bytes, guard: TimeoutGuard) -> ParsedDocument:
    text = decode_text_bytes(data)
    parser = _TextHTMLParser(guard)
    try:
        parser.feed(text)
        parser.close()
    except Exception:  # html.parser raises very rarely; treat as parser failure
        raise FileFailure("parser_error", "html_parse_failed") from None
    body = "".join(parser.pieces)
    body = "\n".join(line.strip() for line in body.splitlines())
    body = "\n".join(line for line in body.splitlines() if line)
    warnings: list[tuple[str, str]] = []
    if parser.truncated:
        warnings.append(
            ("text_extraction_truncated", "Extracted text exceeded the per-file character cap and was truncated.")
        )
    complex_layout = parser.max_table_depth >= 2 or (parser.tables >= 1 and parser.images >= 1)
    return ParsedDocument(
        detected_format="html",
        text=body,
        scan_classification="text_based",
        scan_basis="inferred",
        table_count=parser.tables,
        image_count=parser.images,
        has_complex_layout=complex_layout,
        text_truncated=parser.truncated,
        warnings=warnings,
    )


def parse_image(data: bytes, extension: str) -> ParsedDocument:
    """Recognise a raster image as a one-page scan; never OCR it."""
    is_image = any(data.startswith(magic) for magic in IMAGE_MAGIC)
    if not is_image:
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            is_image = True
        elif len(data) >= 12 and data[4:8] == b"ftyp":
            is_image = True
    if not is_image:
        raise FileFailure("corrupt", "image_bad_magic")
    if len(data) < 16:
        raise FileFailure("corrupt", "image_truncated")
    return ParsedDocument(
        detected_format="image_scan",
        text="",
        page_count=1,
        page_count_basis="measured",
        image_count=1,
        table_count=None,
        scan_classification="image_based",
        scan_basis="measured",
        has_complex_layout=None,
        warnings=[
            (
                "ocr_not_performed",
                "Scanned image was recognised by magic number; text, chunks and tokens are unknown without OCR.",
            )
        ],
    )
