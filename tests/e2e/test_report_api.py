"""End-to-end API tests for report generation, export download and staleness."""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db.init_db import init_db
from app.main import create_app
from app.schemas.report import Report
from app.services.case_loader import load_case_bundle
from app.services.workload_profiling import profile_company_profile
from app.services.report_export import report_digest

ROOT = Path(__file__).resolve().parents[2]
PROFILES_PATH = "/api/v1/company-profiles"
REPORTS_PATH = "/api/v1/reports"
MINIMAL_PATH = ROOT / "tests" / "fixtures" / "profiles" / "minimal.json"


def _case_payload(case_id: str = "case_01_low_risk_low_load_low_budget") -> dict[str, Any]:
    profile = load_case_bundle(case_id).variants[0].input
    return profile.model_dump(mode="json")


def _assert_unified_error(response, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    payload = response.json()
    assert set(payload) == {"error"}
    error = payload["error"]
    assert set(error) == {"code", "message", "details", "trace_id"}
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    return error


def _register_draft_snapshot(
    db_path: Path,
    profile_payload: dict[str, Any],
    *,
    draft_id: str = "draft_t5_api",
    revision: int = 1,
    latest_trace_id: str | None = None,
) -> None:
    from app.schemas.company_profile import CompanyProfile

    profile = CompanyProfile.model_validate(profile_payload)
    connection = sqlite3.connect(db_path)
    try:
        now = "2026-12-16T00:00:00Z"
        connection.execute(
            "INSERT OR IGNORE INTO wizard_drafts (draft_id, title, status, revision, "
            "current_step, draft_data_json, latest_snapshot_trace_id, "
            "latest_recommendation_id, submitted_revision, created_at, updated_at) "
            "VALUES (?, 'report-api-test', 'submitted', ?, 8, '{}', ?, NULL, ?, ?, ?)",
            (draft_id, revision, latest_trace_id, revision, now, now),
        )
        connection.execute(
            "UPDATE wizard_drafts SET revision = ?, latest_snapshot_trace_id = ? "
            "WHERE draft_id = ?",
            (revision, latest_trace_id, draft_id),
        )
        connection.execute(
            "INSERT INTO wizard_snapshots (trace_id, draft_id, draft_revision, "
            "draft_content_digest, input_snapshot_id, workload_profile_json, "
            "formula_registry_version, recommendation_id, stale, stale_reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 0, NULL, ?)",
            (
                profile.trace_id,
                draft_id,
                revision,
                "sha256:" + "1" * 64,
                "profile_" + "b" * 32,
                profile_company_profile(profile).model_dump_json(),
                "stage6_formulas@1.0.0",
                now,
            ),
        )
        connection.commit()
    finally:
        connection.close()


def _row_counts(db_path: Path) -> dict[str, int]:
    connection = sqlite3.connect(db_path)
    try:
        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("reports", "report_snapshots")
        }
    finally:
        connection.close()


@pytest.fixture
def client(tmp_settings):
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


def _save_profile(client: TestClient, payload: dict[str, Any]) -> None:
    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 201, response.text
    assert response.json()["assessment"]["status"] == "ready"


def test_generate_read_download_json_html_and_manifest(client, tmp_settings) -> None:
    payload = _case_payload()
    _save_profile(client, payload)

    response = client.post(REPORTS_PATH, json={"trace_id": payload["trace_id"]})
    assert response.status_code == 201, response.text
    assert response.headers["content-type"].startswith("application/json")
    view = response.json()
    report = Report.model_validate(view["report"])
    assert report.trace_id == payload["trace_id"]
    assert view["trace_id"] == payload["trace_id"]
    assert view["freshness"]["stale"] is False
    assert view["freshness"]["is_latest_for_input"] is True
    assert view["report_digest"] == report_digest(report)
    assert view["status"] == report.status.value
    assert view["downloads"]["json"].endswith("/download?format=json")
    assert view["downloads"]["html"].endswith("/download?format=html")
    assert len(report.sections) == 13
    report_id = view["report_id"]

    # Repeated POST is idempotent and preserves the stored timestamp.
    again = client.post(REPORTS_PATH, json={"trace_id": payload["trace_id"]})
    assert again.status_code == 201
    assert again.json()["report_id"] == report_id
    assert again.json()["created_at"] == view["created_at"]
    assert again.json()["saved_at"] == view["saved_at"]
    assert _row_counts(tmp_settings.db_path) == {"reports": 1, "report_snapshots": 6}

    read = client.get(f"{REPORTS_PATH}/{report_id}")
    assert read.status_code == 200
    read_view = read.json()
    assert read_view["report"] == view["report"]
    assert read_view["freshness"]["stale"] is False

    # JSON export: plain Report document that validates against the schema.
    json_download = client.get(f"{REPORTS_PATH}/{report_id}/download?format=json")
    assert json_download.status_code == 200
    assert json_download.headers["content-type"].startswith("application/json")
    assert json_download.headers["x-report-stale"] == "false"
    assert json_download.headers["x-report-freshness"] == "fresh"
    assert json_download.headers["cache-control"] == "no-store"
    assert "attachment" in json_download.headers["content-disposition"]
    assert f'filename="{report_id}.json"' in json_download.headers["content-disposition"]
    assert json.loads(json_download.content) == view["report"]
    assert Report.model_validate_json(json_download.content).id == report_id
    assert "manifest" not in json.loads(json_download.content)

    # HTML export: standalone, escaped, estimate/PoC status explicit.
    html_download = client.get(f"{REPORTS_PATH}/{report_id}/download?format=html")
    assert html_download.status_code == 200
    assert html_download.headers["content-type"].startswith("text/html")
    assert html_download.headers["x-report-stale"] == "false"
    assert f'filename="{report_id}.html"' in html_download.headers["content-disposition"]
    html_text = html_download.content.decode("utf-8")
    assert html_text.startswith("<!DOCTYPE html>")
    assert "&lt;" in html_text or "企业" in html_text
    assert "本阶段未执行 PoC 实测" in html_text
    assert "不构成合规认证" in html_text
    assert "PoC 实测（PoC measured）" in html_text
    assert "<script" not in html_text.lower()
    assert report_id in html_text

    # Sidecar manifest matches the exact downloaded bytes and digests.
    manifest_response = client.get(
        f"{REPORTS_PATH}/{report_id}/manifest?format=json"
    )
    assert manifest_response.status_code == 200
    manifest = manifest_response.json()
    assert manifest["report_id"] == report_id
    assert manifest["trace_id"] == payload["trace_id"]
    assert manifest["format"] == "json"
    assert manifest["filename"] == f"{report_id}.json"
    assert manifest["report_digest"] == view["report_digest"]
    assert manifest["artifact_digest"] == "sha256:" + hashlib.sha256(
        json_download.content
    ).hexdigest()
    assert manifest["byte_size"] == len(json_download.content)
    assert manifest["encoding"] == "utf-8"
    assert "content" not in manifest and "report" not in manifest
    assert manifest_response.headers["x-report-stale"] == "false"

    html_manifest = client.get(
        f"{REPORTS_PATH}/{report_id}/manifest?format=html"
    ).json()
    assert html_manifest["report_digest"] == view["report_digest"]
    assert html_manifest["artifact_digest"] == "sha256:" + hashlib.sha256(
        html_download.content
    ).hexdigest()
    assert html_manifest["filename"] == f"{report_id}.html"

    listing = client.get(REPORTS_PATH)
    assert listing.status_code == 200
    items = listing.json()["reports"]
    assert [item["report_id"] for item in items] == [report_id]
    assert items[0]["freshness"]["stale"] is False
    filtered = client.get(REPORTS_PATH, params={"trace_id": payload["trace_id"]})
    assert len(filtered.json()["reports"]) == 1
    assert client.get(
        REPORTS_PATH, params={"trace_id": "no-such-trace"}
    ).json()["reports"] == []


def test_stale_report_is_marked_and_download_requires_explicit_opt_in(
    client, tmp_settings
) -> None:
    old_payload = _case_payload()
    _save_profile(client, old_payload)
    _register_draft_snapshot(
        tmp_settings.db_path, old_payload, revision=1, latest_trace_id=old_payload["trace_id"]
    )
    old = client.post(REPORTS_PATH, json={"trace_id": old_payload["trace_id"]})
    assert old.status_code == 201
    old_view = old.json()
    old_id = old_view["report_id"]
    assert old_view["freshness"]["stale"] is False

    # A newer input snapshot arrives for the same draft, before any new report.
    new_payload = copy.deepcopy(old_payload)
    new_payload["trace_id"] = "t5-api-newer-input-001"
    new_payload["project"]["project_name"] = "更新后的项目"
    _save_profile(client, new_payload)
    _register_draft_snapshot(
        tmp_settings.db_path,
        new_payload,
        revision=2,
        latest_trace_id=new_payload["trace_id"],
    )

    stale_read = client.get(f"{REPORTS_PATH}/{old_id}")
    assert stale_read.status_code == 200
    stale_view = stale_read.json()
    assert stale_view["freshness"]["stale"] is True
    assert stale_view["freshness"]["is_latest_for_input"] is False
    assert stale_view["freshness"]["stale_reason"] == "newer_input_snapshot_available"
    assert stale_view["freshness"]["current_input_trace_id"] == new_payload["trace_id"]
    # Old content is kept verbatim for traceability.
    assert stale_view["report"] == old_view["report"]

    refused = client.get(f"{REPORTS_PATH}/{old_id}/download?format=json")
    assert refused.status_code == 409
    error = _assert_unified_error(refused, 409, "report_stale")
    assert error["details"]["report_id"] == old_id
    assert error["details"]["allow_stale"] is True
    assert "report_json" not in refused.text

    allowed = client.get(
        f"{REPORTS_PATH}/{old_id}/download?format=json&allow_stale=true"
    )
    assert allowed.status_code == 200
    assert allowed.headers["x-report-stale"] == "true"
    assert allowed.headers["x-report-freshness"] == "stale"
    assert allowed.headers["x-report-stale-reason"] == "newer_input_snapshot_available"
    assert json.loads(allowed.content) == old_view["report"]
    allowed_html = client.get(
        f"{REPORTS_PATH}/{old_id}/download?format=html&allow_stale=true"
    )
    assert allowed_html.status_code == 200
    assert allowed_html.headers["x-report-stale"] == "true"

    # Manifest follows the same stale semantics as download: 409 by default,
    # explicit allow_stale returns 200 with stale headers.
    manifest_refused = client.get(
        f"{REPORTS_PATH}/{old_id}/manifest?format=json"
    )
    error = _assert_unified_error(manifest_refused, 409, "report_stale")
    assert error["details"] == {
        "report_id": old_id,
        "stale_reason": "newer_input_snapshot_available",
        "current_input_trace_id": new_payload["trace_id"],
        "allow_stale": True,
    }
    assert "report_digest" not in manifest_refused.text
    refused_html_manifest = client.get(
        f"{REPORTS_PATH}/{old_id}/manifest?format=html"
    )
    error = _assert_unified_error(refused_html_manifest, 409, "report_stale")
    assert error["details"]["allow_stale"] is True
    manifest = client.get(
        f"{REPORTS_PATH}/{old_id}/manifest?format=json&allow_stale=true"
    )
    assert manifest.status_code == 200
    assert manifest.headers["x-report-stale"] == "true"
    assert manifest.headers["x-report-freshness"] == "stale"
    assert manifest.headers["x-report-stale-reason"] == "newer_input_snapshot_available"
    assert manifest.headers["cache-control"] == "no-store"
    assert manifest.json()["report_id"] == old_id
    assert manifest.json()["report_digest"] == old_view["report_digest"]
    allowed_html_manifest = client.get(
        f"{REPORTS_PATH}/{old_id}/manifest?format=html&allow_stale=true"
    )
    assert allowed_html_manifest.status_code == 200
    assert allowed_html_manifest.headers["x-report-stale"] == "true"
    assert allowed_html_manifest.json()["filename"] == f"{old_id}.html"

    # Generate the report for the new input: old stays stale, new is fresh.
    new = client.post(REPORTS_PATH, json={"trace_id": new_payload["trace_id"]})
    assert new.status_code == 201
    new_view = new.json()
    assert new_view["report_id"] != old_id
    assert new_view["freshness"]["stale"] is False
    assert new_view["trace_id"] == new_payload["trace_id"]
    old_after = client.get(f"{REPORTS_PATH}/{old_id}").json()
    assert old_after["freshness"]["stale"] is True
    assert old_after["report"] == old_view["report"]
    # Old download is now refused as stale (superseded).
    assert client.get(f"{REPORTS_PATH}/{old_id}/download?format=html").status_code == 409
    assert (
        client.get(f"{REPORTS_PATH}/{old_id}/manifest?format=json").status_code
        == 409
    )
    allowed_after = client.get(
        f"{REPORTS_PATH}/{old_id}/manifest?format=json&allow_stale=true"
    )
    assert allowed_after.status_code == 200
    assert allowed_after.headers["x-report-stale"] == "true"

    fresh_list = client.get(REPORTS_PATH, params={"include_stale": "false"})
    assert [item["report_id"] for item in fresh_list.json()["reports"]] == [
        new_view["report_id"]
    ]
    # Default listing hides stale reports; include_stale=true includes them.
    default_list = client.get(REPORTS_PATH)
    assert [item["report_id"] for item in default_list.json()["reports"]] == [
        new_view["report_id"]
    ]
    all_list = client.get(REPORTS_PATH, params={"include_stale": "true"})
    assert {item["report_id"] for item in all_list.json()["reports"]} == {
        old_id,
        new_view["report_id"],
    }
    all_items = {item["report_id"]: item for item in all_list.json()["reports"]}
    assert all_items[old_id]["freshness"]["stale"] is True
    assert all_items[new_view["report_id"]]["freshness"]["stale"] is False
    # Per-trace default listing also hides the stale report of that trace.
    assert client.get(
        REPORTS_PATH, params={"trace_id": old_payload["trace_id"]}
    ).json()["reports"] == []
    old_trace_all = client.get(
        REPORTS_PATH,
        params={"trace_id": old_payload["trace_id"], "include_stale": "true"},
    ).json()["reports"]
    assert [item["report_id"] for item in old_trace_all] == [old_id]
    assert _row_counts(tmp_settings.db_path)["reports"] == 2


def test_missing_blocked_and_validation_errors(client, tmp_settings) -> None:
    missing = client.post(REPORTS_PATH, json={"trace_id": "t5-api-no-such-profile"})
    error = _assert_unified_error(missing, 404, "company_profile_not_found")
    assert error["details"] == {"profile_trace_id": "t5-api-no-such-profile"}
    assert _row_counts(tmp_settings.db_path)["reports"] == 0

    payload = copy.deepcopy(json.loads(MINIMAL_PATH.read_text(encoding="utf-8")))
    payload["trace_id"] = "t5-api-blocked-001"
    sensitive = "SENSITIVE-REPORT-BLOCKED-PROJECT"
    payload["project"]["project_name"] = sensitive
    payload["deployment"]["deployment_mode"] = "public_model_api"
    for field in (
        "raw_documents_egress_allowed",
        "retrieval_chunks_egress_allowed",
        "user_query_egress_allowed",
        "model_output_egress_allowed",
    ):
        payload["security"][field] = True
    payload["security"]["external_service_permission"] = "not_allowed"
    saved = client.post(PROFILES_PATH, json=payload)
    assert saved.status_code == 201
    assert saved.json()["assessment"]["status"] == "blocked"
    conflict_codes = {
        issue["code"] for issue in saved.json()["assessment"]["hard_conflicts"]
    }
    blocked = client.post(REPORTS_PATH, json={"trace_id": payload["trace_id"]})
    error = _assert_unified_error(blocked, 409, "company_profile_blocked")
    assert set(error["details"]) == {"profile_trace_id", "hard_conflict_codes"}
    assert error["details"]["profile_trace_id"] == payload["trace_id"]
    assert set(error["details"]["hard_conflict_codes"]) == conflict_codes
    assert sensitive not in blocked.text
    assert _row_counts(tmp_settings.db_path)["reports"] == 0

    for path in (
        f"{REPORTS_PATH}/report_missing",
        f"{REPORTS_PATH}/report_missing/download?format=json",
        f"{REPORTS_PATH}/report_missing/manifest?format=json",
    ):
        response = client.get(path)
        error = _assert_unified_error(response, 404, "report_not_found")
        assert error["details"] == {"report_id": "report_missing"}

    for body in (
        {},
        {"trace_id": "BAD ID!"},
        {"trace_id": 123},
        {"trace_id": "valid-trace-id", "unknown_field": "SENSITIVE-EXTRA-VALUE"},
    ):
        response = client.post(REPORTS_PATH, json=body)
        error = _assert_unified_error(response, 422, "validation_error")
        assert isinstance(error["details"], list) and error["details"]
        for item in error["details"]:
            assert set(item) == {"field", "message", "type"}
        assert "SENSITIVE-EXTRA-VALUE" not in response.text
        assert "BAD ID!" not in response.text
    assert _row_counts(tmp_settings.db_path)["reports"] == 0

    # Unsupported export format is a unified validation error.
    payload_ok = _case_payload()
    _save_profile(client, payload_ok)
    created = client.post(REPORTS_PATH, json={"trace_id": payload_ok["trace_id"]})
    assert created.status_code == 201
    report_id = created.json()["report_id"]
    bad_format = client.get(f"{REPORTS_PATH}/{report_id}/download?format=pdf")
    _assert_unified_error(bad_format, 422, "validation_error")


def test_html_export_escapes_user_and_catalog_text(client, tmp_settings) -> None:
    attack = "<script>alert('report-xss')</script>"
    payload = _case_payload()
    payload["trace_id"] = "t5-api-xss-001"
    payload["project"]["project_name"] = attack + " 项目"
    _save_profile(client, payload)
    created = client.post(REPORTS_PATH, json={"trace_id": payload["trace_id"]})
    assert created.status_code == 201
    report_id = created.json()["report_id"]
    downloaded = client.get(f"{REPORTS_PATH}/{report_id}/download?format=html")
    assert downloaded.status_code == 200
    html_text = downloaded.content.decode("utf-8")
    assert attack not in html_text
    assert "&lt;script&gt;alert(&#x27;report-xss&#x27;)&lt;/script&gt;" in html_text
    assert html_text.count("<script") == 0

    # The plain JSON export keeps the original user text (JSON, not HTML).
    json_download = client.get(f"{REPORTS_PATH}/{report_id}/download?format=json")
    parsed = json.loads(json_download.content)
    assert attack in parsed["title"]
    assert Report.model_validate(parsed).title == parsed["title"]
