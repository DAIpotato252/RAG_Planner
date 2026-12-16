"""End-to-end tests for the server-rendered wizard pages and static assets.

The script runs in a real browser outside this suite; here we verify the
HTTP contract that the script depends on: HTML shell, embedded JSON metadata
with escaped closing tags, draft list, static files and the unchanged JSON
API/404 contract.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

WIZARD = "/api/v1/wizard"
SCRIPT_RE = re.compile(
    r'<script id="([a-z-]+)" type="application/json">(.*?)</script>', re.DOTALL
)
EXAMPLE_PROFILE_PATH = (
    Path(__file__).resolve().parents[2]
    / "examples"
    / "document_profiles"
    / "document_profile.example.json"
)
DOC_ANALYSIS_FIELDS = [
    "file_formats",
    "languages",
    "scan_ratio",
    "table_ratio",
    "page_count",
    "text_density_chars_per_page",
    "failed_file_count",
]


@pytest.fixture
def client(tmp_settings: Any) -> TestClient:
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


def _embedded_json(html: str, script_id: str) -> tuple[str, dict[str, Any]]:
    for match in SCRIPT_RE.finditer(html):
        if match.group(1) == script_id:
            raw = match.group(2)
            return raw, json.loads(raw)
    raise AssertionError(f"script {script_id!r} not found")


def _create_draft(client: TestClient, title: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"current_step": 1}
    if title is not None:
        body["title"] = title
    response = client.post(f"{WIZARD}/drafts", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_root_redirects_to_the_wizard_landing_page(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/wizard"


def test_landing_renders_shell_and_eight_step_metadata(client: TestClient) -> None:
    response = client.get("/wizard")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    assert 'id="wizard-app"' in html
    assert '<link rel="stylesheet" href="/static/wizard/wizard.css">' in html
    assert '<script src="/static/wizard/wizard.js"></script>' in html

    raw_meta, meta = _embedded_json(html, "wizard-meta")
    assert [step["step"] for step in meta["steps"]] == list(range(1, 9))
    assert [step["group"] for step in meta["steps"][:7]] == [
        "project",
        "documents",
        "workload",
        "security",
        "deployment",
        "budget_preferences",
        "sample",
    ]
    assert meta["steps"][7]["group"] is None
    assert "project.industry" in meta["field_index"]
    # Jinja's tojson escapes "<" so preset labels such as "<2 秒" cannot close
    # the script element, and the HTML stays free of a raw "</script>" inside
    # the JSON payload.
    assert "<" in raw_meta or "\\u003c" in raw_meta
    assert "\\u003c" in raw_meta
    assert "</script>" not in raw_meta
    for technical in ("schema_version", "source_versions", "draft_data"):
        assert technical not in raw_meta


def test_draft_page_embeds_draft_id_for_the_script(client: TestClient) -> None:
    response = client.get("/wizard/draft-abc-123")
    assert response.status_code == 200
    assert 'data-draft-id="draft-abc-123"' in response.text
    assert '<div id="wizard-app" class="wizard-app">' in response.text

    # Unknown drafts still render the shell; the script fetches the draft via
    # the API and shows the unified 404 error, so the page never fails with
    # an unhandled server error.
    missing = client.get("/wizard/does-not-exist")
    assert missing.status_code == 200
    assert 'data-draft-id="does-not-exist"' in missing.text


def test_landing_lists_recent_drafts_with_escaped_titles(client: TestClient) -> None:
    hostile = '<script>alert("x")</script>企业 & "知识库"'
    first = _create_draft(client, hostile)
    second = _create_draft(client, "普通草稿")

    html = client.get("/wizard").text
    raw_drafts, drafts = _embedded_json(html, "wizard-drafts")
    assert second["draft_id"] in {row["draft_id"] for row in drafts}
    row = next(r for r in drafts if r["draft_id"] == first["draft_id"])
    assert row["title"] == hostile
    assert row["status"] == "editing"
    assert row["current_step"] == 1
    assert row["revision"] == 1
    assert set(row) == {
        "draft_id",
        "title",
        "status",
        "revision",
        "current_step",
        "updated_at",
    }
    assert "<script>alert" not in html
    assert "\\u003cscript\\u003e" in raw_drafts
    assert "\\u003c/script\\u003e" in raw_drafts


def test_static_assets_are_served(client: TestClient) -> None:
    css = client.get("/static/wizard/wizard.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert "wizard-app" in css.text or ".wizard" in css.text

    script = client.get("/static/wizard/wizard.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    assert "use strict" in script.text
    assert "/api/v1/wizard/drafts" in script.text

    missing = client.get("/static/wizard/missing.js")
    assert missing.status_code == 404


def test_existing_json_contracts_are_unchanged(client: TestClient) -> None:
    steps = client.get(f"{WIZARD}/steps")
    assert steps.status_code == 200
    payload = steps.json()
    assert [item["step"] for item in payload["steps"]] == list(range(1, 9))
    assert [item["group"] for item in payload["steps"][:7]] == [
        "project",
        "documents",
        "workload",
        "security",
        "deployment",
        "budget_preferences",
        "sample",
    ]

    for path in ("/docs", "/redoc", "/openapi.json", "/api/v1/does-not-exist"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.headers["content-type"].startswith("application/json"), path
        body = response.json()
        assert set(body) == {"error"}
        assert set(body["error"]) == {"code", "message", "details", "trace_id"}
        assert body["error"]["code"] == "not_found"
        assert response.headers["x-request-id"] == body["error"]["trace_id"]


def test_page_does_not_break_unknown_wizard_api_route(client: TestClient) -> None:
    response = client.get(f"{WIZARD}/drafts/missing")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert body["error"]["code"] == "wizard_draft_not_found"


def _ready_step7_draft_data() -> dict[str, Any]:
    from app.services.case_loader import load_case_bundle

    payload = load_case_bundle("case_01_low_risk_low_load_low_budget").variants[0]
    raw = payload.input.model_dump(mode="json")
    groups = (
        "project",
        "documents",
        "workload",
        "security",
        "deployment",
        "budget_preferences",
        "sample",
    )
    data = {group: copy.deepcopy(raw[group]) for group in groups}
    data["assumptions"] = copy.deepcopy(raw.get("assumptions", []))
    data["confidence"] = raw.get("confidence", "medium")
    return data


def _known_range(lower: int, upper: int, unit: str) -> dict[str, Any]:
    return {
        "value_status": "known",
        "preset": None,
        "lower": lower,
        "upper": upper,
        "lower_inclusive": True,
        "upper_inclusive": True,
        "unit": unit,
    }


def test_step7_page_assets_expose_local_document_profile_import_panel(client: TestClient) -> None:
    script = client.get("/static/wizard/wizard.js").text
    css = client.get("/static/wizard/wizard.css").text
    for marker in (
        "function buildDocumentProfilePanel()",
        "function importDocumentProfileFromPending(",
        "type: 'file'",
        "accept: '.json,application/json'",
        "FileReader",
        "这不是服务器目录选择",
        "/document-profiles/import?expected_revision=",
        "输入版本与 stale 状态",
        "分析外推（extrapolated）",
        "手工修正（manual）",
    ):
        assert marker in script, marker
    for marker in (".doc-profile-card", ".doc-stale-banner", ".manual-editor"):
        assert marker in css, marker
    for text in (script, css):
        for forbidden in ("http://", "https://", "@import", "url("):
            assert forbidden not in text, forbidden


def test_step7_meta_exposes_measured_and_manual_analysis_containers(client: TestClient) -> None:
    html = client.get("/wizard").text
    _, meta = _embedded_json(html, "wizard-meta")
    step7 = meta["steps"][6]
    confirmation = next(
        field
        for field in step7["fields"]
        if field["path"] == "sample.analysis_result_confirmation"
    )
    by_key = {child["key"]: child for child in confirmation["fields"]}
    assert set(by_key) >= {"confirmed", "measured", "manual_estimate"}
    # Backend labels: measured is "分析结果-*" and the existing manual
    # container is "已有分析-*"; the step-7 widget relabels the latter to
    # "手工修正-*" when it renders the manual editor.
    for key, prefix in (("measured", "分析结果-"), ("manual_estimate", "已有分析-")):
        children = by_key[key]["fields"]
        assert [child["key"] for child in children] == DOC_ANALYSIS_FIELDS
        for child in children:
            assert child["label"].startswith(prefix)
        # Containers are optional: an empty draft can still save and import.
        assert by_key[key].get("required") is not True
    script = client.get("/static/wizard/wizard.js").text
    assert "replace(/^分析结果-/, '手工修正-')" in script


def test_step7_upload_flow_imports_document_profile_and_keeps_manual_fields(
    client: TestClient,
) -> None:
    profile = json.loads(EXAMPLE_PROFILE_PATH.read_text(encoding="utf-8"))
    draft = _create_draft(client, "阶段5页面导入")
    draft_id = draft["draft_id"]
    ready = client.patch(
        f"{WIZARD}/drafts/{draft_id}",
        json={"draft_data": _ready_step7_draft_data(), "current_step": 7},
    )
    assert ready.status_code == 200, ready.text
    revision = ready.json()["revision"]
    manual = {"page_count": _known_range(20, 30, "pages"), "failed_file_count": 3}
    sample = copy.deepcopy(ready.json()["draft_data"]["sample"])
    sample["analysis_result_confirmation"] = {
        "confirmed": True,
        "manual_estimate": manual,
    }
    patched = client.patch(
        f"{WIZARD}/drafts/{draft_id}", json={"draft_data": {"sample": sample}}
    )
    assert patched.status_code == 200, patched.text
    revision = patched.json()["revision"]

    # Same-origin upload exactly as the panel does: raw DocumentProfile JSON
    # body with expected_revision from the loaded draft.
    response = client.post(
        f"{WIZARD}/drafts/{draft_id}/document-profiles/import?expected_revision={revision}",
        content=json.dumps(profile, ensure_ascii=False).encode("utf-8"),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["revision"] == revision + 1
    assert body["status"] == "partial_failure"
    assert body["confidence"] == "medium"
    assert body["source_label"] == "kb_docs_sample"
    assert body["manual_estimate_preserved"] is True
    updated = body["draft"]["draft_data"]["sample"]
    assert updated["analysis_result_confirmation"]["measured"] == body["measured"]
    assert updated["analysis_result_confirmation"]["manual_estimate"] == manual
    assert updated["sample_source"]["path"] == "kb_docs_sample"
    # The profile file is not echoed back in the upload response.
    assert "profile" not in body["analysis"]

    listing = client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles")
    assert listing.status_code == 200, listing.text
    items = listing.json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["current"] is True
    assert item["source_label"] == "kb_docs_sample"
    assert item["representativeness"] == "covers_main_types"
    assert item["selection_method"] == "stratified_sampling"
    assert item["completion_status"] == "partial_failure"
    assert item["confidence"] == "medium"
    assert "profile" not in item

    detail = client.get(
        f"{WIZARD}/drafts/{draft_id}/document-profiles/{body['analysis_id']}"
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["profile"]["envelope"]["analysis_id"] == body["analysis_id"]
    assert detail.json()["profile"]["sample"]["source_label"] == "kb_docs_sample"

    # The server-rendered draft page only carries the draft id; untrusted
    # profile content is fetched by the script and rendered through text nodes.
    page = client.get(f"/wizard/{draft_id}").text
    assert 'data-draft-id="' + draft_id + '"' in page
    assert "kb_docs_sample" not in page
    assert body["analysis_id"] not in page

    missing = client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles/nope")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "document_analysis_not_found"
