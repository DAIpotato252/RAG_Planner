"""Stage-8 boundary tests: ACL prefilter, high-risk safeguards, realtime tools.

Hard constraints never depend on error-risk acceptance, cost preferences or
soft scores, and a blocked input (including the conservative "unknown" branch)
never produces a formal recommendation.
"""

from __future__ import annotations

import copy
import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.schemas.company_profile import CompanyProfile
from app.services.case_loader import load_case_bundle
from app.services.recommendation_engine import build_recommendation
from app.services.recommendation_store import (
    ProfileBlockedError,
    load_profile_for_recommendation,
)

PROFILES_PATH = "/api/v1/company-profiles"
RECOMMENDATIONS_PATH = "/api/v1/recommendations"
EGRESS_FIELDS = (
    "raw_documents_egress_allowed",
    "retrieval_chunks_egress_allowed",
    "user_query_egress_allowed",
    "model_output_egress_allowed",
)


def _case(case_id: str) -> dict[str, Any]:
    return load_case_bundle(case_id).variants[0].input.model_dump(mode="json")


def _build(payload: dict[str, Any]):
    return build_recommendation(CompanyProfile.model_validate(payload))


def _hits(result) -> list[str]:
    return [hit.rule_id for hit in result.evaluation.hits]


def _generated(result) -> list[dict[str, Any]]:
    rec = result.recommendation.model_dump(mode="json")
    return [
        tier
        for tier in rec["tiers"]
        if tier["status"] == "generated" and tier["solution"] is not None
    ]


def _component_ids(tier: dict[str, Any]) -> set[str]:
    return {c["component_id"] for c in tier["solution"]["components"]}


def _all_component_ids(result) -> set[str]:
    ids: set[str] = set()
    for tier in _generated(result):
        ids |= _component_ids(tier)
    return ids


def _codes(items: list[dict[str, Any]]) -> list[str]:
    return [item["code"] for item in items]


def _safe_base() -> dict[str, Any]:
    payload = _case("case_09_unknown_boundary_public_api")
    for field in EGRESS_FIELDS:
        payload["security"][field] = True
    return payload


# ---------------------------------------------------------------------------
# ACL prefilter
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("granularity", ["department", "role", "document_or_individual"])
def test_acl_granularity_requires_acl_prefilter_and_component(granularity: str) -> None:
    payload = _safe_base()
    payload["project"]["query_types"] = ["static_doc_qa"]
    payload["security"]["acl_granularity"] = granularity
    payload["security"]["must_acl_prefilter"] = False

    result = _build(payload)
    assert "require_acl_prefilter" in _hits(result)
    generated = _generated(result)
    assert generated, "local GPU keeps local tiers feasible"
    for tier in generated:
        assert "acl_policy_service" in _component_ids(tier)


def test_must_acl_prefilter_conflicts_with_acl_none() -> None:
    payload = _safe_base()
    payload["security"]["acl_granularity"] = "none"
    payload["security"]["must_acl_prefilter"] = True

    result = _build(payload)
    assessment = result.assessment.model_dump(mode="json")
    assert assessment["status"] == "blocked"
    assert "acl_prefilter_conflict" in _codes(assessment["hard_conflicts"])
    rec = result.recommendation.model_dump(mode="json")
    assert rec["status"] == "blocked_by_hard_conflict"
    assert _generated(result) == []


def test_unknown_acl_fails_closed_with_prefilter_component() -> None:
    payload = _safe_base()
    payload["security"]["acl_granularity"] = "unknown"
    payload["security"]["must_acl_prefilter"] = False

    result = _build(payload)
    assessment = result.assessment.model_dump(mode="json")
    assert assessment["status"] == "ready"
    # The rule effect requires the ACL confirmation; it is surfaced on the
    # recommendation's required confirmations.
    rec = result.recommendation.model_dump(mode="json")
    assert "unknown_security_rule_confirmation" in _codes(rec["required_confirmations"])
    assert "fail_closed_on_unknown_acl_requirement" in _hits(result)
    generated = _generated(result)
    assert generated
    for tier in generated:
        assert "acl_policy_service" in _component_ids(tier)


# ---------------------------------------------------------------------------
# High-risk decision support
# ---------------------------------------------------------------------------
def test_high_risk_decision_requires_citation_audit_and_human_review() -> None:
    payload = _case("case_08_high_risk_audit_human_review")
    result = _build(payload)
    assert "require_high_risk_safeguards" in _hits(result)
    generated = _generated(result)
    assert generated
    for tier in generated:
        ids = _component_ids(tier)
        assert {"citation_service", "audit_log_service", "human_review_console"} <= ids


def test_high_risk_false_safeguard_is_blocked() -> None:
    payload = _case("case_08_high_risk_audit_human_review")
    payload["security"]["must_provide_citation"] = False
    result = _build(payload)
    assessment = result.assessment.model_dump(mode="json")
    assert assessment["status"] == "blocked"
    assert "high_risk_safeguards_conflict" in _codes(assessment["hard_conflicts"])
    assert _generated(result) == []


def test_high_risk_unknown_safeguard_still_requires_all_three_components() -> None:
    payload = _case("case_08_high_risk_audit_human_review")
    payload["security"]["must_human_review"] = "unknown"
    result = _build(payload)
    assessment = result.assessment.model_dump(mode="json")
    assert assessment["status"] == "ready"
    assert "unknown_high_risk_safeguards_confirmation" in _codes(
        assessment["required_confirmations"]
    )
    assert "fail_closed_on_unknown_high_risk_safeguards" in _hits(result)
    assert "require_high_risk_safeguards" in _hits(result)
    rec = result.recommendation.model_dump(mode="json")
    assert "unknown_high_risk_safeguards_confirmation" in _codes(rec["required_confirmations"])
    generated = _generated(result)
    assert generated
    for tier in generated:
        assert {"citation_service", "audit_log_service", "human_review_console"} <= _component_ids(tier)


# ---------------------------------------------------------------------------
# Realtime business systems keep the business tool component
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "query_types,needs",
    [(["static_doc_qa"], True), (["realtime_business_query"], True)],
)
def test_realtime_business_requirement_keeps_business_tool_component(
    query_types: list[str], needs: bool
) -> None:
    payload = _case("case_07_realtime_business_tools")
    payload["project"]["query_types"] = query_types
    payload["security"]["needs_realtime_business_systems"] = needs
    if needs is not True:
        payload["security"]["business_system_types"] = None

    result = _build(payload)
    assert "require_business_tool_for_realtime_order" in _hits(result)
    generated = _generated(result)
    assert generated
    for tier in generated:
        assert "business_api_tool" in _component_ids(tier)


def test_unknown_realtime_requirement_fails_closed_for_confirmation() -> None:
    payload = _case("case_07_realtime_business_tools")
    payload["project"]["query_types"] = ["static_doc_qa"]
    payload["security"]["needs_realtime_business_systems"] = "unknown"
    payload["security"]["business_system_types"] = None

    result = _build(payload)
    assessment = result.assessment.model_dump(mode="json")
    assert assessment["status"] == "ready"
    assert "unknown_realtime_integration_confirmation" in _codes(
        assessment["required_confirmations"]
    )
    assert "fail_closed_on_unknown_realtime_integration" in _hits(result)
    rec = result.recommendation.model_dump(mode="json")
    assert rec["confidence"] == "low"
    assert "unknown_realtime_integration_confirmation" in _codes(rec["required_confirmations"])


# ---------------------------------------------------------------------------
# Error risk, cost preference and soft scores cannot offset hard constraints
# ---------------------------------------------------------------------------
def _constraint_signature(payload: dict[str, Any]) -> tuple:
    result = _build(payload)
    rec = result.recommendation.model_dump(mode="json")
    assessment = result.assessment.model_dump(mode="json")
    return (
        assessment["status"],
        _codes(assessment["hard_conflicts"]),
        _hits(result),
        _codes(rec["required_confirmations"]),
        _all_component_ids(result),
        rec["status"],
    )


def test_error_risk_and_cost_preference_cannot_offset_hard_constraints() -> None:
    base = _case("case_08_high_risk_audit_human_review")
    changed = copy.deepcopy(base)
    changed["security"]["acceptable_error_risk"] = "high"
    changed["budget_preferences"]["preference_ranking"] = {
        "value_status": "known",
        "order": ["cost", "ops_simplicity", "latency", "quality"],
    }

    assert _constraint_signature(base) == _constraint_signature(changed)
    assert "require_high_risk_safeguards" in _hits(_build(changed))
    assert {"citation_service", "audit_log_service", "human_review_console"} <= _all_component_ids(
        _build(changed)
    )


def test_cost_preference_and_high_error_risk_cannot_break_egress_ban() -> None:
    payload = _case("case_01_low_risk_low_load_low_budget")
    for field in EGRESS_FIELDS:
        payload["security"][field] = False
    changed = copy.deepcopy(payload)
    changed["security"]["acceptable_error_risk"] = "high"
    changed["budget_preferences"]["preference_ranking"] = {
        "value_status": "known",
        "order": ["cost", "ops_simplicity", "latency", "quality"],
    }
    base_sig = _constraint_signature(payload)
    assert _constraint_signature(changed) == base_sig
    assert base_sig[0] == "blocked"
    assert "block_public_llm_for_private_data" in base_sig[2]
    assert base_sig[4] == set()


# ---------------------------------------------------------------------------
# Blocked input never yields a formal recommendation (API + store gate)
# ---------------------------------------------------------------------------
@pytest.fixture
def client(tmp_settings):
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


def _recommendation_rows(db_path) -> int:
    connection = sqlite3.connect(db_path)
    try:
        return int(connection.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0])
    finally:
        connection.close()


def test_blocked_profile_is_rejected_by_api_without_generating(
    client, tmp_settings
) -> None:
    payload = _safe_base()
    payload["trace_id"] = "privacy-blocked-e2e-001"
    payload["project"]["project_name"] = "SENSITIVE-BLOCKED-PROJECT-NAME"
    payload["security"]["retrieval_chunks_egress_allowed"] = False

    saved = client.post(PROFILES_PATH, json=payload)
    assert saved.status_code == 201, saved.text
    assert saved.json()["assessment"]["status"] == "blocked"
    assert "data_egress_public_api_conflict" in _codes(
        saved.json()["assessment"]["hard_conflicts"]
    )

    response = client.post(RECOMMENDATIONS_PATH, json={"trace_id": payload["trace_id"]})
    assert response.status_code == 409, response.text
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert error["code"] == "company_profile_blocked"
    assert set(error["details"]) == {"profile_trace_id", "hard_conflict_codes"}
    assert error["details"]["profile_trace_id"] == payload["trace_id"]
    assert "data_egress_public_api_conflict" in error["details"]["hard_conflict_codes"]
    assert "SENSITIVE-BLOCKED-PROJECT-NAME" not in response.text
    assert _recommendation_rows(tmp_settings.db_path) == 0

    with pytest.raises(ProfileBlockedError):
        load_profile_for_recommendation(tmp_settings.db_path, payload["trace_id"])


def test_unknown_boundary_branch_generates_only_confirmable_local_plan(
    client, tmp_settings
) -> None:
    """The unknown branch is conservative and never treated as allowed."""

    payload = _case("case_09_unknown_boundary_public_api")
    payload["trace_id"] = "privacy-unknown-branch-e2e-001"

    saved = client.post(PROFILES_PATH, json=payload)
    assert saved.status_code == 201, saved.text
    assessment = saved.json()["assessment"]
    assert assessment["status"] == "ready"
    assert "unknown_data_boundary_public_api_confirmation" in _codes(
        assessment["required_confirmations"]
    )

    response = client.post(RECOMMENDATIONS_PATH, json={"trace_id": payload["trace_id"]})
    assert response.status_code == 201, response.text
    rec = response.json()
    assert rec["status"] in {"recommended", "partial"}
    assert "unknown_data_boundary_public_api_confirmation" in _codes(
        rec["required_confirmations"]
    )
    assert rec["confidence"] == "low"
    for tier in rec["tiers"]:
        solution = tier.get("solution")
        if solution is None:
            continue
        ids = {c["component_id"] for c in solution["components"]}
        assert "public_llm_api" not in ids
        external = [
            c
            for c in solution["components"]
            if c["configuration"]["placement"] == "external_service"
        ]
        assert external == []
