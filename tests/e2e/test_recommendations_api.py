"""End-to-end HTTP tests for the deterministic recommendation API.

The tests boot the real app with a temporary SQLite database (``tmp_settings``)
so the checked-in ``data/`` directory is never touched. They cover:

* save CompanyProfile → POST /api/v1/recommendations → GET recommendation →
  GET trace round trips, with the response validating against the existing
  Recommendation / RecommendationTrace contracts;
* persistent idempotency: repeated calls for the same profile snapshot return
  byte-identical JSON and keep one row (same ``saved_at``);
* four-architecture coverage through the real API (lightweight_api,
  private_single_node, hybrid, distributed);
* cost stays ``unknown`` with null bounds (never 0 or an invented amount);
* missing profile → 404, blocked profile → 409 ``company_profile_blocked``
  with no generation and no profile text echoed;
* invalid request bodies / trace ids → unified 422 without echoing input;
* unknown recommendation ids → unified 404;
* unified error shape and disabled docs endpoints.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.schemas.company_profile import CompanyProfile
from app.schemas.recommendation import Recommendation
from app.schemas.recommendation_trace import RecommendationTrace
from app.services.case_loader import load_case_bundle

ROOT = Path(__file__).resolve().parents[2]
MINIMAL_PATH = ROOT / "tests" / "fixtures" / "profiles" / "minimal.json"

PROFILES_PATH = "/api/v1/company-profiles"
RECOMMENDATIONS_PATH = "/api/v1/recommendations"
EXPECTED_ERROR_KEYS = {"code", "message", "details", "trace_id"}
EXPECTED_ROW_COLUMNS = {
    "recommendation_id",
    "trace_id",
    "schema_version",
    "status",
    "recommendation_json",
    "trace_json",
    "created_at",
    "saved_at",
}
EGRESS_FIELDS = (
    "raw_documents_egress_allowed",
    "retrieval_chunks_egress_allowed",
    "user_query_egress_allowed",
    "model_output_egress_allowed",
)


def _case_payload(case_id: str) -> dict[str, Any]:
    profile = load_case_bundle(case_id).variants[0].input
    return profile.model_dump(mode="json")


def _recommendation_count(db_path: Path) -> int:
    connection = sqlite3.connect(db_path)
    try:
        return int(
            connection.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0]
        )
    finally:
        connection.close()


def _assert_unified_error(response, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == EXPECTED_ERROR_KEYS
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    assert error["trace_id"]
    return error


def _assert_unknown_cost(recommendation: dict[str, Any]) -> None:
    for tier in recommendation["tiers"]:
        solution = tier["solution"]
        if solution is None:
            continue
        cost = solution["cost_estimate"]
        assert cost["status"] == "unknown"
        assert "total" not in cost
        assert cost["one_time"]["amount"]["value_status"] == "unknown"
        assert cost["monthly"]["amount"]["value_status"] == "unknown"
        for period in (cost["one_time"], cost["monthly"]):
            assert period["amount"]["lower"] is None
            assert period["amount"]["upper"] is None


@pytest.fixture
def client(tmp_settings):
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


def _save_profile(client: TestClient, payload: dict[str, Any]) -> None:
    response = client.post(PROFILES_PATH, json=payload)
    assert response.status_code == 201
    assert response.json()["assessment"]["status"] == "ready"


# ---------------------------------------------------------------------------
# Happy path: save → recommend → read → trace
# ---------------------------------------------------------------------------
def test_save_profile_generate_read_and_trace(client, tmp_settings) -> None:
    payload = _case_payload("case_01_low_risk_low_load_low_budget")
    _save_profile(client, payload)
    trace_id = payload["trace_id"]

    response = client.post(RECOMMENDATIONS_PATH, json={"trace_id": trace_id})
    assert response.status_code == 201
    assert response.headers["content-type"].startswith("application/json")
    recommendation = response.json()
    assert Recommendation.model_validate(recommendation).model_dump(
        mode="json"
    ) == recommendation
    assert recommendation["trace_id"] == trace_id
    assert recommendation["references"]["input_trace_id"] == trace_id
    assert recommendation["references"]["input_snapshot_id"].startswith("profile_")
    assert recommendation["status"] == "partial"
    assert recommendation["schema_version"] == "1.0.0"
    _assert_unknown_cost(recommendation)

    recommendation_id = recommendation["id"]
    assert recommendation_id.startswith("rec_")

    read = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}")
    assert read.status_code == 200
    assert read.headers["content-type"].startswith("application/json")
    assert read.json() == recommendation

    trace_response = client.get(
        f"{RECOMMENDATIONS_PATH}/{recommendation_id}/trace"
    )
    assert trace_response.status_code == 200
    assert trace_response.headers["content-type"].startswith("application/json")
    trace = trace_response.json()
    assert RecommendationTrace.model_validate(trace).model_dump(
        mode="json"
    ) == trace
    assert trace["recommendation_id"] == recommendation_id
    assert trace["trace_id"] == trace_id
    assert trace["final_status"] == recommendation["status"]
    assert trace["rule_evaluations"]
    assert trace["tier_rules"]
    assert trace["candidates"]
    assert trace["quality_floor"]["rule_id"]
    for candidate in trace["candidates"]:
        assert {"upgrades", "capability_requirements", "violations"} <= set(candidate)

    connection = sqlite3.connect(tmp_settings.db_path)
    try:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM recommendations WHERE recommendation_id = ?",
            (recommendation_id,),
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    assert set(row.keys()) == EXPECTED_ROW_COLUMNS
    assert row["trace_id"] == trace_id
    assert row["status"] == recommendation["status"]
    assert row["created_at"] == recommendation["created_at"] == payload["created_at"]
    assert row["saved_at"].endswith("Z")
    assert json.loads(row["recommendation_json"]) == recommendation
    assert json.loads(row["trace_json"]) == trace


def test_repeated_post_is_deterministic_and_persists_once(client, tmp_settings) -> None:
    payload = _case_payload("case_01_low_risk_low_load_low_budget")
    _save_profile(client, payload)
    body = {"trace_id": payload["trace_id"]}

    first = client.post(RECOMMENDATIONS_PATH, json=body)
    assert first.status_code == 201
    second = client.post(RECOMMENDATIONS_PATH, json=body)
    assert second.status_code == 201
    assert second.json() == first.json()

    recommendation_id = first.json()["id"]
    assert _recommendation_count(tmp_settings.db_path) == 1

    trace_first = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}/trace")
    trace_second = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}/trace")
    assert trace_first.status_code == trace_second.status_code == 200
    assert trace_first.json() == trace_second.json()


def test_four_architecture_families_round_trip_through_api(client, tmp_settings) -> None:
    cases = [
        "case_01_low_risk_low_load_low_budget",
        "case_03_single_gpu_private",
        "case_06_high_concurrency_service",
        "case_09_unknown_boundary_public_api",
    ]
    seen_architectures: set[str] = set()
    for case_id in cases:
        payload = _case_payload(case_id)
        _save_profile(client, payload)
        response = client.post(
            RECOMMENDATIONS_PATH, json={"trace_id": payload["trace_id"]}
        )
        assert response.status_code == 201, response.text
        recommendation = response.json()
        assert Recommendation.model_validate(recommendation).model_dump(
            mode="json"
        ) == recommendation
        _assert_unknown_cost(recommendation)
        for tier in recommendation["tiers"]:
            solution = tier["solution"]
            if solution is not None:
                seen_architectures.add(solution["architecture_template_id"])
        read = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation['id']}")
        assert read.status_code == 200 and read.json() == recommendation
        trace = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation['id']}/trace")
        assert trace.status_code == 200
        assert trace.json()["candidates"]

    assert {
        "lightweight_api",
        "private_single_node",
        "hybrid",
        "distributed",
    } <= seen_architectures
    assert _recommendation_count(tmp_settings.db_path) == len(cases)


# ---------------------------------------------------------------------------
# Missing / blocked profiles
# ---------------------------------------------------------------------------
def test_missing_profile_returns_404(client, tmp_settings) -> None:
    response = client.post(
        RECOMMENDATIONS_PATH, json={"trace_id": "no-such-profile"}
    )
    error = _assert_unified_error(
        response, 404, "company_profile_not_found"
    )
    assert error["details"] == {"profile_trace_id": "no-such-profile"}
    assert _recommendation_count(tmp_settings.db_path) == 0


def test_blocked_profile_returns_409_without_generating(client, tmp_settings) -> None:
    payload = copy.deepcopy(json.loads(MINIMAL_PATH.read_text(encoding="utf-8")))
    payload["trace_id"] = "fixture-blocked-e2e-001"
    sensitive = "SENSITIVE-BLOCKED-PROJECT-NAME"
    payload["project"]["project_name"] = sensitive
    payload["deployment"]["deployment_mode"] = "public_model_api"
    for field in EGRESS_FIELDS:
        payload["security"][field] = True
    payload["security"]["external_service_permission"] = "not_allowed"

    saved = client.post(PROFILES_PATH, json=payload)
    assert saved.status_code == 201
    assert saved.json()["assessment"]["status"] == "blocked"
    conflict_codes = {
        issue["code"] for issue in saved.json()["assessment"]["hard_conflicts"]
    }
    assert "external_service_not_allowed_conflict" in conflict_codes

    response = client.post(
        RECOMMENDATIONS_PATH, json={"trace_id": payload["trace_id"]}
    )
    error = _assert_unified_error(response, 409, "company_profile_blocked")
    assert set(error["details"]) == {"profile_trace_id", "hard_conflict_codes"}
    assert error["details"]["profile_trace_id"] == payload["trace_id"]
    assert set(error["details"]["hard_conflict_codes"]) == conflict_codes
    assert sensitive not in response.text
    assert _recommendation_count(tmp_settings.db_path) == 0


# ---------------------------------------------------------------------------
# Validation / not found / unified errors
# ---------------------------------------------------------------------------
def test_invalid_request_bodies_return_422_without_echo(client, tmp_settings) -> None:
    _save_profile(client, _case_payload("case_01_low_risk_low_load_low_budget"))
    cases = [
        {},
        {"trace_id": "BAD ID!"},
        {"trace_id": 123},
        {"trace_id": "valid-id", "unknown_field": "SENSITIVE-EXTRA-VALUE"},
    ]
    for body in cases:
        response = client.post(RECOMMENDATIONS_PATH, json=body)
        error = _assert_unified_error(response, 422, "validation_error")
        assert isinstance(error["details"], list) and error["details"]
        for item in error["details"]:
            assert set(item) == {"field", "message", "type"}
        assert "SENSITIVE-EXTRA-VALUE" not in response.text
        assert "BAD ID!" not in response.text
        assert _recommendation_count(tmp_settings.db_path) == 0

    # Extra field alongside a valid trace id must still be rejected.
    profile = _case_payload("case_01_low_risk_low_load_low_budget")
    response = client.post(
        RECOMMENDATIONS_PATH,
        json={"trace_id": profile["trace_id"], "project": {"project_name": "X"}},
    )
    _assert_unified_error(response, 422, "validation_error")
    assert _recommendation_count(tmp_settings.db_path) == 0


def test_unknown_recommendation_returns_unified_404(client) -> None:
    for path in (
        f"{RECOMMENDATIONS_PATH}/rec_missing",
        f"{RECOMMENDATIONS_PATH}/rec_missing/trace",
    ):
        response = client.get(path)
        error = _assert_unified_error(response, 404, "recommendation_not_found")
        assert error["details"] == {"recommendation_id": "rec_missing"}


def test_docs_endpoints_stay_disabled(client) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        response = client.get(path)
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("application/json")
        body = response.json()
        assert set(body) == {"error"}
        assert set(body["error"]) == EXPECTED_ERROR_KEYS
        assert body["error"]["code"] == "not_found"
