"""Offline security tests for untrusted documents, archives and path handling.

Additive to the stage-5 analyzer tests: exercises encoding-variant DTD/XXE
documents, archive resource limits, encrypted/corrupt/disguised files,
macro/formula/script handling, path-escape guards, and a CLI scan that must
leave every source file byte-identical and untouched.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from app.core.document_profile_validation import parse_document_profile_json
from tools.analyze_documents import main
from tools.document_analyzer.config import AnalyzerConfig
from tools.document_analyzer.detection import detect_format
from tools.document_analyzer.extract import extract_file
from tools.document_analyzer.safety import is_link_or_junction

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _document_xml(text: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r>'
        f"<w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )


def make_docx(text: str = "Hello document text.", *, macro: bool = False, extra: dict[str, bytes] | None = None) -> bytes:
    entries = {
        "[Content_Types].xml": b"<Types/>",
        "word/document.xml": _document_xml(text).encode("utf-8"),
    }
    if macro:
        entries["word/vbaProject.bin"] = b"VBA_SENTINEL_never_executed"
    if extra:
        entries.update(extra)
    return _zip(entries)


def make_xlsx() -> bytes:
    return _zip(
        {
            "[Content_Types].xml": b"<Types/>",
            "xl/workbook.xml": (
                '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                '<sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ).encode("utf-8"),
            "xl/_rels/workbook.xml.rels": (
                '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ).encode("utf-8"),
            "xl/worksheets/sheet1.xml": (
                '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                '<row r="1"><c r="A1" t="inlineStr"><is><t>Header</t></is></c>'
                '<c r="B1"><f>EXEC("SENTINEL_FORMULA")</f><v>42</v></c></row>'
                "</sheetData></worksheet>"
            ).encode("utf-8"),
        }
    )


def make_pdf(*, encrypt: bool = False) -> bytes:
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        4: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 5 0 R /Resources << /Font << /F1 3 0 R >> >> >>",
        5: b"<< /Length 47 >>\nstream\nBT /F1 12 Tf 72 720 Td (Safe PDF text content) Tj ET\nendstream",
    }
    out = bytearray(b"%PDF-1.4\n")
    for number in sorted(objects):
        out += str(number).encode("ascii") + b" 0 obj\n" + objects[number] + b"\nendobj\n"
    trailer = b"trailer\n<< /Root 1 0 R /Size 6"
    if encrypt:
        out += b"6 0 obj\n<< /Filter /Standard /V 1 /R 2 >>\nendobj\n"
        trailer += b" /Encrypt 6 0 R"
    return bytes(out + trailer + b" >>\n%%EOF\n")


def write_file(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)
    return path


def cfg_for(tmp_path: Path) -> AnalyzerConfig:
    return AnalyzerConfig(
        workdir=tmp_path,
        output=tmp_path / "out.json",
        inputs=(),
        directory=tmp_path,
        source_mode="directory",
    )


def extract(tmp_path: Path, name: str, data: bytes, cfg: AnalyzerConfig | None = None):
    path = write_file(tmp_path / name, data)
    extension = path.suffix.lower().lstrip(".")
    detection = detect_format(extension, data[:65536])
    return extract_file(
        str(path),
        extension=extension,
        detected_format=detection.detected_format,
        legacy=detection.legacy,
        encrypted_or_ole=detection.encrypted_or_ole,
        size_bytes=len(data),
        cfg=cfg or cfg_for(tmp_path),
    )


# ---------------------------------------------------------------------------
# Encoding-variant DTD / XXE rejection (regression for the UTF-16 bypass fix)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("encoding", "declared"),
    [
        ("utf-8", "UTF-8"),
        ("utf-16", "UTF-16"),
        ("utf-16-le", "UTF-16LE"),
        ("utf-16-be", "UTF-16BE"),
    ],
)
def test_dtd_entity_declarations_rejected_in_every_encoding(tmp_path, encoding, declared):
    xml = (
        f'<?xml version="1.0" encoding="{declared}"?>'
        '<!DOCTYPE foo [<!ENTITY greet "HELLO_ENTITY">]>'
        f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>&greet;</w:t></w:r></w:p>'
        "</w:body></w:document>"
    ).encode(encoding)
    docx = _zip({"[Content_Types].xml": b"<Types/>", "word/document.xml": xml})
    result = extract(tmp_path / encoding, "xxe.docx", docx)
    assert result.status == "failed", (encoding, result)
    assert result.reason == "corrupt"
    assert result.code == "ooxml_dtd_rejected"
    assert result.doc is None
    assert "HELLO_ENTITY" not in json.dumps(result.__dict__, default=str)


def test_external_entity_reference_never_reads_local_file(tmp_path):
    secret = write_file(tmp_path / "secret.txt", "LOCAL_SECRET_SENTINEL")
    xml = (
        '<?xml version="1.0"?>'
        f'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///{secret.as_posix()}">]>'
        f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p>'
        "</w:body></w:document>"
    )
    docx = _zip({"[Content_Types].xml": b"<Types/>", "word/document.xml": xml.encode("utf-8")})
    result = extract(tmp_path, "external.docx", docx)
    assert result.status == "failed"
    assert result.code == "ooxml_dtd_rejected"
    assert "LOCAL_SECRET_SENTINEL" not in json.dumps(result.__dict__, default=str)


# ---------------------------------------------------------------------------
# Archive bombs, structural limits, encrypted/corrupt/disguised containers
# ---------------------------------------------------------------------------
def test_zip_bomb_ratio_entry_and_uncompressed_limits(tmp_path):
    bomb = make_docx("A" * 300_000)
    result = extract(tmp_path / "ratio", "bomb.docx", bomb)
    assert result.status == "failed"
    assert result.reason == "other"
    assert result.code == "ooxml_compression_ratio_exceeded"

    normal = make_docx("small text")
    cfg = replace(cfg_for(tmp_path), ooxml_max_entries=1)
    result = extract(tmp_path / "entries", "many.docx", normal, cfg)
    assert result.status == "failed"
    assert result.code == "ooxml_entry_limit_exceeded"

    cfg = replace(cfg_for(tmp_path), ooxml_max_uncompressed_bytes=16)
    result = extract(tmp_path / "uncompressed", "big.docx", normal, cfg)
    assert result.status == "failed"
    assert result.code == "ooxml_uncompressed_limit_exceeded"

    deep = _zip(
        {
            "[Content_Types].xml": b"<Types/>",
            "word/document.xml": (
                '<?xml version="1.0"?>'
                f'<w:document xmlns:w="{W_NS}"><w:body>'
                + "<w:p>" * 200
                + "<w:r><w:t>deep</w:t></w:r>"
                + "</w:p>" * 200
                + "</w:body></w:document>"
            ).encode("utf-8"),
        }
    )
    result = extract(tmp_path / "deepxml", "deep.docx", deep)
    assert result.status == "failed"
    assert result.reason == "corrupt"
    assert result.code == "ooxml_xml_too_deep"

    traversal = _zip(
        {
            "[Content_Types].xml": b"<Types/>",
            "../escaped.xml": b"<x/>",
            "word/document.xml": _document_xml("safe").encode("utf-8"),
        }
    )
    result = extract(tmp_path / "traversal", "traverse.docx", traversal)
    assert result.status == "failed"
    assert result.code == "ooxml_unsafe_entry_name"
    assert not (tmp_path / "traversal" / "escaped.xml").exists()


def test_encrypted_corrupt_and_disguised_files_fail_closed(tmp_path):
    result = extract(tmp_path / "pdf", "locked.pdf", make_pdf(encrypt=True))
    assert result.status == "failed"
    assert result.reason == "encrypted"
    assert result.code == "pdf_encrypted"

    ole = OLE_MAGIC + b"\x00" * 64 + "EncryptedPackage".encode("utf-16-le") + b"\x00" * 32
    result = extract(tmp_path / "ole", "locked.docx", ole)
    assert result.status == "failed"
    assert result.reason == "encrypted"
    assert result.code == "ooxml_encrypted_container"

    result = extract(tmp_path / "corrupt", "broken.docx", b"PK\x03\x04" + b"\x00" * 128)
    assert result.status == "failed"
    assert result.reason == "corrupt"
    assert result.code == "ooxml_not_zip"

    disguised = b"<html><script>SENTINEL_DISGUISED_SCRIPT</script><p>x</p></html>"
    result = extract(tmp_path / "disguised", "fake.docx", disguised)
    assert result.status == "failed"
    assert result.reason == "corrupt"
    assert result.code == "ooxml_not_zip"
    assert "SENTINEL_DISGUISED_SCRIPT" not in json.dumps(result.__dict__, default=str)

    # A .txt containing markup is plain text (never parsed/rendered as HTML).
    result = extract(tmp_path / "txt", "page.txt", disguised)
    assert result.status == "parsed"
    assert result.doc is not None and result.doc.text
    # Unsupported/unknown formats are skipped, never parsed.
    result = extract(tmp_path / "unknown", "vector.svg", b"<svg onload='alert(1)'></svg>")
    assert result.status == "skipped"
    assert result.code == "format_not_supported"


def test_macro_formula_script_and_remote_html_content_never_leaks(tmp_path):
    result = extract(tmp_path / "macro", "macro.docm", make_docx("Macro document text", macro=True))
    assert result.status == "parsed"
    assert result.doc is not None
    assert result.doc.text.strip() == "Macro document text"
    assert "VBA_SENTINEL_never_executed" not in result.doc.text
    assert "macros_detected_not_executed" in {code for code, _ in result.warnings}

    result = extract(tmp_path / "xlsx", "formula.xlsx", make_xlsx())
    assert result.status == "parsed"
    assert result.doc is not None
    assert "SENTINEL_FORMULA" not in result.doc.text
    assert "formulas_not_evaluated" in {code for code, _ in result.warnings}

    html = (
        "<!DOCTYPE html><html><head><title>t</title>"
        "<script>document.cookie</script>"
        "<link rel='stylesheet' href='http://127.0.0.1/evil.css'></head><body>"
        "<p>safe visible text</p>"
        "<img src='http://127.0.0.1/x.png' onerror='alert(1)'>"
        "<a href='javascript:alert(2)'>link</a>"
        "<iframe src='http://127.0.0.1/frame'></iframe>"
        "</body></html>"
    )
    result = extract(tmp_path / "html", "hostile.html", html.encode("utf-8"))
    assert result.status == "parsed"
    assert result.doc is not None
    assert "safe visible text" in result.doc.text
    for forbidden in (
        "document.cookie",
        "127.0.0.1",
        "onerror",
        "javascript:",
        "<script",
        "<iframe",
    ):
        assert forbidden not in result.doc.text, forbidden


# ---------------------------------------------------------------------------
# Path guards and read-only scan
# ---------------------------------------------------------------------------
def test_path_guards_reject_traversal_output_inside_and_overwrite(tmp_path, capsys):
    workdir = tmp_path / "work"
    docs = workdir / "docs"
    write_file(docs / "a.txt", "source text")
    write_file(tmp_path / "outside" / "secret.txt", "OUTSIDE_SECRET")
    out = tmp_path / "out.json"

    def run(args):
        code = main(args)
        captured = capsys.readouterr()
        return code, captured.err

    code, stderr = run(
        ["--input", "../outside/secret.txt", "--output", str(out), "--workdir", str(workdir)]
    )
    assert code == 2
    assert json.loads(stderr.strip().splitlines()[-1])["error"]["code"] == "path_traversal_rejected"

    code, stderr = run(["--directory", str(docs), "--output", str(docs / "profile.json")])
    assert code == 2
    assert json.loads(stderr.strip().splitlines()[-1])["error"]["code"] == "output_inside_input_directory"
    assert not (docs / "profile.json").exists()

    code, stderr = run(["--input", str(docs / "a.txt"), "--output", str(docs / "a.txt")])
    assert code == 2
    assert json.loads(stderr.strip().splitlines()[-1])["error"]["code"] == "output_overlaps_input_file"
    assert (docs / "a.txt").read_text(encoding="utf-8") == "source text"


def test_cli_scan_leaves_sources_read_only_and_blocks_link_and_depth_escape(tmp_path, capsys):
    docs = tmp_path / "docs"
    outside = tmp_path / "outside"
    write_file(outside / "leak.txt", "OUTSIDE_SENTINEL_NEVER_READ")

    write_file(docs / "safe.txt", "safe content")
    write_file(docs / "safe2.txt", "safe content two")
    write_file(
        docs / "xxe.docx",
        _zip(
            {
                "[Content_Types].xml": b"<Types/>",
                "word/document.xml": (
                    '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY g "HELLO_ENTITY">]>'
                    f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>&g;</w:t></w:r></w:p>'
                    "</w:body></w:document>"
                ).encode("utf-16"),
            }
        ),
    )
    write_file(docs / "bomb.docx", make_docx("A" * 300_000))
    write_file(docs / "locked.pdf", make_pdf(encrypt=True))
    write_file(docs / "corrupt.docx", b"PK\x03\x04" + b"\x00" * 128)
    write_file(docs / "macro.docm", make_docx("Macro body text", macro=True))
    write_file(
        docs / "hostile.html",
        "<html><body><script>BAD_SCRIPT</script><p>visible</p>"
        "<img src='http://127.0.0.1/bad.png' onerror='alert(1)'></body></html>",
    )
    write_file(docs / "oversized.txt", "Z" * 2_100_000)

    # Files inside the scanned tree beyond max_depth 8.
    deep = docs
    for index in range(10):
        deep = deep / f"d{index}"
    write_file(deep / "too_deep.txt", "DEEP_SENTINEL_NEVER_READ")

    junction = None
    if os.name == "nt":
        candidate = docs / "junction_link"
        made = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(candidate), str(outside)],
            capture_output=True,
            text=True,
        )
        if made.returncode == 0 and candidate.exists():
            junction = candidate

    source_files = [
        path
        for path in docs.rglob("*")
        if path.is_file() and not (junction is not None and junction in path.parents)
    ]
    before = {
        str(path.relative_to(tmp_path)): (
            hashlib.sha256(path.read_bytes()).hexdigest(),
            path.stat().st_mtime_ns,
        )
        for path in source_files
    }

    out = tmp_path / "out" / "profile.json"
    code = main(
        [
            "--directory",
            str(docs),
            "--output",
            str(out),
            "--strategy",
            "full",
            "--max-selected-files",
            "50",
            "--max-file-size-bytes",
            "2000000",
            "--max-depth",
            "8",
            "--seed",
            "3",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.err
    raw = out.read_text(encoding="utf-8")
    profile = parse_document_profile_json(out.read_bytes())
    warning_codes = {warning.code for warning in profile.warnings}

    assert "directory_depth_limit_reached" in warning_codes
    if junction is not None:
        assert "links_skipped" in warning_codes
    assert "OUTSIDE_SENTINEL_NEVER_READ" not in raw
    assert "DEEP_SENTINEL_NEVER_READ" not in raw
    assert "HELLO_ENTITY" not in raw
    assert "VBA_SENTINEL_never_executed" not in raw
    assert "BAD_SCRIPT" not in raw
    assert "127.0.0.1" not in raw
    assert profile.counts.failed >= 3  # xxe/bomb/locked/corrupt
    assert any(item.failure_reason and item.failure_reason.value == "encrypted" for item in profile.files)

    after_source_files = [
        path
        for path in docs.rglob("*")
        if path.is_file() and not (junction is not None and junction in path.parents)
    ]
    assert {str(p.relative_to(tmp_path)) for p in after_source_files} == set(before)
    for path in after_source_files:
        key = str(path.relative_to(tmp_path))
        digest, mtime_ns = before[key]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, path
        assert path.stat().st_mtime_ns == mtime_ns, path
    assert not (docs / "profile.json").exists()
    assert is_link_or_junction(outside / "leak.txt") is False
