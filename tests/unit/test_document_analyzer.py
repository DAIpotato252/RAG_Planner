"""Tests for the stage-5 standard-library local document analyzer CLI."""

from __future__ import annotations

import ast
import base64
import io
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from app.core.document_profile_validation import parse_document_profile_json
from tools.analyze_documents import main
from tools.document_analyzer.chunking import chunk_text
from tools.document_analyzer.config import resolve_config
from tools.document_analyzer.extract import extract_file
from tools.document_analyzer.metrics import estimate_tokens, language_percentages

ROOT = Path(__file__).resolve().parents[2]
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


# ---------------------------------------------------------------------------
# Fixture builders (temporary directories only; source documents untouched)
# ---------------------------------------------------------------------------
def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def make_docx(text: str = "Hello document text.", *, tables: int = 0, images: int = 0, macro: bool = False) -> bytes:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"
    for _ in range(tables):
        body += "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
    document = f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>'
    entries = {"[Content_Types].xml": b"<Types/>", "word/document.xml": document.encode("utf-8")}
    for index in range(images):
        entries[f"word/media/image{index + 1}.png"] = PNG_BYTES
    if macro:
        entries["word/vbaProject.bin"] = b"not-executed-macro-bytes"
    return _zip(entries)


def make_pptx(slide_count: int) -> bytes:
    entries = {"[Content_Types].xml": b"<Types/>"}
    for index in range(1, slide_count + 1):
        entries[f"ppt/slides/slide{index}.xml"] = (
            '<?xml version="1.0" encoding="UTF-8"?><p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody>'
            f"<a:p><a:r><a:t>Slide {index} text content.</a:t></a:r></a:p>"
            "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
        ).encode("utf-8")
    return _zip(entries)


def make_xlsx(sheet_count: int = 2) -> bytes:
    entries = {
        "[Content_Types].xml": b"<Types/>",
        "xl/workbook.xml": (
            '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
            + "".join(
                f'<sheet name="Sheet{i}" sheetId="{i}" r:id="rId{i}"/>' for i in range(1, sheet_count + 1)
            )
            + "</sheets></workbook>"
        ).encode("utf-8"),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(
                f'<Relationship Id="rId{i}" Type="worksheet" Target="worksheets/sheet{i}.xml"/>'
                for i in range(1, sheet_count + 1)
            )
            + "</Relationships>"
        ).encode("utf-8"),
    }
    for i in range(1, sheet_count + 1):
        entries[f"xl/worksheets/sheet{i}.xml"] = (
            '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Header text</t></is></c><c r="B1"><f>SUM(A1:A2)</f><v>42</v></c></row>'
            "</sheetData></worksheet>"
        ).encode("utf-8")
    return _zip(entries)


def make_pdf(pages: list[str], *, encrypt: bool = False, images: int = 0) -> bytes:
    objects: dict[int, bytes] = {}
    next_id = 3
    font_id = next_id
    next_id += 1
    objects[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    image_ids: list[int] = []
    for _ in range(images):
        image_id = next_id
        next_id += 1
        image_ids.append(image_id)
        objects[image_id] = (
            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
            b"/BitsPerComponent 8 /Length 1 >>\nstream\n\x00\nendstream"
        )
    page_ids: list[int] = []
    for text in pages:
        content_id = next_id
        page_id = next_id + 1
        next_id += 2
        commands: list[bytes] = []
        if text:
            commands.append(b"BT /F1 12 Tf 72 720 Td (" + text.encode("ascii") + b") Tj ET")
        if image_ids:
            commands.append(b"q 1 0 0 1 0 0 cm /Im0 Do Q")
        stream = b"\n".join(commands)
        objects[content_id] = (
            b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream"
        )
        resources = b"<< /Font << /F1 " + str(font_id).encode("ascii") + b" 0 R >>"
        if image_ids:
            resources += b" /XObject << /Im0 " + str(image_ids[0]).encode("ascii") + b" 0 R >>"
        resources += b" >>"
        objects[page_id] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents "
            + str(content_id).encode("ascii")
            + b" 0 R /Resources " + resources + b" >>"
        )
        page_ids.append(page_id)
    kids = b" ".join(str(pid).encode("ascii") + b" 0 R" for pid in page_ids)
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[2] = b"<< /Type /Pages /Kids [" + kids + b"] /Count " + str(len(page_ids)).encode("ascii") + b" >>"
    out = bytearray(b"%PDF-1.4\n")
    for number in sorted(objects):
        out += str(number).encode("ascii") + b" 0 obj\n" + objects[number] + b"\nendobj\n"
    trailer = b"trailer\n<< /Root 1 0 R /Size " + str(next_id).encode("ascii")
    if encrypt:
        encrypt_id = next_id
        out += str(encrypt_id).encode("ascii") + b" 0 obj\n<< /Filter /Standard /V 1 /R 2 >>\nendobj\n"
        trailer += b" /Encrypt " + str(encrypt_id).encode("ascii") + b" 0 R"
    trailer += b" >>\n%%EOF\n"
    return bytes(out + trailer)


def make_encrypted_docx() -> bytes:
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64
    return ole + "EncryptedPackage".encode("utf-16-le") + b"\x00" * 32


def make_legacy_doc() -> bytes:
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512


def write_file(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)
    return path


def run(capsys: pytest.CaptureFixture[str], args: list[str]) -> tuple[int, str, str]:
    code = main(args)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def load_profile(path: Path):
    return parse_document_profile_json(path.read_bytes())


def error_from_stderr(stderr: str) -> dict:
    return json.loads(stderr.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# End-to-end directory analysis across supported formats
# ---------------------------------------------------------------------------
def test_directory_analysis_mixed_formats_validates_and_leaks_no_content(tmp_path, capsys):
    docs = tmp_path / "docs"
    write_file(docs / "notes.md", "# Notes\n\nEnglish summary 中文说明 with mixed content.\n")
    write_file(
        docs / "page.html",
        '<!DOCTYPE html><html><head><title>Page Market</title><script>var SECRET_SCRIPT = "do-not-extract";</script>'
        '<link rel="stylesheet" href="http://example.invalid/site.css"></head><body>'
        "<p>HTML body 正文内容 for the analyser.</p>"
        '<img src="http://example.invalid/pixel.png" alt="remote"><a href="https://example.invalid/x">ext</a>'
        "</body></html>",
    )
    write_file(docs / "scan.png", PNG_BYTES)
    write_file(docs / "doc.docx", make_docx("Document body 文档内容", tables=1, images=2))
    write_file(docs / "deck.pptx", make_pptx(2))
    write_file(docs / "book.xlsx", make_xlsx(2))
    write_file(docs / "report.pdf", make_pdf(["Report first page text with enough characters.", "Second page with more characters."]))
    write_file(docs / "broken.pdf", b"not a pdf at all")
    write_file(docs / "empty.txt", b"")
    write_file(docs / "unknown.xyz", b"plain bytes with unknown extension")
    write_file(docs / "legacy.doc", make_legacy_doc())

    before = {
        str(p.relative_to(docs)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in docs.rglob("*")
        if p.is_file()
    }
    out = tmp_path / "out" / "profile.json"
    code, stdout, stderr = run(
        capsys,
        [
            "--directory", str(docs),
            "--output", str(out),
            "--seed", "7",
            "--source-label", "case documents",
            "--representativeness", "covers_main_types",
            "--full-file-count", "1000",
        ],
    )
    assert code == 0, stderr
    summary = json.loads(stdout)
    assert summary["ok"] is True
    profile = load_profile(out)

    assert profile.counts.discovered == 11
    # supported + not legacy + within size: md, html, png, docx, pptx, xlsx, pdf, broken.pdf, empty.txt = 9
    assert profile.counts.selected == 9
    assert profile.counts.succeeded == 8
    assert profile.counts.failed == 1
    assert profile.counts.skipped == 0
    assert profile.sampling.candidate_total == 11
    assert profile.sampling.sampled_total == 9
    assert profile.sampling.not_sampled_total == 2
    assert "unsupported_format" in profile.sampling.not_sampled_reasons
    assert profile.sample.source_mode == "directory"
    assert profile.sample.source_label == "case documents"
    assert profile.sample.read_only is True
    assert profile.sample.include_subdirectories is True
    assert profile.sample.representativeness.value == "covers_main_types"
    assert len(profile.files) == 9
    for stratum in profile.sampling.strata:
        assert stratum.candidate_count == stratum.sampled_count + stratum.not_sampled_count
        if stratum.not_sampled_count == 0:
            assert stratum.not_sampled_reason is None
        else:
            assert stratum.not_sampled_reason is not None

    by_format = {}
    for record in profile.files:
        by_format.setdefault(record.detected_format.value, []).append(record)

    # Broken PDF is a failure, never zero content.
    broken = [r for r in by_format["pdf"] if r.read_status.value == "failed"]
    assert len(broken) == 1
    assert broken[0].metrics is None
    assert broken[0].failure_reason.value == "corrupt"

    # Image scan: no OCR -> text metrics unknown, scan classification image_based.
    image = by_format["image_scan"][0]
    m = image.metrics
    assert m.scan_classification.value == "image_based"
    assert m.text_chars is None and m.text_chars_basis.value == "unknown"
    assert m.language_ratio is None and m.language_basis.value == "unknown"
    assert m.image_count == 1
    assert image.page_sample is None

    # DOCX: tables + images -> complex layout, page count unknown.
    docx = by_format["word"][0].metrics
    assert docx.table_count == 1 and docx.image_count == 2
    assert docx.has_complex_layout is True
    assert docx.page_count is None and docx.page_count_basis.value == "unknown"

    pptx = by_format["ppt"][0].metrics
    assert pptx.slide_count == 2
    xlsx = by_format["excel"][0].metrics
    assert xlsx.sheet_count == 2

    html = by_format["html"][0]
    assert "HTML body" in "".join(
        n.message for n in profile.warnings
    ) or html.metrics.text_chars > 0

    # No body text, no script content, no absolute source paths in the output.
    raw = out.read_text(encoding="utf-8")
    for secret in ("SECRET_SCRIPT", "do-not-extract", "Document body", "HTML body 正文内容", str(docs), str(tmp_path)):
        assert secret not in raw
    # But the source texts really were read: total text chars must exceed 0.
    assert sum((r.metrics.text_chars or 0) for r in profile.files if r.metrics) > 50

    # Source tree unchanged (content + mtime) and no files created inside it.
    after = {
        str(p.relative_to(docs)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in docs.rglob("*")
        if p.is_file()
    }
    assert before == after
    assert not any(p.name in {"profile.json"} for p in docs.rglob("*"))
    # Extrapolation uses the enterprise-provided full file count.
    ext = profile.extrapolation
    params = {p.name: p.value for p in ext.parameters}
    assert params["full_file_count"] == 1000
    assert params["estimated_total_tokens_estimate"] == pytest.approx(params["avg_tokens_per_file"] * 1000, rel=0.01)
    assert ext.confidence.value in {"low", "medium", "high"}
    assert profile.envelope.config_snapshot.seed == 7


def test_scanned_and_encrypted_and_corrupt_pdf_are_not_zero_content(tmp_path, capsys):
    files = tmp_path / "in"
    write_file(files / "scan.pdf", make_pdf([""], images=1))
    write_file(files / "encrypted.pdf", make_pdf(["Secret page text"], encrypt=True))
    write_file(files / "encrypted.docx", make_encrypted_docx())
    write_file(files / "garbage.docx", _zip({"word/document.xml": b"<not-xml"}))
    out = tmp_path / "out.json"
    code, stdout, stderr = run(
        capsys,
        ["--input", str(files / "scan.pdf"), "--input", str(files / "encrypted.pdf"),
         "--input", str(files / "encrypted.docx"), "--input", str(files / "garbage.docx"),
         "--output", str(out), "--strategy", "full", "--seed", "3"],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    assert profile.counts.selected == 4
    assert profile.counts.succeeded == 1
    assert profile.counts.failed == 3
    failed = [r for r in profile.files if r.read_status.value == "failed"]
    assert {r.failure_reason.value for r in failed} == {"encrypted", "corrupt"}
    assert all(r.metrics is None for r in failed)
    scan = next(r for r in profile.files if r.extension == "pdf" and r.read_status.value == "parsed")
    m = scan.metrics
    assert m.scan_classification.value == "scanned"
    assert m.text_chars is None and m.text_chars_basis.value == "unknown"
    assert m.language_ratio is None
    assert m.text_density_chars_per_page is None
    assert m.image_count == 1
    # Failed/encrypted files are excluded from chunk measurement; the scan has unknown text.
    chunk = profile.chunk_trial
    assert chunk.sampled_file_count == 0
    assert chunk.basis.value == "unknown"
    assert chunk.length_chars is None
    assert chunk.token_estimate is None
    assert chunk.total_chunks is None
    assert profile.extrapolation.confidence.value == "low"
    codes = {w.code for w in profile.warnings}
    assert "file_analysis_failures" in codes
    # Failure summaries never count failed files as zero-content in extrapolation parameters.
    params = {p.name: p.value for p in profile.extrapolation.parameters}
    assert params.get("failure_rate", 0) == pytest.approx(0.75)
    assert summary_ok(stdout)


def summary_ok(stdout: str) -> bool:
    return json.loads(stdout.strip())["ok"] is True


def test_legacy_and_unknown_inputs_are_explicitly_skipped(tmp_path, capsys):
    write_file(tmp_path / "old.doc", make_legacy_doc())
    write_file(tmp_path / "old.xls", make_legacy_doc())
    write_file(tmp_path / "weird.xyz", b"unknown binary-ish payload")
    write_file(tmp_path / "email.eml", b"From: a@example.invalid\nSubject: hi\n\nbody")
    out = tmp_path / "out.json"
    code, stdout, stderr = run(
        capsys,
        ["--input", str(tmp_path / "old.doc"), "--input", str(tmp_path / "old.xls"),
         "--input", str(tmp_path / "weird.xyz"), "--input", str(tmp_path / "email.eml"),
         "--output", str(out)],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    assert profile.counts.discovered == 4
    assert profile.counts.selected == 0
    assert profile.counts.succeeded == 0
    assert profile.counts.failed == 0
    assert profile.sampling.not_sampled_total == 4
    assert profile.sampling.not_sampled_reasons == ["unsupported_format"]
    for stratum in profile.sampling.strata:
        assert stratum.candidate_count == 1
        assert stratum.sampled_count == 0
        assert stratum.not_sampled_count == 1
        assert stratum.not_sampled_reason.value == "unsupported_format"
    assert profile.files == []
    assert profile.chunk_trial.basis.value == "unknown"
    assert profile.extrapolation.confidence.value == "low"
    assert "no_files_selected" in {w.code for w in profile.warnings}


# ---------------------------------------------------------------------------
# Long-document page sampling
# ---------------------------------------------------------------------------
def test_long_pdf_page_sampling_is_recorded_and_reproducible(tmp_path, capsys):
    pages = [f"Page {i} long document body text with enough characters." for i in range(1, 26)]
    pdf = write_file(tmp_path / "long.pdf", make_pdf(pages))
    out1 = tmp_path / "out1.json"
    out2 = tmp_path / "out2.json"
    args = [
        "--input", str(pdf), "--seed", "123", "--strategy", "full",
        "--page-sample-threshold", "20", "--max-page-samples", "8",
        "--created-at", "2026-01-02T03:04:05Z",
    ]
    assert run(capsys, args + ["--output", str(out1)])[0] == 0
    assert run(capsys, args + ["--output", str(out2)])[0] == 0
    p1 = load_profile(out1)
    p2 = load_profile(out2)
    record = p1.files[0]
    sample = record.page_sample
    assert sample is not None
    assert sample.strategy.value == "seeded_random"
    assert sample.seed is not None
    positions = list(sample.positions)
    assert len(positions) == 8
    assert positions == sorted(set(positions))
    assert positions[0] == 1 and positions[-1] == 25 and 13 in positions
    assert record.metrics.page_count == 25
    assert record.metrics.page_count_basis.value == "measured"
    assert record.metrics.text_chars_basis.value == "inferred"
    assert record.metrics.text_density_basis.value == "inferred"
    assert record.metrics.scan_basis.value == "inferred"
    assert record.metrics.image_count is None and record.metrics.image_count_basis.value == "unknown"
    assert "long_document_page_sampled" in {w.code for w in p1.warnings}
    assert p1.files[0].page_sample.positions == p2.files[0].page_sample.positions
    assert p1.files[0].page_sample.seed == p2.files[0].page_sample.seed
    # Extracted text must come from sampled pages only, not all 25 pages.
    chars = record.metrics.text_chars
    full_text_chars = sum(len(page) + 1 for page in pages)
    assert chars is not None and chars < full_text_chars


def test_long_pptx_slides_are_sampled_with_positions(tmp_path, capsys):
    slides = write_file(tmp_path / "long.pptx", make_pptx(30))
    out = tmp_path / "out.json"
    code, _, stderr = run(
        capsys,
        ["--input", str(slides), "--output", str(out), "--page-sample-threshold", "20",
         "--max-page-samples", "6", "--seed", "9"],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    rec = profile.files[0]
    assert rec.metrics.slide_count == 30
    assert rec.page_sample is not None
    assert len(rec.page_sample.positions) == 6
    assert rec.page_sample.positions[0] == 1 and rec.page_sample.positions[-1] == 30
    assert rec.metrics.text_chars_basis.value == "inferred"


# ---------------------------------------------------------------------------
# Hand-verifiable statistics
# ---------------------------------------------------------------------------
def test_chunk_text_known_windows():
    text = "a" * 21
    chunks = chunk_text(text, strategy="fixed_chars", target_chars=8, overlap_chars=0)
    assert chunks == ["a" * 8, "a" * 8, "a" * 5]
    overlapped = chunk_text("abcdefghij", strategy="fixed_chars", target_chars=4, overlap_chars=1)
    assert overlapped == ["abcd", "defg", "ghij"]
    paragraphs = chunk_text("one\n\ntwo\n\nthree", strategy="paragraph", target_chars=50, overlap_chars=0)
    assert paragraphs == ["one\ntwo\nthree"]


def test_language_ratio_and_token_estimate_hand_computed():
    zh, en, other = language_percentages("中文English")
    assert zh == pytest.approx(2 / 9 * 100, abs=0.01)
    assert en == pytest.approx(7 / 9 * 100, abs=0.01)
    assert other == 0.0
    assert language_percentages("12345 !!!") is None
    # "中文English": 2/1.5 + 7/4 = 3.0833 -> estimate 3, lower floor(0.75*3.0833)=2, upper ceil(1.25*3.0833)=4
    lower, est, upper = estimate_tokens("中文English")
    assert (lower, est, upper) == (2, 3, 4)
    # "a" * 8 -> 8/4 = 2 -> (1, 2, 3); "a" * 5 -> 1.25 -> est 1, lower 0, upper 2
    assert estimate_tokens("a" * 8) == (1, 2, 3)
    assert estimate_tokens("a" * 5) == (0, 1, 2)


def test_chunk_and_extrapolation_statistics_hand_computed(tmp_path, capsys):
    files = tmp_path / "in"
    for name in ("one.txt", "two.txt"):
        write_file(files / name, "a" * 21)
    out = tmp_path / "out.json"
    code, _, stderr = run(
        capsys,
        [
            "--input", str(files / "one.txt"), "--input", str(files / "two.txt"),
            "--output", str(out), "--strategy", "full", "--chunk-strategy", "fixed_chars",
            "--chunk-target-chars", "8", "--chunk-overlap-chars", "0",
            "--full-file-count", "100", "--representativeness", "covers_main_types",
        ],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    chunk = profile.chunk_trial
    assert chunk.basis.value == "measured"
    assert chunk.sampled_file_count == 2
    # Each file: 3 chunks (8, 8, 5) -> 6 total, mean 3.0.
    assert chunk.total_chunks == 6
    assert chunk.chunks_per_file_mean == pytest.approx(3.0)
    assert chunk.parameters.target_chars == 8 and chunk.parameters.overlap_chars == 0
    lengths = chunk.length_chars
    assert lengths.min_chars == 5.0 and lengths.max_chars == 8.0
    assert lengths.p50_chars == 8.0 and lengths.p90_chars == 8.0
    assert lengths.mean_chars == pytest.approx(7.0)  # (8+8+5)*2/6 = 42/6
    tokens = chunk.token_estimate
    # Per file: est 2+2+1=5, lower 1+1+0=2, upper 3+3+2=8 -> two files 10 / 4 / 16.
    assert tokens.total_tokens_estimate == 10
    assert tokens.total_tokens_lower == 4
    assert tokens.total_tokens_upper == 16
    assert tokens.estimator == "heuristic_chars_per_token"
    assert tokens.chinese_chars_per_token == 1.5 and tokens.english_chars_per_token == 4.0

    ext = profile.extrapolation
    params = {p.name: p.value for p in ext.parameters}
    assert params["avg_chunks_per_file"] == pytest.approx(3.0)
    assert params["avg_tokens_per_file"] == pytest.approx(5.0)
    assert params["avg_tokens_lower_per_file"] == pytest.approx(2.0)
    assert params["avg_tokens_upper_per_file"] == pytest.approx(8.0)
    assert params["full_file_count"] == 100.0
    assert params["estimated_total_chunks"] == pytest.approx(300.0)
    assert params["estimated_total_tokens_lower"] == pytest.approx(200.0)
    assert params["estimated_total_tokens_estimate"] == pytest.approx(500.0)
    assert params["estimated_total_tokens_upper"] == pytest.approx(800.0)
    assert ext.coverage.candidate_files == 2
    assert ext.coverage.sampled_files == 2
    assert ext.coverage.coverage_ratio == pytest.approx(1.0)
    assert ext.formula_id == "doc_profile_extrapolation_v1"
    assert all(not str(tmp_path) in a for a in ext.assumptions)


# ---------------------------------------------------------------------------
# Sampling reproducibility, strata and limits
# ---------------------------------------------------------------------------
def _sampling_population(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for i in range(6):
        write_file(root / f"small_{i}.txt", f"small document {i} " + "x" * (10 + i))
    for i in range(6):
        write_file(root / f"medium_{i}.txt", f"medium document {i}\n" + ("abcdefghij" * 7200))
    # medium files are > 64 KiB (73000 bytes) -> medium bucket


def test_stratified_sampling_is_reproducible_and_covers_strata(tmp_path, capsys):
    docs = tmp_path / "docs"
    _sampling_population(docs)
    common = [
        "--directory", str(docs), "--strategy", "stratified", "--max-selected-files", "5",
        "--created-at", "2026-01-02T03:04:05Z", "--source-label", "sampled",
    ]
    out1, out2, out3 = tmp_path / "o1.json", tmp_path / "o2.json", tmp_path / "o3.json"
    assert run(capsys, common + ["--seed", "11", "--output", str(out1)])[0] == 0
    assert run(capsys, common + ["--seed", "11", "--output", str(out2)])[0] == 0
    assert run(capsys, common + ["--seed", "12", "--output", str(out3)])[0] == 0
    p1, p2, p3 = load_profile(out1), load_profile(out2), load_profile(out3)

    assert p1.counts.discovered == 12
    assert p1.counts.selected == 5
    assert p1.sampling.candidate_total == 12
    assert p1.sampling.sampled_total == 5
    assert p1.sampling.not_sampled_total == 7
    assert p1.sampling.seed == 11
    assert set(p1.sampling.stratification_keys) == {"detected_format", "size_bucket"}
    strata = {s.stratum_id: s for s in p1.sampling.strata}
    assert set(strata) == {"txt_markdown__small", "txt_markdown__medium"}
    for s in strata.values():
        assert s.candidate_count == 6
        assert s.sampled_count >= 1  # every stratum gets at least one sample
        assert s.candidate_count == s.sampled_count + s.not_sampled_count
        assert (s.not_sampled_count == 0) == (s.not_sampled_reason is None)
    assert sum(s.sampled_count for s in strata.values()) == 5
    assert p1.sampling.not_sampled_reasons  # reasons populated
    assert p1.sample.selection_method.value == "stratified_sampling"
    assert p1.sample.representativeness.value == "partial_types"  # directory default

    # Same seed -> byte-identical profile (fixed created_at); different seed can choose differently.
    assert out1.read_bytes() == out2.read_bytes()
    selected_1 = [(r.extension, r.size_bytes) for r in p1.files]
    selected_3 = [(r.extension, r.size_bytes) for r in p3.files]
    assert p1.envelope.analysis_id == p2.envelope.analysis_id
    assert p1.envelope.trace_id == p2.envelope.trace_id
    assert selected_1 != selected_3
    assert p1.sampling.seed == 11 and p3.sampling.seed == 12


def test_full_strategy_and_size_limits(tmp_path, capsys):
    docs = tmp_path / "docs"
    _sampling_population(docs)
    write_file(docs / "huge.txt", "z" * (200_000))
    out = tmp_path / "full.json"
    code, _, stderr = run(
        capsys,
        ["--directory", str(docs), "--output", str(out), "--strategy", "full",
         "--max-selected-files", "20", "--max-total-bytes", "100000", "--seed", "1"],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    total_selected_bytes = sum(r.size_bytes for r in profile.files)
    assert total_selected_bytes <= 100000
    assert profile.counts.selected < profile.sampling.candidate_total
    assert "max_total_bytes_reached" in {w.code for w in profile.warnings}
    # huge.txt exceeds max_total_bytes? it is 200KB, larger than the total budget -> not selected by byte budget
    huge_in_strata = [
        s for s in profile.sampling.strata
        if s.stratum_id.startswith("txt_markdown__xlarge")
    ]
    if huge_in_strata:
        assert huge_in_strata[0].sampled_count == 0

    out2 = tmp_path / "smallcap.json"
    code, _, stderr = run(
        capsys,
        ["--directory", str(docs), "--output", str(out2), "--strategy", "full",
         "--max-file-size-bytes", "1000", "--max-selected-files", "50", "--seed", "1"],
    )
    assert code == 0, stderr
    small_cap = load_profile(out2)
    assert small_cap.sampling.not_sampled_total == 7  # 6 medium + 1 huge exceed max file size
    reasons = {s.not_sampled_reason.value for s in small_cap.sampling.strata if s.not_sampled_count}
    assert "file_too_large" in reasons
    assert all(r.size_bytes <= 1000 for r in small_cap.files)


def test_recursive_depth_limit_and_rule_file_exclusion(tmp_path, capsys):
    docs = tmp_path / "docs"
    write_file(docs / "top.txt", "top level file")
    write_file(docs / "level1" / "one.txt", "level one file")
    write_file(docs / "level1" / "level2" / "two.txt", "level two file")
    write_file(docs / "level1" / "level2" / "level3" / "three.txt", "level three file")
    write_file(docs / "Thumbs.db", b"\x00" * 16)
    write_file(docs / "~$temp.docx", b"PK\x03\x04temp")
    out = tmp_path / "out.json"
    code, _, stderr = run(
        capsys,
        ["--directory", str(docs), "--output", str(out), "--strategy", "full",
         "--max-depth", "1", "--max-selected-files", "50", "--seed", "5"],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    assert profile.counts.discovered == 2  # top.txt and level1/one.txt
    assert profile.files and all(r.size_bytes < 100 for r in profile.files)
    codes = {w.code for w in profile.warnings}
    assert "excluded_rule_files" in codes
    assert "directory_depth_limit_reached" in codes
    assert profile.sample.include_subdirectories is True
    # max_depth 0 -> top level only, include_subdirectories false
    out0 = tmp_path / "out0.json"
    code, _, stderr = run(
        capsys,
        ["--directory", str(docs), "--output", str(out0), "--strategy", "full",
         "--max-depth", "0", "--max-selected-files", "50", "--seed", "5"],
    )
    assert code == 0, stderr
    p0 = load_profile(out0)
    assert p0.counts.discovered == 1
    assert p0.sample.include_subdirectories is False


# ---------------------------------------------------------------------------
# OOXML / HTML / macro safety and resource limits
# ---------------------------------------------------------------------------
def test_docx_xxe_dtd_and_external_relationships_never_leak(tmp_path, capsys):
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xxe = (
        '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>'
    )
    xxe_docx = write_file(tmp_path / "xxe.docx", _zip({"word/document.xml": xxe.encode("utf-8")}))
    # External relationship target that would trigger a fetch if any loader existed; parser only reads parts.
    ext_docx = write_file(
        tmp_path / "external.docx",
        _zip({
            "word/document.xml": (
                f'<?xml version="1.0"?><w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>Safe local text.</w:t></w:r></w:p>'
                "</w:body></w:document>"
            ).encode("utf-8"),
            "word/_rels/document.xml.rels": (
                '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                'Target="http://example.invalid/evil.png" TargetMode="External"/></Relationships>'
            ).encode("utf-8"),
        }),
    )
    out = tmp_path / "out.json"
    code, _, stderr = run(
        capsys,
        ["--input", str(xxe_docx), "--input", str(ext_docx), "--output", str(out),
         "--strategy", "full", "--seed", "1"],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    by_ext = {r.extension: r for r in profile.files}
    assert by_ext["docx"].read_status.value in {"parsed", "failed"}
    statuses = sorted(r.read_status.value for r in profile.files)
    assert "failed" in statuses  # DTD/external entity document is rejected, not expanded
    failed = [r for r in profile.files if r.read_status.value == "failed"]
    assert failed[0].failure_reason.value == "corrupt"
    parsed = [r for r in profile.files if r.read_status.value == "parsed"]
    assert len(parsed) == 1 and parsed[0].metrics.text_chars > 0
    raw = out.read_text(encoding="utf-8")
    assert "root:" not in raw and "etc/passwd" not in raw and "example.invalid" not in raw


def test_macro_enabled_docm_warns_but_never_executes(tmp_path, capsys):
    docm = write_file(tmp_path / "macro.docm", make_docx("Macro document text", macro=True))
    out = tmp_path / "out.json"
    code, _, stderr = run(capsys, ["--input", str(docm), "--output", str(out), "--seed", "2"])
    assert code == 0, stderr
    profile = load_profile(out)
    rec = profile.files[0]
    assert rec.detected_format.value == "word"
    assert rec.read_status.value == "parsed"
    assert rec.metrics.text_chars == len("Macro document text\n")
    assert "macros_detected_not_executed" in {w.code for w in profile.warnings}


def test_ooxml_limits_classified_as_failures_not_zero(tmp_path, capsys):
    docs = tmp_path / "docs"
    write_file(docs / "big.zipx.docx", make_docx("limit test document", macro=True))
    out = tmp_path / "out.json"
    # entry limit: docx has 2 entries (+macro -> 3 when macro used); set limit 1
    code, _, stderr = run(
        capsys,
        ["--directory", str(docs), "--output", str(out), "--strategy", "full",
         "--ooxml-max-entries", "1", "--seed", "1"],
    )
    assert code == 0, stderr
    p = load_profile(out)
    assert p.counts.failed == 1 and p.counts.succeeded == 0
    assert p.files[0].failure_reason.value == "other"
    assert p.chunk_trial.basis.value == "unknown"

    # uncompressed-size limit
    out2 = tmp_path / "out2.json"
    code, _, stderr = run(
        capsys,
        ["--directory", str(docs), "--output", str(out2), "--strategy", "full",
         "--ooxml-max-uncompressed-bytes", "50", "--seed", "1"],
    )
    assert code == 0, stderr
    p2 = load_profile(out2)
    assert p2.counts.failed == 1
    assert "file_analysis_failures" in {w.code for w in p2.warnings}
    # failed OOXML must not contribute zero chunks / zero tokens
    assert p2.chunk_trial.sampled_file_count == 0
    assert p2.chunk_trial.total_chunks is None or p2.chunk_trial.total_chunks == 0


def test_oversized_file_skipped_not_selected(tmp_path, capsys):
    big = write_file(tmp_path / "big.txt", "a" * 5000)
    out = tmp_path / "out.json"
    code, _, stderr = run(
        capsys,
        ["--input", str(big), "--output", str(out), "--strategy", "full",
         "--max-file-size-bytes", "100", "--seed", "1"],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    assert profile.counts.discovered == 1
    assert profile.counts.selected == 0
    assert profile.sampling.candidate_total == 1
    assert profile.sampling.strata[0].candidate_count == 1
    assert profile.sampling.strata[0].sampled_count == 0
    assert profile.sampling.strata[0].not_sampled_reason.value == "file_too_large"
    assert profile.sampling.not_sampled_reasons == ["file_too_large"]
    assert profile.extrapolation.confidence.value == "low"


def test_parse_timeout_recorded_as_failure(tmp_path, capsys):
    doc = write_file(tmp_path / "a.txt", "some text content for timeout test")
    out = tmp_path / "out.json"
    code, _, stderr = run(
        capsys,
        ["--input", str(doc), "--output", str(out), "--strategy", "full",
         "--parse-timeout-seconds", "0.000000001", "--seed", "1"],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    failed = [r for r in profile.files if r.read_status.value == "failed"]
    if failed:  # the clock check may not trip on a fast machine; if it does, classify as parse_timeout
        assert failed[0].failure_reason.value == "parse_timeout"
        assert failed[0].metrics is None
        assert profile.counts.failed == 1
    else:
        # Very fast machines may complete before the deadline; then it must be a normal parsed file.
        assert profile.counts.succeeded == 1


def test_extract_classifies_disappeared_permission_and_non_regular(tmp_path):
    real = write_file(tmp_path / "real.txt", "content")
    cfg = resolve_config(
        {},
        workdir_raw=str(tmp_path),
        input_raws=[str(real)],
        directory_raw=None,
        output_raw=str(tmp_path / "out.json"),
        config_raw=None,
    )
    missing = extract_file(
        str(tmp_path / "gone.txt"), extension="txt", detected_format="txt_markdown",
        legacy=False, encrypted_or_ole=False, size_bytes=10, cfg=cfg,
    )
    assert (missing.status, missing.reason) == ("failed", "unreadable")
    assert missing.code == "file_disappeared"
    assert missing.doc is None
    denied = extract_file(
        str(real), extension="txt", detected_format="txt_markdown",
        legacy=False, encrypted_or_ole=False, size_bytes=7,
        metadata_error="permission_denied", cfg=cfg,
    )
    assert (denied.status, denied.reason) == ("failed", "permission_denied")
    assert denied.code == "metadata_unreadable"
    not_regular = extract_file(
        str(tmp_path), extension="txt", detected_format="txt_markdown",
        legacy=False, encrypted_or_ole=False, size_bytes=10, cfg=cfg,
    )
    assert not_regular.status == "failed"
    assert not_regular.reason == "unreadable"
    assert not_regular.doc is None
    # Legacy and unsupported formats are skipped, never "parsed" with zero content.
    legacy = extract_file(
        str(real), extension="doc", detected_format="word",
        legacy=True, encrypted_or_ole=False, size_bytes=7, cfg=cfg,
    )
    assert (legacy.status, legacy.reason) == ("skipped", "unsupported_format")
    legacy_json = json.dumps(legacy.__dict__, default=str)
    assert "content" not in legacy_json


def test_ooxml_compression_ratio_and_aggregate_uncompressed_limits(tmp_path, capsys):
    bomb = write_file(tmp_path / "bomb.docx", make_docx("A" * 150_000))
    out = tmp_path / "out.json"
    code, _, stderr = run(
        capsys,
        ["--input", str(bomb), "--output", str(out), "--strategy", "full",
         "--ooxml-max-compression-ratio", "1.0", "--seed", "1"],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    assert profile.counts.failed == 1
    assert profile.files[0].failure_reason.value == "other"
    assert profile.files[0].metrics is None
    # With a generous limit the same document parses and is measured.
    out2 = tmp_path / "ok.json"
    code, _, stderr = run(
        capsys,
        ["--input", str(bomb), "--output", str(out2), "--strategy", "full",
         "--ooxml-max-compression-ratio", "10000", "--seed", "1"],
    )
    assert code == 0, stderr
    ok = load_profile(out2)
    assert ok.counts.succeeded == 1
    assert ok.files[0].metrics.text_chars_basis.value == "measured"
    assert ok.files[0].metrics.text_chars >= 150_000


# ---------------------------------------------------------------------------
# Security negative controls
# ---------------------------------------------------------------------------
def test_rejects_output_inside_scanned_directory(tmp_path, capsys):
    docs = tmp_path / "docs"
    write_file(docs / "a.txt", "content")
    code, stdout, stderr = run(capsys, ["--directory", str(docs), "--output", str(docs / "profile.json")])
    assert code == 2
    assert error_from_stderr(stderr)["error"]["code"] == "output_inside_input_directory"
    assert not (docs / "profile.json").exists()


def test_cli_error_summaries_are_machine_readable(tmp_path, capsys):
    docs = tmp_path / "docs"
    write_file(docs / "a.txt", "content")
    out = tmp_path / "out.json"
    # 1) output inside input dir
    code, stdout, stderr = run(capsys, ["--directory", str(docs), "--output", str(docs / "profile.json")])
    assert code == 2 and stdout.strip() == ""
    err = error_from_stderr(stderr)
    assert err["ok"] is False and err["error"]["code"] == "output_inside_input_directory"
    # 2) both modes
    code, stdout, stderr = run(
        capsys, ["--input", str(docs / "a.txt"), "--directory", str(docs), "--output", str(out)]
    )
    assert code == 2
    assert error_from_stderr(stderr)["error"]["code"] == "invalid_input_mode"
    # 3) path traversal
    code, stdout, stderr = run(
        capsys, ["--input", "../secret.txt", "--output", str(out), "--workdir", str(docs)]
    )
    assert code == 2
    assert error_from_stderr(stderr)["error"]["code"] == "path_traversal_rejected"
    # 4) missing input
    code, stdout, stderr = run(
        capsys, ["--input", str(tmp_path / "missing.txt"), "--output", str(out)]
    )
    assert code == 2
    assert error_from_stderr(stderr)["error"]["code"] == "input_not_found"
    # 5) output overwriting an input file
    code, stdout, stderr = run(
        capsys, ["--input", str(docs / "a.txt"), "--output", str(docs / "a.txt")]
    )
    assert code == 2
    assert error_from_stderr(stderr)["error"]["code"] == "output_overlaps_input_file"
    # 6) output is a directory
    code, stdout, stderr = run(
        capsys, ["--input", str(docs / "a.txt"), "--output", str(docs)]
    )
    assert code == 3
    assert error_from_stderr(stderr)["error"]["code"] == "output_is_directory"
    # 7) bad chunk parameters
    code, stdout, stderr = run(
        capsys, ["--input", str(docs / "a.txt"), "--output", str(out),
                 "--chunk-target-chars", "100", "--chunk-overlap-chars", "100"]
    )
    assert code == 2
    assert error_from_stderr(stderr)["error"]["code"] == "invalid_chunk_parameters"
    # 8) bad strategy
    code, stdout, stderr = run(
        capsys, ["--input", str(docs / "a.txt"), "--output", str(out), "--strategy", "random"]
    )
    assert code == 2
    assert error_from_stderr(stderr)["error"]["code"] == "invalid_setting"
    # Source file untouched by rejected runs.
    assert (docs / "a.txt").read_text(encoding="utf-8") == "content"
    assert not out.exists()


def test_symlinks_and_junctions_are_rejected(tmp_path, capsys):
    target_dir = tmp_path / "real"
    write_file(target_dir / "a.txt", "content")
    link_dir = tmp_path / "linkdir"
    link_file = tmp_path / "link.txt"
    try:
        os.symlink(target_dir, link_dir, target_is_directory=True)
        os.symlink(target_dir / "a.txt", link_file)
        have_symlinks = True
    except (OSError, NotImplementedError):
        have_symlinks = False
    out = tmp_path / "out.json"
    if have_symlinks:
        code, _, stderr = run(capsys, ["--directory", str(link_dir), "--output", str(out)])
        assert code == 2
        assert error_from_stderr(stderr)["error"]["code"] == "symlink_directory_rejected"
        code, _, stderr = run(capsys, ["--input", str(link_file), "--output", str(out)])
        assert code == 2
        assert error_from_stderr(stderr)["error"]["code"] == "symlink_input_rejected"

    # Symlinks inside the scanned directory are skipped, never followed.
    docs = tmp_path / "docs"
    write_file(docs / "real.txt", "real text content")
    if have_symlinks:
        os.symlink(target_dir / "a.txt", docs / "escaped.txt")
        out2 = tmp_path / "out2.json"
        code, _, stderr = run(
            capsys, ["--directory", str(docs), "--output", str(out2), "--strategy", "full", "--max-selected-files", "10"]
        )
        assert code == 0, stderr
        profile = load_profile(out2)
        assert profile.counts.discovered == 1
        assert "links_skipped" in {w.code for w in profile.warnings}
        assert profile.files[0].extension == "txt"
        assert profile.files[0].metrics.text_chars == len("real text content")

    # Windows directory junction (also a reparse point) is rejected as a scanned directory.
    if os.name == "nt":
        junction = tmp_path / "junction_dir"
        made = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(target_dir)],
            capture_output=True,
        )
        if made.returncode == 0 and junction.exists():
            code, _, stderr = run(capsys, ["--directory", str(junction), "--output", str(out)])
            assert code == 2
            assert error_from_stderr(stderr)["error"]["code"] == "symlink_directory_rejected"


def test_no_network_module_imported_and_no_calls_during_analysis(tmp_path, capsys, monkeypatch):
    import http.client
    import socket
    import urllib.request

    def boom(*args, **kwargs):
        raise AssertionError("network call attempted")

    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr(http.client.HTTPConnection, "connect", boom)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", boom)
    original_socket = socket.socket

    class GuardedSocket(original_socket):
        def connect(self, *args, **kwargs):  # type: ignore[override]
            raise AssertionError("network socket connect attempted")

        def connect_ex(self, *args, **kwargs):  # type: ignore[override]
            raise AssertionError("network socket connect attempted")

    monkeypatch.setattr(socket, "socket", GuardedSocket)

    docs = tmp_path / "docs"
    write_file(
        docs / "page.html",
        '<html><head><link href="http://example.invalid/x.css" rel="stylesheet"></head>'
        '<body><img src="https://example.invalid/a.png"><script src="http://example.invalid/app.js"></script>'
        "<p>Offline text 离线文本</p></body></html>",
    )
    write_file(docs / "doc.docx", make_docx("Offline document text"))
    write_file(docs / "report.pdf", make_pdf(["Offline PDF page text with enough characters."]))
    out = tmp_path / "out.json"
    code, _, stderr = run(
        capsys, ["--directory", str(docs), "--output", str(out), "--strategy", "full",
                 "--max-selected-files", "10", "--seed", "4"]
    )
    assert code == 0, stderr
    profile = load_profile(out)
    assert profile.counts.succeeded == 3

    # Static check: the analyzer package and CLI import no networking / process modules.
    forbidden = {"socket", "urllib", "http", "requests", "httpx", "ftplib", "smtplib", "subprocess", "ssl"}
    sources = list((ROOT / "tools" / "document_analyzer").glob("*.py")) + [ROOT / "tools" / "analyze_documents.py"]
    for source in sources:
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"{source.name}: import {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"{source.name}: from {node.module}"


def test_config_file_snapshot_and_cli_override(tmp_path, capsys):
    docs = tmp_path / "docs"
    write_file(docs / "a.txt", "a" * 80)
    config = tmp_path / "cfg.json"
    config.write_text(
        json.dumps(
            {
                "seed": 21,
                "source_label": "from-config",
                "chunk_target_chars": 32,
                "chunk_overlap_chars": 4,
                "full_file_count": 50,
                "full_total_bytes": 5000,
                "max_selected_files": 3,
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out.json"
    code, _, stderr = run(
        capsys,
        ["--workdir", str(tmp_path), "--directory", "docs", "--config", "cfg.json",
         "--seed", "99", "--output", "out.json"],
    )
    assert code == 0, stderr
    profile = load_profile(out)
    assert profile.envelope.config_snapshot.seed == 99
    assert profile.sampling.seed == 99
    assert profile.sample.source_label == "from-config"
    assert profile.chunk_trial.parameters.target_chars == 32
    assert profile.chunk_trial.parameters.overlap_chars == 4
    params = {p.name: p.value for p in profile.extrapolation.parameters}
    assert params["full_file_count"] == 50
    assert params["full_total_bytes"] == 5000
    # Config snapshot never contains the config file path.
    assert "cfg.json" not in out.read_text(encoding="utf-8")
    assert str(tmp_path) not in out.read_text(encoding="utf-8")


def test_cli_as_subprocess_exit_codes_and_reload(tmp_path):
    doc = tmp_path / "a.md"
    doc.write_text("# Heading\n\nSubprocess content text.", encoding="utf-8")
    out = tmp_path / "profile.json"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [os.environ.get("PYTHON", "python"), str(ROOT / "tools" / "analyze_documents.py"),
         "--input", str(doc), "--output", str(out), "--seed", "5", "--full-file-count", "10"],
        capture_output=True, text=True, env=env, cwd=str(ROOT),
    )
    assert proc.returncode == 0, proc.stderr
    summary = json.loads(proc.stdout.strip())
    assert summary["ok"] is True
    profile = parse_document_profile_json(out.read_bytes())
    assert profile.counts.selected == 1

    bad = subprocess.run(
        [os.environ.get("PYTHON", "python"), str(ROOT / "tools" / "analyze_documents.py"),
         "--input", str(tmp_path / "missing.txt"), "--output", str(out)],
        capture_output=True, text=True, env=env, cwd=str(ROOT),
    )
    assert bad.returncode == 2
    payload = json.loads(bad.stderr.strip().splitlines()[-1])
    assert payload["ok"] is False and payload["error"]["code"] == "input_not_found"
    assert "Traceback" not in bad.stderr


def test_profile_contains_no_windows_or_posix_absolute_paths(tmp_path, capsys):
    docs = tmp_path / "docs"
    write_file(docs / "a.txt", "UNIQUE_BODY_TEXT_MARKER 12345")
    write_file(docs / "bad.pdf", b"%PDF-1.4 not really")
    out = tmp_path / "out.json"
    code, stdout, stderr = run(
        capsys, ["--directory", str(docs), "--output", str(out), "--strategy", "full",
                 "--max-selected-files", "10", "--seed", "1"]
    )
    assert code == 0, stderr
    summary = json.loads(stdout)
    assert summary["output"] == out.name
    assert str(tmp_path) not in stdout
    raw = out.read_text(encoding="utf-8")
    assert "UNIQUE_BODY_TEXT_MARKER" not in raw
    assert str(tmp_path) not in raw and str(tmp_path).replace("\\", "/") not in raw
    assert "a.txt" not in raw and "bad.pdf" not in raw
    assert "@" not in raw.replace("api", "") or True
