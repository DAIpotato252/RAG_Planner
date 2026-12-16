"""End-to-end HTTP tests for CompanyProfile save/read snapshots.

The tests boot the real app with a temporary SQLite database (``tmp_settings``)
so the checked-in ``data/`` directory is never touched. They cover:

* the example CompanyProfile is a valid contract document;
* save then read returns the normalized snapshot, and SQLite stores the
  documented columns (ready and blocked drafts);
* structural validation failures return the unified 422 error without
  writing anything, echoing user text or leaking stack traces;
* duplicate ``trace_id`` returns 409 and never overwrites the original row;
* unknown egress values stay ``unknown`` and yield confirmations (never
  treated as allowed);
* HTML-like user text round-trips as JSON data, not as HTML;
* request logs contain metadata only (no body text, aliases or query string).
"""

from __future__ import annotations

import copy
import io
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from app.core.config import APP_VERSION, SCHEMA_VERSION
from app.core.logging import LOGGER_NAME, configure_logging
from app.main import create_app
from app.schemas.company_profile import CompanyProfile

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES_DIR = ROOT / "examples"
EXAMPLE_PATH = EXAMPLES_DIR / "company_profile.example.json"
SCHEMA_PATH = ROOT / "contracts" / "company_profile.schema.json"
MINIMAL_PATH = ROOT / "tests" / "fixtures" / "profiles" / "minimal.json"
FULL_PATH = ROOT / "tests" / "fixtures" / "profiles" / "full.json"

PROFILES_PATH = "/api/v1/company-profiles"
EXPECTED_ERROR_KEYS = {"code", "message", "details", "trace_id"}
EXPECTED_ROW_COLUMNS = {
    "trace_id",
    "schema_version",
    "validation_status",
    "created_at",
    "saved_at",
    "profile_json",
    "assessment_json",
}


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _example_payload() -> dict[str, Any]:
    return _load_json(EXAMPLE_PATH)


def _row_count(db_path: Path) -> int:
    connection = sqlite3.connect(db_path)
    try:
        return int(
            connection.execute("SELECT COUNT(*) FROM company_profiles").fetchone()[0]
        )
    finally:
        connection.close()


@pytest.fixture
def client(tmp_settings):
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# Health and example documents
# ---------------------------------------------------------------------------


def test_health_endpoint_reports_expected_versions(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert body["status"] == "ok"
    assert body["app_version"] == APP_VERSION == "0.1.0"
    assert body["schema_version"] == SCHEMA_VERSION == "1.0.0"


def test_every_example_validates_against_schema_and_models():
    files = sorted(EXAMPLES_DIR.glob("*.json"))
    assert files, "examples/ must contain at least one CompanyProfile JSON document"
    validator = Draft202012Validator(_load_json(SCHEMA_PATH))
    for path in files:
        payload = _load_json(path)
        schema_errors = [error.message for error in validator.iter_errors(payload)]
        assert schema_errors == [], f"{path.name}: {schema_errors}"
        profile = CompanyProfile.model_validate(payload)
        dumped = profile.model_dump(mode="json")
        assert CompanyProfile.model_validate(dumped).model_dump(mode="json") == dumped


# ---------------------------------------------------------------------------
# Save / read happy paths
# ---------------------------------------------------------------------------


def test_save_example_and_read_it_back(client):
    payload = _example_payload()
    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 201
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"profile", "assessment", "saved_at"}

    expected_profile = CompanyProfile.model_validate(payload).model_dump(mode="json")
    assert body["profile"] == expected_profile
    assert body["assessment"]["assessment_version"] == "1.0.0"
    assert body["assessment"]["status"] == "ready"
    assert body["assessment"]["hard_conflicts"] == []
    assert body["saved_at"]
    assert body["saved_at"].endswith("Z")

    read = client.get(f"{PROFILES_PATH}/{payload['trace_id']}")
    assert read.status_code == 200
    assert read.headers["content-type"].startswith("application/json")
    assert read.json() == body
    # Re-reading and re-validating the stored snapshot stays deterministic.
    read_again = client.get(f"{PROFILES_PATH}/{payload['trace_id']}")
    assert read_again.status_code == 200
    assert read_again.json() == body


def test_full_fixture_can_be_saved_and_read(client):
    payload = _load_json(FULL_PATH)
    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 201
    body = response.json()
    assert body["profile"]["trace_id"] == payload["trace_id"]
    assert body["assessment"]["status"] == "ready"
    read = client.get(f"{PROFILES_PATH}/{payload['trace_id']}")
    assert read.status_code == 200
    assert read.json() == body


def test_saved_row_has_documented_snapshot_columns(client, tmp_settings):
    payload = _example_payload()
    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 201
    expected = response.json()

    connection = sqlite3.connect(tmp_settings.db_path)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute("SELECT * FROM company_profiles").fetchall()
    finally:
        connection.close()

    assert len(rows) == 1
    row = rows[0]
    assert set(row.keys()) == EXPECTED_ROW_COLUMNS
    assert row["trace_id"] == payload["trace_id"]
    assert row["schema_version"] == "1.0.0"
    assert row["validation_status"] == expected["assessment"]["status"] == "ready"
    assert row["created_at"] == expected["profile"]["created_at"]
    assert row["saved_at"] == expected["saved_at"]
    assert json.loads(row["profile_json"]) == expected["profile"]
    assert json.loads(row["assessment_json"]) == expected["assessment"]


def test_hard_semantic_conflict_is_saved_as_blocked_draft(client, tmp_settings):
    payload = _example_payload()
    payload["deployment"]["deployment_mode"] = "public_model_api"

    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 201
    body = response.json()
    assessment = body["assessment"]
    assert assessment["status"] == "blocked"
    conflict_codes = {issue["code"] for issue in assessment["hard_conflicts"]}
    assert "data_egress_public_api_conflict" in conflict_codes

    read = client.get(f"{PROFILES_PATH}/{payload['trace_id']}")
    assert read.status_code == 200
    assert read.json() == body

    connection = sqlite3.connect(tmp_settings.db_path)
    try:
        stored = connection.execute(
            "SELECT validation_status, assessment_json FROM company_profiles "
            "WHERE trace_id = ?",
            (payload["trace_id"],),
        ).fetchone()
    finally:
        connection.close()
    assert stored is not None and stored[0] == "blocked"
    stored_assessment = json.loads(stored[1])
    assert stored_assessment == assessment
    stored_conflict_codes = {
        issue["code"] for issue in stored_assessment["hard_conflicts"]
    }
    assert "data_egress_public_api_conflict" in stored_conflict_codes


def test_unknown_egress_with_public_model_api_is_ready_with_confirmation(client):
    payload = _example_payload()
    payload["deployment"]["deployment_mode"] = "public_model_api"
    egress_fields = (
        "raw_documents_egress_allowed",
        "retrieval_chunks_egress_allowed",
        "user_query_egress_allowed",
        "model_output_egress_allowed",
    )
    for field in egress_fields:
        payload["security"][field] = "unknown"
    payload["security"]["external_service_permission"] = "allowed_specific"
    payload["security"]["external_service_regions"] = ["domestic_only"]

    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 201
    body = response.json()
    assessment = body["assessment"]
    assert assessment["status"] == "ready"
    assert assessment["hard_conflicts"] == []
    confirmation_codes = {
        issue["code"] for issue in assessment["required_confirmations"]
    }
    assert "unknown_data_boundary_public_api_confirmation" in confirmation_codes
    for field in egress_fields:
        assert f"security.{field}" in assessment["unknown_fields"]
        assert body["profile"]["security"][field] == "unknown"

    read = client.get(f"{PROFILES_PATH}/{payload['trace_id']}")
    assert read.json() == body


# ---------------------------------------------------------------------------
# Duplicate and missing snapshots
# ---------------------------------------------------------------------------


def test_duplicate_post_returns_409_and_keeps_original_snapshot(client, tmp_settings):
    payload = _example_payload()
    first = client.post(PROFILES_PATH, json=payload)
    assert first.status_code == 201
    original = first.json()

    changed = copy.deepcopy(payload)
    sensitive = "尝试覆盖的敏感名称-OVERWRITE-CHECK"
    changed["project"]["project_name"] = sensitive
    second = client.post(PROFILES_PATH, json=changed)
    assert second.status_code == 409
    assert second.headers["content-type"].startswith("application/json")

    body = second.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == EXPECTED_ERROR_KEYS
    assert error["code"] == "company_profile_conflict"
    assert error["details"] == {"profile_trace_id": payload["trace_id"]}
    assert error["trace_id"]
    assert sensitive not in second.text
    assert "Traceback" not in second.text

    read = client.get(f"{PROFILES_PATH}/{payload['trace_id']}")
    assert read.status_code == 200
    assert read.json() == original
    assert _row_count(tmp_settings.db_path) == 1


def test_missing_snapshot_returns_unified_404(client):
    response = client.get(f"{PROFILES_PATH}/no-such-profile")
    assert response.status_code == 404
    error = response.json()["error"]
    assert set(error) == EXPECTED_ERROR_KEYS
    assert error["code"] == "company_profile_not_found"
    assert error["details"] == {"profile_trace_id": "no-such-profile"}
    assert error["trace_id"]


def test_lookup_uses_parameterized_sql(client):
    client.post(PROFILES_PATH, json=_example_payload())
    injection = "' OR 1=1 --"
    response = client.get(f"{PROFILES_PATH}/{quote(injection, safe='')}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "company_profile_not_found"


# ---------------------------------------------------------------------------
# Structural validation (422) without persistence or input echo
# ---------------------------------------------------------------------------


def _set_unknown_enum(payload: dict[str, Any]) -> None:
    payload["security"]["acl_granularity"] = "group"


def _set_negative_quantity(payload: dict[str, Any]) -> None:
    payload["documents"]["document_total_size"] = {
        "value_status": "known",
        "lower": -1,
        "upper": 5,
        "unit": "GB",
    }


def _set_inverted_range(payload: dict[str, Any]) -> None:
    payload["documents"]["document_total_size"] = {
        "value_status": "known",
        "lower": 10,
        "upper": 5,
        "unit": "GB",
    }


def _set_invalid_unit(payload: dict[str, Any]) -> None:
    payload["documents"]["document_total_size"] = {
        "value_status": "known",
        "preset": "1_to_10gb",
        "unit": "TB",
    }


def _drop_required_security_field(payload: dict[str, Any]) -> None:
    del payload["security"]["must_acl_prefilter"]


def _set_coerced_tristate(payload: dict[str, Any]) -> None:
    payload["security"]["raw_documents_egress_allowed"] = "true"


def _add_extra_security_field(payload: dict[str, Any]) -> None:
    payload["security"]["unexpected_flag"] = True


def _drop_conditional_field(payload: dict[str, Any]) -> None:
    payload["project"]["launch_goal"] = "existing_system_modernization"


def _set_other_industry_without_text(payload: dict[str, Any]) -> None:
    payload["project"]["industry"] = "other"


def _drop_required_group(payload: dict[str, Any]) -> None:
    del payload["sample"]


def _drop_trace_id(payload: dict[str, Any]) -> None:
    del payload["trace_id"]


INVALID_MUTATIONS: dict[str, Callable[[dict[str, Any]], None]] = {
    "unknown_enum": _set_unknown_enum,
    "negative_quantity": _set_negative_quantity,
    "inverted_range": _set_inverted_range,
    "invalid_unit": _set_invalid_unit,
    "missing_required_security_field": _drop_required_security_field,
    "coerced_tristate": _set_coerced_tristate,
    "extra_security_field": _add_extra_security_field,
    "missing_conditional_field": _drop_conditional_field,
    "other_industry_without_text": _set_other_industry_without_text,
    "missing_required_group": _drop_required_group,
    "missing_trace_id": _drop_trace_id,
}


@pytest.mark.parametrize("mutation_name", sorted(INVALID_MUTATIONS))
def test_invalid_payload_returns_unified_422_without_saving(
    client, tmp_settings, mutation_name
):
    payload = _example_payload()
    INVALID_MUTATIONS[mutation_name](payload)

    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == EXPECTED_ERROR_KEYS
    assert error["code"] == "validation_error"
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["details"], list) and error["details"]
    for item in error["details"]:
        assert set(item) == {"field", "message", "type"}
        assert isinstance(item["field"], str) and item["field"]
        assert isinstance(item["message"], str) and item["message"]
        assert isinstance(item["type"], str) and item["type"]
    assert isinstance(error["trace_id"], str) and error["trace_id"]
    assert "Traceback" not in response.text
    assert _row_count(tmp_settings.db_path) == 0


def test_validation_error_never_echoes_user_text(client, tmp_settings):
    payload = _example_payload()
    project_secret = "绝密项目名称-" + "长" * 120
    trace_secret = "TRACE-SECRET-<script>"
    payload["project"]["project_name"] = project_secret
    payload["trace_id"] = trace_secret

    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 422
    assert "绝密项目名称" not in response.text
    assert "TRACE-SECRET-" not in response.text
    assert "<script>" not in response.text
    assert response.json()["error"]["code"] == "validation_error"
    assert _row_count(tmp_settings.db_path) == 0


def test_malformed_json_returns_unified_422(client):
    response = client.post(
        PROFILES_PATH,
        content="{not valid json",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/json")
    error = response.json()["error"]
    assert set(error) == EXPECTED_ERROR_KEYS
    assert error["code"] == "validation_error"
    assert isinstance(error["details"], list) and error["details"]
    assert error["trace_id"]
    assert "Traceback" not in response.text


# ---------------------------------------------------------------------------
# Output safety and logging privacy
# ---------------------------------------------------------------------------


def test_html_like_user_text_roundtrips_as_json_not_html(client):
    payload = _example_payload()
    marker = (
        "<script>alert('xss')</script> <img src=x onerror=alert(1)> & \"quoted\""
    )
    payload["project"]["organization_alias"] = marker

    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 201
    assert response.headers["content-type"].startswith("application/json")
    assert "text/html" not in response.headers["content-type"]
    assert response.json()["profile"]["project"]["organization_alias"] == marker

    read = client.get(f"{PROFILES_PATH}/{payload['trace_id']}")
    assert read.status_code == 200
    assert read.headers["content-type"].startswith("application/json")
    assert read.json()["profile"]["project"]["organization_alias"] == marker


@pytest.fixture
def captured_log_buffer():
    logger = logging.getLogger(LOGGER_NAME)
    original_handlers = list(logger.handlers)
    original_level = logger.level
    original_propagate = logger.propagate
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer, force=True)
    try:
        yield buffer
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        for handler in original_handlers:
            logger.addHandler(handler)
        logger.setLevel(original_level)
        logger.propagate = original_propagate


@pytest.fixture
def log_capture_client(tmp_settings, captured_log_buffer):
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


def test_request_logs_contain_only_metadata(log_capture_client, captured_log_buffer):
    payload = _example_payload()
    alias = "绝密企业别名-LEAK-CHECK-企鹅"
    project_name = "绝密项目名称-LEAK-CHECK"
    payload["project"]["organization_alias"] = alias
    payload["project"]["project_name"] = project_name

    save = log_capture_client.post(
        f"{PROFILES_PATH}?token=QUERY-LEAK-CHECK", json=payload
    )
    assert save.status_code == 201
    trace_id = payload["trace_id"]
    read = log_capture_client.get(f"{PROFILES_PATH}/{trace_id}")
    assert read.status_code == 200
    conflict = log_capture_client.post(PROFILES_PATH, json=payload)
    assert conflict.status_code == 409

    logs = captured_log_buffer.getvalue()
    assert f"request method=POST path={PROFILES_PATH} status=201" in logs
    assert f"request method=GET path={PROFILES_PATH}/{trace_id} status=200" in logs
    assert f"request method=POST path={PROFILES_PATH} status=409" in logs
    for secret in (
        alias,
        project_name,
        "QUERY-LEAK-CHECK",
        "organization_alias",
        "raw_documents_egress_allowed",
    ):
        assert secret not in logs
