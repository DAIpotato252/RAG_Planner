"""End-to-end tests for multipart document upload -> offline analysis -> import."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.request_limits import UPLOAD_MAX_REQUEST_BYTES
from app.main import create_app
from app.services import document_upload

WIZARD = "/api/v1/wizard"


@pytest.fixture
def client(tmp_settings: Settings) -> TestClient:
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


def _create_draft(client: TestClient) -> dict[str, Any]:
    response = client.post(
        f"{WIZARD}/drafts",
        json={"title": "上传分析草稿", "draft_data": {}, "current_step": 7},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _upload(
    client: TestClient,
    draft_id: str,
    files: list[tuple[str, tuple[str, bytes, str]]],
    *,
    data: dict[str, str] | None = None,
    expected_revision: int | None = None,
):
    query = f"?expected_revision={expected_revision}" if expected_revision is not None else ""
    return client.post(
        f"{WIZARD}/drafts/{draft_id}/document-profiles/analyze{query}",
        files=files,
        data=data or {},
    )


def test_multipart_upload_analyzes_formats_imports_and_cleans_temp(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    upload_root = tmp_path / "upload-root"
    upload_root.mkdir()
    monkeypatch.setattr(document_upload, "UPLOAD_TEMP_PARENT", upload_root)

    draft = _create_draft(client)
    files = [
        ("files", ("中文制度.txt", "企业知识库中文文档内容。".encode("utf-8"), "text/plain")),
        ("files", ("guide.md", b"# Guide\n\nEnglish markdown sample content.", "text/markdown")),
        (
            "files",
            (
                "slides.pptx",
                b"not-a-real-pptx",
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ),
        ),
    ]
    response = _upload(
        client,
        draft["draft_id"],
        files,
        data={"source_label": "kb_upload_sample", "representativeness": "partial_types"},
        expected_revision=draft["revision"],
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["revision"] == draft["revision"] + 1
    assert body["analysis"]["draft_revision"] == body["revision"]
    assert body["analysis"]["source_label"] == "kb_upload_sample"
    assert body["analysis"]["representativeness"] == "partial_types"
    assert body["upload"]["file_count"] == 3
    assert body["upload"]["originals_discarded"] is True
    assert list(upload_root.iterdir()) == []
    # Original filenames and document text are not returned by the API.
    text = response.text
    assert "中文制度" not in text
    assert "guide.md" not in text
    assert "企业知识库中文文档内容" not in text
    assert "English markdown sample content" not in text

    # Re-load the record through the existing read API and list endpoint.
    detail = client.get(
        f"{WIZARD}/drafts/{draft['draft_id']}/document-profiles/{body['analysis_id']}"
    )
    assert detail.status_code == 200
    listed = client.get(f"{WIZARD}/drafts/{draft['draft_id']}/document-profiles")
    assert listed.status_code == 200
    assert listed.json()["latest_analysis_id"] == body["analysis_id"]


def test_multipart_upload_reports_failed_files_without_zero_fill(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    upload_root = tmp_path / "upload-root"
    upload_root.mkdir()
    monkeypatch.setattr(document_upload, "UPLOAD_TEMP_PARENT", upload_root)
    draft = _create_draft(client)
    files = [
        ("files", ("empty.txt", b"", "text/plain")),
        ("files", ("broken.pdf", b"%PDF-1.4 garbage", "application/pdf")),
        ("files", ("legacy.doc", b"not an ole document", "application/msword")),
    ]
    response = _upload(client, draft["draft_id"], files)
    assert response.status_code == 201, response.text
    body = response.json()
    completion = body["completion"]
    assert completion["failed_files"] >= 1
    assert body["status"] in {"complete", "partial_failure", "failed"}
    assert list(upload_root.iterdir()) == []


def test_multipart_upload_rejects_missing_files(client: TestClient) -> None:
    draft = _create_draft(client)
    boundary = "----rag-planner-missing-files"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="source_label"\r\n\r\n'
        "x\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")
    response = client.post(
        f"{WIZARD}/drafts/{draft['draft_id']}/document-profiles/analyze",
        content=body,
        headers={"content-type": f"multipart/form-data; boundary={boundary}"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "document_upload_invalid"


def test_multipart_upload_rejects_unsupported_extension(client: TestClient) -> None:
    draft = _create_draft(client)
    response = _upload(
        client, draft["draft_id"], [("files", ("malware.exe", b"MZ", "application/octet-stream"))]
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "document_upload_invalid"
    # Extension rejection happens before any draft change.
    assert client.get(f"{WIZARD}/drafts/{draft['draft_id']}").json()["revision"] == draft["revision"]


def test_multipart_upload_enforces_file_count_and_size(
    client: TestClient, monkeypatch
) -> None:
    draft = _create_draft(client)
    files = [(f"{i}.txt", b"x", "text/plain") for i in range(31)]
    response = client.post(
        f"{WIZARD}/drafts/{draft['draft_id']}/document-profiles/analyze",
        files=[("files", item) for item in files],
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"

    monkeypatch.setattr(document_upload, "DOCUMENT_UPLOAD_MAX_FILE_BYTES", 4)
    response = _upload(
        client, draft["draft_id"], [("files", ("a.txt", b"12345", "text/plain"))]
    )
    assert response.status_code == 413


def test_multipart_upload_stale_revision_conflicts(client: TestClient) -> None:
    draft = _create_draft(client)
    first = _upload(
        client, draft["draft_id"], [("files", ("a.txt", b"hello", "text/plain"))]
    )
    assert first.status_code == 201
    second = _upload(
        client,
        draft["draft_id"],
        [("files", ("b.txt", b"world", "text/plain"))],
        expected_revision=draft["revision"],
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "wizard_revision_conflict"


def test_upload_requires_multipart(client: TestClient) -> None:
    draft = _create_draft(client)
    response = client.post(
        f"{WIZARD}/drafts/{draft['draft_id']}/document-profiles/analyze",
        json={"files": []},
    )
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "document_upload_invalid"


def test_upload_route_is_exempt_from_json_limit_but_has_own_request_cap(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    # The normal wizard JSON limit (1 MB) does not reject a >1 MB upload body.
    draft = _create_draft(client)
    upload_root = tmp_path / "upload-root"
    upload_root.mkdir()
    monkeypatch.setattr(document_upload, "UPLOAD_TEMP_PARENT", upload_root)
    payload = b"a" * 1_200_000
    response = _upload(client, draft["draft_id"], [("files", ("big.txt", payload, "text/plain"))])
    assert response.status_code == 201, response.text

    # A declared body larger than the upload request cap is rejected with 413.
    headers = {
        "content-type": "multipart/form-data; boundary=x",
        "content-length": str(UPLOAD_MAX_REQUEST_BYTES + 1),
    }
    response = client.post(
        f"{WIZARD}/drafts/{draft['draft_id']}/document-profiles/analyze",
        content=b"",
        headers=headers,
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
