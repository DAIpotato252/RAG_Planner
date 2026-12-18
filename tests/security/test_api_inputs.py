"""Offline security tests for JSON/API input validation and error handling.

Covers oversized bodies, deeply nested JSON, huge arrays/strings, strict
unknown-field rejection, invalid enums, NaN/Infinity, negative/inverted ranges,
invalid trace ids, duplicate submissions, invalid state transitions,
nonexistent/blocked/stale snapshots, SQL-injection-like query input, and the
uniform error envelope without stack traces or internal details.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.schemas.company_profile import CompanyProfile
from app.services.case_loader import load_case_bundle
from app.services.workload_profiling import profile_company_profile

ROOT = Path(__file__).resolve().parents[2]
PROFILES_PATH = "/api/v1/company-profiles"
REPORTS_PATH = "/api/v1/reports"
RECOMMENDATIONS_PATH = "/api/v1/recommendations"
WIZARD = "/api/v1/wizard"

INTERNAL_MARKERS = (
    "Traceback",
    "sqlite3",
    "File \"",
    'File "',
    ".py:",
    "SELECT ",
    "SELECT *",
    "C:\\",
    "E:\\",
)


def _case_payload() -> dict[str, Any]:
    profile = load_case_bundle("case_01_low_risk_low_load_low_budget").variants[0].input
    return profile.model_dump(mode="json")


def _fresh(payload: dict[str, Any], prefix: str = "sec") -> dict[str, Any]:
    payload = copy.deepcopy(payload)
    payload["trace_id"] = f"{prefix}-{uuid.uuid4().hex[:12]}"
    return payload


def _assert_unified(response, status_code: int, code: str | None = None) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    assert response.headers["content-type"].startswith("application/json")
    payload = response.json()
    assert set(payload) == {"error"}
    error = payload["error"]
    assert set(error) == {"code", "message", "details", "trace_id"}
    assert isinstance(error["message"], str) and error["message"]
    if code is not None:
        assert error["code"] == code, error
    text = response.text
    for marker in INTERNAL_MARKERS:
        assert marker not in text, (marker, text[:300])
    return error


def _draft_data(payload: dict[str, Any]) -> dict[str, Any]:
    groups = (
        "project",
        "documents",
        "workload",
        "security",
        "deployment",
        "budget_preferences",
        "sample",
    )
    data = {key: payload[key] for key in groups}
    data["assumptions"] = payload.get("assumptions", [])
    data["confidence"] = payload.get("confidence", "medium")
    return data


def _register_draft_snapshot(
    db_path: Path,
    profile_payload: dict[str, Any],
    *,
    draft_id: str = "draft_sec_stale",
    revision: int = 1,
    latest_trace_id: str | None = None,
) -> None:
    """Same local DB fixture helper as the report API tests (raw SQL)."""

    profile = CompanyProfile.model_validate(profile_payload)
    connection = sqlite3.connect(db_path)
    try:
        now = "2026-12-16T00:00:00Z"
        connection.execute(
            "INSERT OR IGNORE INTO wizard_drafts (draft_id, title, status, revision, "
            "current_step, draft_data_json, latest_snapshot_trace_id, "
            "latest_recommendation_id, submitted_revision, created_at, updated_at) "
            "VALUES (?, 'security-test', 'submitted', ?, 8, '{}', ?, NULL, ?, ?, ?)",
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


@pytest.fixture
def client(tmp_settings):
    with TestClient(create_app(tmp_settings), raise_server_exceptions=False) as test_client:
        yield test_client


def test_nan_infinity_unknown_enums_and_ranges_are_rejected(client) -> None:
    base = _case_payload()

    unknown = _fresh(base)
    unknown["unexpected_field"] = "must_not_be_accepted"
    response = client.post(PROFILES_PATH, json=unknown)
    _assert_unified(response, 422, "validation_error")

    nested_unknown = _fresh(base)
    nested_unknown["project"]["unexpected_nested"] = "x"
    response = client.post(PROFILES_PATH, json=nested_unknown)
    _assert_unified(response, 422, "validation_error")

    payload = _fresh(base)
    hostile_value = "<script>enum</script>"
    payload["confidence"] = hostile_value
    response = client.post(PROFILES_PATH, json=payload)
    error = _assert_unified(response, 422, "validation_error")
    assert hostile_value not in response.text
    assert error["details"] and error["details"][0]["field"] == "body.confidence"

    payload = _fresh(base)
    payload["deployment"]["deployment_mode"] = "public_model_api_evil"
    _assert_unified(client.post(PROFILES_PATH, json=payload), 422, "validation_error")

    # NaN / Infinity inside a numeric field: raw JSON must be rejected with
    # the unified envelope, never accepted as a numeric value.
    for token in ("NaN", "Infinity", "-Infinity"):
        payload = _fresh(base)
        payload["workload"]["daily_active_users"]["upper"] = "__NONFINITE__"
        raw = json.dumps(payload).replace('"__NONFINITE__"', token)
        response = client.post(
            PROFILES_PATH,
            content=raw.encode("utf-8"),
            headers={"content-type": "application/json"},
        )
        _assert_unified(response, 422, "validation_error")
        assert "__NONFINITE__" not in response.text

    # Negative and inverted budget ranges.
    for lower, upper in ((20000, 1000), (-500, 1000)):
        payload = _fresh(base)
        payload["budget_preferences"]["monthly_budget"] = {
            "value_status": "known",
            "lower": lower,
            "upper": upper,
            "lower_inclusive": True,
            "upper_inclusive": True,
            "currency": {"code": "CNY"},
            "unit": "major",
        }
        response = client.post(PROFILES_PATH, json=payload)
        _assert_unified(response, 422, "validation_error")

    long_string = "A" * 10000
    payload = _fresh(base)
    payload["project"]["project_name"] = long_string
    response = client.post(PROFILES_PATH, json=payload)
    error = _assert_unified(response, 422, "validation_error")
    assert long_string[:200] not in response.text
    assert error["details"][0]["type"] == "string_too_long"

    payload = _fresh(base)
    payload["assumptions"] = ["x"] * 500
    response = client.post(PROFILES_PATH, json=payload)
    _assert_unified(response, 422, "validation_error")
    assert len(response.text) < 2000


def test_deep_nesting_huge_arrays_and_large_bodies_fail_closed(client) -> None:
    deep = b'{"a":' * 3000 + b"1" + b"}" * 3000
    response = client.post(
        REPORTS_PATH, content=deep, headers={"content-type": "application/json"}
    )
    error = _assert_unified(response, 400, "bad_request")
    assert len(response.text) < 2000
    assert error["details"] is None

    deep_array = b'{"trace_id":"x","a":' + b"[" * 3000 + b"]" * 3000 + b"}"
    _assert_unified(
        client.post(
            REPORTS_PATH,
            content=deep_array,
            headers={"content-type": "application/json"},
        ),
        400,
        "bad_request",
    )

    huge_array = b'{"trace_id":[' + b"1," * 300000 + b"1]}"
    _assert_unified(
        client.post(
            REPORTS_PATH,
            content=huge_array,
            headers={"content-type": "application/json"},
        ),
        422,
        "validation_error",
    )

    huge_body = b'{"trace_id":"' + b"a" * (5 * 1024 * 1024) + b'"}'
    response = client.post(
        REPORTS_PATH, content=huge_body, headers={"content-type": "application/json"}
    )
    _assert_unified(response, 422, "validation_error")
    assert len(response.text) < 2000


def test_invalid_trace_ids_duplicate_and_missing_snapshots(client) -> None:
    for trace_id in (
        "../etc/passwd",
        "",
        "a" * 129,
        "a b",
        "a/b",
        "a'b\" OR 1=1 --",
    ):
        response = client.post(REPORTS_PATH, json={"trace_id": trace_id})
        _assert_unified(response, 422, "validation_error")
        response = client.post(RECOMMENDATIONS_PATH, json={"trace_id": trace_id})
        _assert_unified(response, 422, "validation_error")

    payload = _fresh(_case_payload(), "sec-dup")
    first = client.post(PROFILES_PATH, json=payload)
    assert first.status_code == 201, first.text
    second = client.post(PROFILES_PATH, json=payload)
    error = _assert_unified(second, 409, "company_profile_conflict")
    assert error["details"]["profile_trace_id"] == payload["trace_id"]

    missing = "sec-missing-" + uuid.uuid4().hex[:8]
    error = _assert_unified(
        client.post(REPORTS_PATH, json={"trace_id": missing}),
        404,
        "company_profile_not_found",
    )
    assert error["details"]["profile_trace_id"] == missing
    _assert_unified(
        client.post(RECOMMENDATIONS_PATH, json={"trace_id": missing}),
        404,
        "company_profile_not_found",
    )


def test_blocked_snapshot_is_refused_for_report_and_recommendation(client) -> None:
    payload = json.loads(
        (ROOT / "examples" / "company_profile.example.json").read_text(encoding="utf-8")
    )
    payload["trace_id"] = f"sec-blocked-{uuid.uuid4().hex[:10]}"
    payload["deployment"]["deployment_mode"] = "public_model_api"
    created = client.post(PROFILES_PATH, json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["assessment"]["status"] == "blocked"

    for path in (REPORTS_PATH, RECOMMENDATIONS_PATH):
        response = client.post(path, json={"trace_id": payload["trace_id"]})
        error = _assert_unified(response, 409, "company_profile_blocked")
        assert error["details"]["profile_trace_id"] == payload["trace_id"]
        assert "report_id" not in error["details"]


def test_stale_snapshot_download_requires_explicit_opt_in(client, tmp_settings) -> None:
    old_payload = _fresh(_case_payload(), "sec-stale-old")
    saved = client.post(PROFILES_PATH, json=old_payload)
    assert saved.status_code == 201, saved.text
    _register_draft_snapshot(
        tmp_settings.db_path,
        old_payload,
        draft_id="draft_sec_stale",
        revision=1,
        latest_trace_id=old_payload["trace_id"],
    )
    old_report = client.post(REPORTS_PATH, json={"trace_id": old_payload["trace_id"]})
    assert old_report.status_code == 201, old_report.text
    old_id = old_report.json()["report_id"]

    new_payload = copy.deepcopy(old_payload)
    new_payload["trace_id"] = f"sec-stale-new-{uuid.uuid4().hex[:8]}"
    new_payload["project"]["project_name"] = "更新后的项目"
    assert client.post(PROFILES_PATH, json=new_payload).status_code == 201
    _register_draft_snapshot(
        tmp_settings.db_path,
        new_payload,
        draft_id="draft_sec_stale",
        revision=2,
        latest_trace_id=new_payload["trace_id"],
    )

    view = client.get(f"{REPORTS_PATH}/{old_id}")
    assert view.status_code == 200
    assert view.json()["freshness"]["stale"] is True
    assert view.json()["freshness"]["stale_reason"] == "newer_input_snapshot_available"

    refused = client.get(f"{REPORTS_PATH}/{old_id}/download", params={"format": "json"})
    error = _assert_unified(refused, 409, "report_stale")
    assert error["details"]["allow_stale"] is True
    assert "report_json" not in refused.text

    allowed = client.get(
        f"{REPORTS_PATH}/{old_id}/download",
        params={"format": "json", "allow_stale": "true"},
    )
    assert allowed.status_code == 200
    assert allowed.headers["x-report-stale"] == "true"


def test_wizard_invalid_state_transitions(client) -> None:
    incomplete = client.post(
        f"{WIZARD}/drafts",
        json={"title": "sec-state", "draft_data": {}, "current_step": 1},
    )
    assert incomplete.status_code == 201, incomplete.text
    draft_id = incomplete.json()["draft_id"]

    _assert_unified(
        client.get(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        404,
        "wizard_recommendation_not_found",
    )
    _assert_unified(
        client.post(f"{WIZARD}/drafts/{draft_id}/submit"),
        409,
        "wizard_draft_incomplete",
    )
    _assert_unified(
        client.post(f"{WIZARD}/drafts/{draft_id}/validate/step/0"),
        422,
        "wizard_draft_invalid",
    )
    _assert_unified(
        client.post(f"{WIZARD}/drafts/{draft_id}/validate/step/abc"),
        422,
        "validation_error",
    )
    _assert_unified(
        client.put(
            f"{WIZARD}/drafts/{draft_id}",
            json={"title": "x", "unexpected": "field"},
        ),
        422,
        "validation_error",
    )

    payload = _fresh(_case_payload(), "sec-wiz")
    complete = client.post(
        f"{WIZARD}/drafts",
        json={
            "title": "sec-state-complete",
            "draft_data": _draft_data(payload),
            "current_step": 1,
        },
    )
    assert complete.status_code == 201, complete.text
    complete_id = complete.json()["draft_id"]
    validated = client.post(f"{WIZARD}/drafts/{complete_id}/validate")
    assert validated.status_code == 200, validated.text
    submitted = client.post(f"{WIZARD}/drafts/{complete_id}/submit")
    assert submitted.status_code == 201, submitted.text
    duplicate = client.post(f"{WIZARD}/drafts/{complete_id}/submit")
    _assert_unified(duplicate, 409, "wizard_already_submitted")


def test_sql_injection_like_query_input_is_parameterized(client) -> None:
    payload = _fresh(_case_payload(), "sec-sql")
    assert client.post(PROFILES_PATH, json=payload).status_code == 201
    created = client.post(REPORTS_PATH, json={"trace_id": payload["trace_id"]})
    assert created.status_code == 201, created.text
    report_id = created.json()["report_id"]

    injected = client.get(REPORTS_PATH, params={"trace_id": "' OR 1=1 --"})
    assert injected.status_code == 200
    assert injected.json() == {"reports": []}
    exact = client.get(REPORTS_PATH, params={"trace_id": payload["trace_id"]})
    assert exact.status_code == 200
    assert [item["report_id"] for item in exact.json()["reports"]] == [report_id]

    response = client.get("/api/v1/reports/report_x'%20OR%20'1'%3D'1")
    _assert_unified(response, 404, "report_not_found")
    response = client.get(f"{WIZARD}/drafts/wizd_x'%20OR%20'1'%3D'1")
    _assert_unified(response, 404, "wizard_draft_not_found")
    response = client.get(
        "/api/v1/company-profiles/t'%20OR%20'1'%3D'1"
    )
    _assert_unified(response, 404, "company_profile_not_found")
    _assert_unified(
        client.get(f"{REPORTS_PATH}/{report_id}/download", params={"format": "exe"}),
        422,
        "validation_error",
    )


def test_errors_are_unified_json_without_stack_or_internal_paths(client) -> None:
    malformed = client.post(
        REPORTS_PATH,
        content=b'{"trace_id":',
        headers={"content-type": "application/json"},
    )
    assert malformed.status_code in (400, 422)
    _assert_unified(malformed, malformed.status_code)

    unknown = client.get("/api/v1/does-not-exist")
    _assert_unified(unknown, 404, "not_found")

    hostile_path = client.get("/api/v1/%3Cscript%3Ealert(1)%3C/script%3E")
    _assert_unified(hostile_path, 404, "not_found")
    assert "<script>" not in hostile_path.text

    for path in ("/static/../app/main.py", "/static/%2e%2e%2fapp%2fmain.py"):
        response = client.get(path)
        _assert_unified(response, 404, "not_found")
        assert "create_app" not in response.text

    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404
