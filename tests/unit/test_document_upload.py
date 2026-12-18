"""Unit tests for local one-shot document upload analysis."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from app.db.init_db import init_db
from app.services import document_analysis, document_upload, wizard_store
from app.services.document_upload import (
    DocumentUploadError,
    UploadedDocument,
    UploadOptions,
    parse_upload_options,
)


def _doc(filename: str, content: bytes) -> UploadedDocument:
    return UploadedDocument(filename=filename, stream=io.BytesIO(content), size=len(content))


def _draft(db_path: Path):
    init_db(db_path)
    return wizard_store.create_draft(db_path, draft_data={})


def test_upload_analyzes_multiple_formats_and_discards_originals(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "db.sqlite3"
    draft = _draft(db_path)
    upload_root = tmp_path / "upload-root"
    upload_root.mkdir()
    monkeypatch.setattr(document_upload, "UPLOAD_TEMP_PARENT", upload_root)

    docs = [
        _doc("公司制度.txt", "中文文档内容。企业知识库样例。".encode("utf-8")),
        _doc("guide.md", b"# Guide\n\nEnglish markdown content for analysis."),
        _doc("page.html", b"<html><body><p>HTML content</p><script>alert(1)</script></body></html>"),
    ]
    result = document_upload.analyze_uploaded_documents(
        db_path,
        draft["draft_id"],
        docs,
        expected_revision=draft["revision"],
        options=UploadOptions(source_label="upload-test", representativeness="partial_types"),
    )

    assert result["revision"] == draft["revision"] + 1
    assert result["upload"]["file_count"] == 3
    assert result["upload"]["originals_discarded"] is True
    assert list(upload_root.iterdir()) == []
    assert result["analysis"]["source_label"] == "upload-test"

    listed = document_analysis.list_analyses(db_path, draft["draft_id"])
    assert len(listed["items"]) == 1
    detail = document_analysis.get_analysis(
        db_path, draft["draft_id"], result["analysis_id"]
    )
    profile = detail["profile"]
    assert profile["counts"]["discovered"] == 3
    assert profile["counts"]["succeeded"] >= 1
    # No original filename or document text is part of the persisted profile.
    serialized = str(profile)
    assert "公司制度" not in serialized
    assert "select * from" not in serialized.lower()


def test_upload_rejects_unsupported_extension_before_analysis(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "db.sqlite3"
    draft = _draft(db_path)
    upload_root = tmp_path / "upload-root"
    upload_root.mkdir()
    monkeypatch.setattr(document_upload, "UPLOAD_TEMP_PARENT", upload_root)

    with pytest.raises(DocumentUploadError) as excinfo:
        document_upload.analyze_uploaded_documents(
            db_path, draft["draft_id"], [_doc("malware.exe", b"MZ")]
        )
    assert excinfo.value.status_code == 422
    assert excinfo.value.code == "document_upload_invalid"
    assert list(upload_root.iterdir()) == []


def test_upload_rejects_too_many_files(tmp_path: Path) -> None:
    db_path = tmp_path / "db.sqlite3"
    draft = _draft(db_path)
    docs = [_doc(f"{i}.txt", b"x") for i in range(document_upload.DOCUMENT_UPLOAD_MAX_FILES + 1)]
    with pytest.raises(DocumentUploadError) as excinfo:
        document_upload.analyze_uploaded_documents(db_path, draft["draft_id"], docs)
    assert excinfo.value.status_code == 413
    assert excinfo.value.code == "payload_too_large"


def test_upload_enforces_file_and_total_byte_limits(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "db.sqlite3"
    draft = _draft(db_path)
    monkeypatch.setattr(document_upload, "DOCUMENT_UPLOAD_MAX_FILE_BYTES", 10)
    with pytest.raises(DocumentUploadError) as excinfo:
        document_upload.analyze_uploaded_documents(
            db_path, draft["draft_id"], [_doc("a.txt", b"01234567890")]
        )
    assert excinfo.value.status_code == 413

    monkeypatch.setattr(document_upload, "DOCUMENT_UPLOAD_MAX_FILE_BYTES", 10)
    monkeypatch.setattr(document_upload, "DOCUMENT_UPLOAD_MAX_TOTAL_BYTES", 15)
    with pytest.raises(DocumentUploadError) as excinfo:
        document_upload.analyze_uploaded_documents(
            db_path,
            draft["draft_id"],
            [_doc("a.txt", b"0123456789"), _doc("b.txt", b"0123456789")],
        )
    assert excinfo.value.status_code == 413


def test_upload_cleans_temp_even_when_analyzer_fails(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "db.sqlite3"
    draft = _draft(db_path)
    upload_root = tmp_path / "upload-root"
    upload_root.mkdir()
    monkeypatch.setattr(document_upload, "UPLOAD_TEMP_PARENT", upload_root)
    monkeypatch.setattr(document_upload, "ANALYZER_SCRIPT", tmp_path / "missing.py")

    with pytest.raises(DocumentUploadError) as excinfo:
        document_upload.analyze_uploaded_documents(
            db_path, draft["draft_id"], [_doc("a.txt", b"hello")]
        )
    assert excinfo.value.status_code == 500
    assert list(upload_root.iterdir()) == []
    assert document_analysis.list_analyses(db_path, draft["draft_id"])["items"] == []


def test_upload_options_validation() -> None:
    defaults = parse_upload_options({})
    assert defaults.source_label == "uploaded_documents"
    assert defaults.representativeness == "temporary_sample"
    assert defaults.strategy == "full"
    options = parse_upload_options(
        {"source_label": "kb-sample_1", "representativeness": "partial_types", "seed": "42"}
    )
    assert options.seed == 42
    for bad in (
        {"source_label": "../secret"},
        {"source_label": "api_key=sk-1234567890"},
        {"representativeness": "bogus"},
        {"strategy": "bogus"},
        {"seed": "-1"},
        {"seed": "nan"},
        {"seed": "2147483648"},
        {"unknown": "x"},
    ):
        with pytest.raises(DocumentUploadError) as excinfo:
            parse_upload_options(bad)
        assert excinfo.value.status_code == 422


def test_upload_revision_conflict_does_not_analyze(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "db.sqlite3"
    draft = _draft(db_path)
    upload_root = tmp_path / "upload-root"
    upload_root.mkdir()
    monkeypatch.setattr(document_upload, "UPLOAD_TEMP_PARENT", upload_root)
    from app.services.wizard_store import WizardRevisionConflictError

    with pytest.raises(WizardRevisionConflictError):
        document_upload.analyze_uploaded_documents(
            db_path,
            draft["draft_id"],
            [_doc("a.txt", b"hello")],
            expected_revision=draft["revision"] + 99,
        )
    assert list(upload_root.iterdir()) == []
