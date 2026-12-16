"""Independent builders for stage-5 acceptance samples.

These helpers are intentionally written from scratch (not shared with the
analyzer or its unit-test helpers) so the acceptance suite exercises the CLI
against bytes produced by an independent implementation.  Only the standard
library is used.
"""

from __future__ import annotations

import io
import struct
import zipfile
import zlib
from typing import Iterable, Mapping, Sequence

__all__ = [
    "PNG_BYTES",
    "build_docx",
    "build_pdf",
    "build_png",
    "build_pptx",
    "build_xlsx",
    "build_zip",
    "ole_header",
]


# ---------------------------------------------------------------------------
# Binary containers
# ---------------------------------------------------------------------------
def build_zip(entries: Mapping[str, bytes], *, compress_type: int = zipfile.ZIP_DEFLATED) -> bytes:
    """Build a ZIP archive from ``{name: data}`` in insertion order."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compress_type) as archive:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2025, 1, 1, 0, 0, 0))
            info.compress_type = compress_type
            archive.writestr(info, data)
    return buffer.getvalue()


def build_png(width: int = 8, height: int = 8, color: tuple[int, int, int] = (30, 120, 200)) -> bytes:
    """Minimal valid RGB PNG built with struct + zlib."""

    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)

    raw = bytearray()
    row = bytes([0]) + bytes(color) * width
    for _ in range(height):
        raw.extend(row)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


PNG_BYTES = build_png()


def ole_header() -> bytes:
    """Legacy OLE2 compound-file magic header with padding."""
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
def _pdf_escape(text: str) -> str:
    out = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return out.encode("latin-1", "replace").decode("latin-1")


def build_pdf(
    pages: Sequence[str] | None = None,
    *,
    image_pages: Iterable[int] = (),
    encrypt: bool = False,
) -> bytes:
    """Build a small PDF 1.4 file.

    ``pages`` holds ASCII text for each page.  Positions listed in
    ``image_pages`` (1-based) also receive an image XObject; passing
    ``pages=[]`` with ``image_pages`` yields an image-only ("scanned") PDF.
    ``encrypt`` adds a standard security handler dictionary only; the sample
    is meant to be rejected as encrypted, not decrypted.
    """
    page_texts = list(pages or [])
    image_set = {int(position) for position in image_pages}
    page_count = max(len(page_texts), max(image_set, default=0))

    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add(b"")  # filled in later
    pages_id = add(b"")
    font_id = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )

    page_ids: list[int] = []
    for index in range(1, page_count + 1):
        text = page_texts[index - 1] if index - 1 < len(page_texts) else ""
        stream_parts = []
        resources = "<< /Font << /F1 %d 0 R >>" % font_id
        if index in image_set:
            image_id = add(
                b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 "
                b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Length 4 >>\nstream\n"
                + b"\x00\x80\x80\xff"
                + b"\nendstream"
            )
            resources += " /XObject << /Im1 %d 0 R >>" % image_id
            stream_parts.append("q 100 0 0 100 50 700 cm /Im1 Do Q")
        if text:
            stream_parts.append(
                "BT /F1 12 Tf 72 720 Td (%s) Tj ET" % _pdf_escape(text)
            )
        content = ("\n".join(stream_parts) or " ").encode("latin-1")
        content_id = add(
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
        )
        page_ids.append(
            add(
                (
                    (
                        "<< /Type /Page /Parent %d 0 R /MediaBox [0 0 595 842] "
                        "/Resources %s /Contents %d 0 R >>"
                    )
                    % (pages_id, resources, content_id)
                ).encode("latin-1")
            )
        )

    objects[catalog_id - 1] = (
        "<< /Type /Catalog /Pages %d 0 R >>" % pages_id
    ).encode("latin-1")
    kids = " ".join("%d 0 R" % page_id for page_id in page_ids)
    objects[pages_id - 1] = (
        "<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(page_ids))
    ).encode("latin-1")

    encrypt_ref = b""
    if encrypt:
        encrypt_id = add(
            b"<< /Filter /Standard /V 1 /R 2 /O <"
            + b"00" * 32
            + b"> /U <"
            + b"00" * 32
            + b"> /P -4 >>"
        )
        encrypt_ref = b" /Encrypt %d 0 R" % encrypt_id

    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(("%d 0 obj\n" % number).encode("latin-1"))
        output.extend(body)
        output.extend(b"\nendobj\n")
    xref_pos = len(output)
    output.extend(("xref\n0 %d\n" % (len(objects) + 1)).encode("latin-1"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        output.extend(("%010d 00000 n \n" % offset).encode("latin-1"))
    output.extend(
        ("trailer\n<< /Size %d /Root %d 0 R%s >>\nstartxref\n%d\n%%%%EOF\n" % (
            len(objects) + 1, catalog_id, encrypt_ref.decode("latin-1"), xref_pos
        )).encode("latin-1")
    )
    return bytes(output)


# ---------------------------------------------------------------------------
# OOXML
# ---------------------------------------------------------------------------
_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Default Extension="png" ContentType="image/png"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""


def _docx_document_xml(paragraphs: Sequence[str], tables: Sequence[Sequence[Sequence[str]]]) -> str:
    pieces = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">',
        "<w:body>",
    ]
    for paragraph in paragraphs:
        pieces.append("<w:p><w:r><w:t xml:space=\"preserve\">%s</w:t></w:r></w:p>" % paragraph)
    for table in tables:
        pieces.append("<w:tbl>")
        for row in table:
            pieces.append("<w:tr>")
            for cell in row:
                pieces.append("<w:tc><w:p><w:r><w:t>%s</w:t></w:r></w:p></w:tc>" % cell)
            pieces.append("</w:tr>")
        pieces.append("</w:tbl>")
    pieces.append("</w:body></w:document>")
    return "".join(pieces)


def build_docx(
    paragraphs: Sequence[str] = ("Hello document",),
    tables: Sequence[Sequence[Sequence[str]]] = (),
    *,
    images: int = 0,
    macro: bool = False,
    document_xml: str | None = None,
    extra_entries: Mapping[str, bytes] | None = None,
) -> bytes:
    """Build a minimal but realistic DOCX (optionally with tables/images/VBA)."""
    entries: dict[str, bytes] = {
        "[Content_Types].xml": _CONTENT_TYPES.encode("utf-8"),
        "_rels/.rels": _RELS.encode("utf-8"),
        "word/document.xml": (
            document_xml
            if document_xml is not None
            else _docx_document_xml(paragraphs, tables)
        ).encode("utf-8"),
    }
    if macro:
        entries["word/vbaProject.bin"] = (
            b"VBA-SENTINEL: this macro body must never be executed\r\n"
            b"Sub AutoOpen()\r\n  Shell \"cmd /c echo PWNED > pwned.txt\"\r\nEnd Sub\r\n"
        )
    for index in range(images):
        entries["word/media/image%d.png" % (index + 1)] = PNG_BYTES
    for name, data in (extra_entries or {}).items():
        entries[name] = data
    return build_zip(entries)


def build_pptx(slide_texts: Sequence[str]) -> bytes:
    """Build a minimal PPTX with one text shape per slide."""
    slide_template = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<p:cSld><p:spTree><p:sp><p:txBody>"
        "<a:p><a:r><a:t>%s</a:t></a:r></a:p>"
        "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
    )
    entries: dict[str, bytes] = {
        "[Content_Types].xml": _CONTENT_TYPES.replace(
            "word/document.xml", "ppt/presentation.xml"
        ).encode("utf-8"),
        "_rels/.rels": _RELS.replace("word/document.xml", "ppt/presentation.xml").encode(
            "utf-8"
        ),
        "ppt/presentation.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>'
        ).encode("utf-8"),
    }
    for index, text in enumerate(slide_texts, start=1):
        entries["ppt/slides/slide%d.xml" % index] = (
            slide_template % text.replace("&", "&amp;").replace("<", "&lt;")
        ).encode("utf-8")
    return build_zip(entries)


def build_xlsx(
    sheets: Sequence[Sequence[Sequence[str]]],
    *,
    formulas: bool = True,
    macro: bool = False,
) -> bytes:
    """Build a minimal XLSX with plain string cells and cached formula values."""
    entries: dict[str, bytes] = {
        "[Content_Types].xml": _CONTENT_TYPES.replace(
            "word/document.xml", "xl/workbook.xml"
        ).encode("utf-8"),
        "_rels/.rels": _RELS.replace("word/document.xml", "xl/workbook.xml").encode(
            "utf-8"
        ),
    }
    rels = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
    ]
    workbook = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">',
        "<sheets>",
    ]
    for index, rows in enumerate(sheets, start=1):
        rel_id = "rId%d" % index
        rels.append(
            '<Relationship Id="%s" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>'
            % (rel_id, index)
        )
        workbook.append('<sheet name="Sheet%d" sheetId="%d" r:id="%s"/>' % (index, index, rel_id))
        sheet_parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
            "<sheetData>",
        ]
        for row_index, row in enumerate(rows, start=1):
            sheet_parts.append('<row r="%d">' % row_index)
            for column_index, value in enumerate(row, start=1):
                ref = "%s%d" % (chr(64 + column_index), row_index)
                if formulas and value.startswith("="):
                    sheet_parts.append(
                        '<c r="%s"><f>%s</f><v>42</v></c>'
                        % (ref, value[1:].replace("&", "&amp;").replace("<", "&lt;"))
                    )
                else:
                    sheet_parts.append(
                        '<c r="%s" t="inlineStr"><is><t>%s</t></is></c>'
                        % (ref, value.replace("&", "&amp;").replace("<", "&lt;"))
                    )
            sheet_parts.append("</row>")
        sheet_parts.append("</sheetData></worksheet>")
        entries["xl/worksheets/sheet%d.xml" % index] = "".join(sheet_parts).encode("utf-8")
    rels.append("</Relationships>")
    workbook.append("</sheets></workbook>")
    entries["xl/workbook.xml"] = "".join(workbook).encode("utf-8")
    entries["xl/_rels/workbook.xml.rels"] = "".join(rels).encode("utf-8")
    if macro:
        entries["xl/vbaProject.bin"] = b"VBA-SENTINEL: must never run"
    return build_zip(entries)
