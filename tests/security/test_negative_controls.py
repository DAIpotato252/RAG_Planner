"""Negative controls proving the security tests have discriminating power.

Every deliberate break is applied in-process through ``monkeypatch`` only and
restored before the test ends; the workspace product code is never modified.
Each control first makes the relevant test condition fail/red, then restores
the real guard and confirms the condition passes/green again.
"""

from __future__ import annotations

import html
import io
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from tests.unit.test_report_export import _make_report, _tampered

from app.schemas.report import Report
from app.services import report_export
from tools.document_analyzer import config as analyzer_config
from tools.document_analyzer import office_parser
from tools.document_analyzer.errors import FileFailure, SafetyError
from tools.document_analyzer.extract import extract_file
from tools.document_analyzer.office_parser import _Package

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _report_with_title(title: str) -> Report:
    doc = _tampered(_make_report()).model_dump(mode="json")
    doc["title"] = title
    return Report.model_validate(doc)


def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _utf16_dtd_docx() -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<!DOCTYPE foo [<!ENTITY greet "HELLO_ENTITY">]>'
        f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>&greet;</w:t></w:r></w:p>'
        "</w:body></w:document>"
    )
    return _zip(
        {
            "[Content_Types].xml": b"<Types/>",
            "word/document.xml": xml.encode("utf-16"),
        }
    )


def _extract(path: Path, cfg: analyzer_config.AnalyzerConfig):
    return extract_file(
        str(path),
        extension="docx",
        detected_format="word",
        legacy=False,
        encrypted_or_ole=False,
        size_bytes=path.stat().st_size,
        cfg=cfg,
    )


def _cfg(tmp: Path) -> analyzer_config.AnalyzerConfig:
    return analyzer_config.AnalyzerConfig(
        workdir=tmp,
        output=tmp / "out.json",
        source_mode="directory",
        directory=tmp,
    )


def test_negative_control_html_escape_break_is_detected_then_restored(monkeypatch):
    payload = "<script>alert('neg')</script>"
    report = _report_with_title(payload)

    with monkeypatch.context() as broken:
        broken.setattr(
            report_export,
            "_e",
            lambda value: "" if value is None else str(value),
        )
        unfixed = report_export.export_report_html(report).decode("utf-8")
        # Red: with escaping disabled the payload becomes raw executable markup.
        assert payload in unfixed
        assert "<script" in unfixed.lower()

    # Green: the real guard is back and the same assertion would catch the break.
    fixed = report_export.export_report_html(report).decode("utf-8")
    assert payload not in fixed
    assert "<script" not in fixed.lower()
    assert html.escape(payload, quote=True) in fixed


def test_negative_control_utf16_dtd_scan_break_is_detected_then_restored(monkeypatch, tmp_path):
    path = tmp_path / "utf16-dtd.docx"
    path.write_bytes(_utf16_dtd_docx())
    cfg = _cfg(tmp_path)

    def pre_fix_xml(self, name, guard):
        """Simulate the old check that only scanned the raw ASCII bytes."""
        guard.check()
        raw = self.read(name)
        if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
            raise FileFailure("corrupt", "ooxml_dtd_rejected")
        return ET.fromstring(raw)

    with monkeypatch.context() as broken:
        broken.setattr(_Package, "xml", pre_fix_xml)
        red = _extract(path, cfg)
        # Red: UTF-16 DTD slips through and the internal entity is expanded.
        assert red.status == "parsed"
        assert red.doc is not None
        assert "HELLO_ENTITY" in red.doc.text

    green = _extract(path, cfg)
    # Green: supplied code rejects the encoded declaration and expands nothing.
    assert green.status == "failed"
    assert green.reason == "corrupt"
    assert green.code == "ooxml_dtd_rejected"
    assert green.doc is None
    assert "HELLO_ENTITY" not in str(green)


def test_negative_control_output_containment_break_is_detected_then_restored(monkeypatch, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.txt").write_text("content", encoding="utf-8")
    output = docs / "profile.json"

    def resolve():
        return analyzer_config.resolve_config(
            {},
            workdir_raw=str(tmp_path),
            input_raws=[],
            directory_raw=str(docs),
            output_raw=str(output),
            config_raw=None,
        )

    with pytest.raises(SafetyError) as raised:
        resolve()
    assert raised.value.code == "output_inside_input_directory"

    with monkeypatch.context() as broken:
        broken.setattr(analyzer_config, "_same_or_inside", lambda child, parent: False)
        # Red: with containment disabled the unsafe output path is accepted.
        unsafe = resolve()
        assert unsafe.output == output

    # Green: the real containment guard rejects the same request again.
    with pytest.raises(SafetyError) as raised_again:
        resolve()
    assert raised_again.value.code == "output_inside_input_directory"
