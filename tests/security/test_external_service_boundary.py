"""Stage-8 privacy tests: external-service authorization boundaries.

Actual architectural catalog audit: the only components placed on
``external_service`` are the model-facing ones (``public_llm_api`` and the
lightweight template's ``embedding_model``).  There is no external OCR
component and monitoring is never placed on an external service, so the
existing gates for external services cover the only components that can leave
the boundary.  The authorization flag (``external_service_permission``,
``external_service_regions``) gates those components; ``not_allowed`` blocks
external modes and unknown permission fails closed.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.schemas.company_profile import CompanyProfile
from app.services.case_loader import load_case_bundle
from app.services.recommendation_engine import build_recommendation, default_architectures

EGRESS_FIELDS = (
    "raw_documents_egress_allowed",
    "retrieval_chunks_egress_allowed",
    "user_query_egress_allowed",
    "model_output_egress_allowed",
)
MODEL_FACING_EXTERNAL_COMPONENTS = {"public_llm_api", "embedding_model"}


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


def _components(tier: dict[str, Any]) -> list[dict[str, Any]]:
    return tier["solution"]["components"]


def _external_components(tier: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        c for c in _components(tier) if c["configuration"]["placement"] == "external_service"
    ]


def _component_ids(tier: dict[str, Any]) -> list[str]:
    return [c["component_id"] for c in _components(tier)]


def _codes(items: list[dict[str, Any]]) -> list[str]:
    return [item["code"] for item in items]


# ---------------------------------------------------------------------------
# Catalog audit: which components actually exist and which can be external
# ---------------------------------------------------------------------------
def test_architecture_catalog_external_components_are_model_services_only() -> None:
    catalog = default_architectures().model_dump(mode="json")
    templates = catalog["templates"]
    assert {t["id"] for t in templates} == {
        "lightweight_api",
        "private_single_node",
        "hybrid",
        "distributed",
    }

    for template in templates:
        components = template["components"]
        ids = {c["id"] for c in components}
        # document parsing and monitoring exist in every template.
        assert "document_parser" in ids
        assert "monitoring" in ids

        external = {
            c["id"] for c in components if c["placement"] == "external_service"
        }
        assert external <= MODEL_FACING_EXTERNAL_COMPONENTS, (
            f"{template['id']} has unexpected external components: {external}"
        )

        # No OCR component exists in any template (local parsing only).
        assert not any("ocr" in c["id"].lower() for c in components)
        assert not any("ocr" in c["role"].lower() for c in components)

        # Document parsing is always local / private, never external.
        parser = next(c for c in components if c["id"] == "document_parser")
        assert parser["placement"] in {"local", "local_or_private"}

        # Monitoring is never an external service.
        monitoring = next(c for c in components if c["id"] == "monitoring")
        assert monitoring["placement"] != "external_service"

    by_id = {t["id"]: t for t in templates}
    # Only the lightweight template places embedding externally; hybrid/private/
    # distributed keep embedding local or on private nodes.
    lightweight_external = {
        c["id"] for c in by_id["lightweight_api"]["components"] if c["placement"] == "external_service"
    }
    assert lightweight_external == {"embedding_model", "public_llm_api"}
    for tid in ("private_single_node", "hybrid", "distributed"):
        external = {
            c["id"] for c in by_id[tid]["components"] if c["placement"] == "external_service"
        }
        assert external <= {"public_llm_api"}
    assert {
        c["id"] for c in by_id["hybrid"]["components"] if c["placement"] == "external_service"
    } == {"public_llm_api"}

    # external_service_permission values are limited to the documented enum.
    assert set(
        CompanyProfile.model_json_schema()["$defs"]["ExternalServicePermission"]["enum"]
    ) == {"allowed_specific", "not_allowed", "unknown"}


def test_external_service_permission_not_allowed_blocks_external_modes() -> None:
    payload = _case("case_01_low_risk_low_load_low_budget")
    payload["security"]["external_service_permission"] = "not_allowed"
    payload["security"]["external_service_regions"] = None

    result = _build(payload)
    assessment = result.assessment.model_dump(mode="json")
    assert assessment["status"] == "blocked"
    assert "external_service_not_allowed_conflict" in _codes(assessment["hard_conflicts"])
    assert "block_external_services_when_not_allowed" in _hits(result)

    rec = result.recommendation.model_dump(mode="json")
    assert rec["status"] == "blocked_by_hard_conflict"
    assert _generated(result) == []
    for tier in rec["tiers"]:
        assert tier["solution"] is None


def test_not_allowed_excludes_external_components_without_blocking_local_modes() -> None:
    payload = _case("case_09_unknown_boundary_public_api")
    for field in EGRESS_FIELDS:
        payload["security"][field] = True
    payload["security"]["external_service_permission"] = "not_allowed"
    payload["security"]["external_service_regions"] = None
    payload["deployment"]["deployment_mode"] = "enterprise_local"

    result = _build(payload)
    assessment = result.assessment.model_dump(mode="json")
    assert assessment["status"] == "ready"
    assert "block_external_services_when_not_allowed" in _hits(result)

    generated = _generated(result)
    assert generated
    for tier in generated:
        assert "public_llm_api" not in _component_ids(tier)
        assert _external_components(tier) == []

    excluded_ids = {
        option["candidate"]["candidate_id"]
        for option in result.recommendation.model_dump(mode="json")["excluded_options"]
    }
    assert {"lightweight_api", "hybrid"} <= excluded_ids


def test_unknown_external_permission_fails_closed_for_model_components() -> None:
    payload = _case("case_09_unknown_boundary_public_api")
    for field in EGRESS_FIELDS:
        payload["security"][field] = True
    payload["security"]["external_service_permission"] = "unknown"
    payload["security"]["external_service_regions"] = None

    result = _build(payload)
    assessment = result.assessment.model_dump(mode="json")
    assert assessment["status"] == "ready"
    assert "unknown_external_service_confirmation" in _codes(
        assessment["required_confirmations"]
    )
    assert "fail_closed_on_unknown_external_service_permission" in _hits(result)

    rec = result.recommendation.model_dump(mode="json")
    assert "unknown_external_service_confirmation" in _codes(rec["required_confirmations"])
    assert rec["confidence"] == "low"
    for tier in _generated(result):
        assert "public_llm_api" not in _component_ids(tier)
        assert _external_components(tier) == []


def test_authorized_region_only_allows_external_model_components() -> None:
    payload = _case("case_09_unknown_boundary_public_api")
    for field in EGRESS_FIELDS:
        payload["security"][field] = True
    payload["security"]["external_service_permission"] = "allowed_specific"
    payload["security"]["external_service_regions"] = ["domestic_only"]

    result = _build(payload)
    assessment = result.assessment.model_dump(mode="json")
    assert assessment["status"] == "ready"
    assert assessment["required_confirmations"] == []
    generated = _generated(result)
    assert generated
    assert any(
        "public_llm_api" in _component_ids(tier) for tier in generated
    ), "explicitly authorised egress may use the external model API"
    for tier in generated:
        external_ids = {c["component_id"] for c in _external_components(tier)}
        assert external_ids <= MODEL_FACING_EXTERNAL_COMPONENTS


def test_external_permission_and_region_consistency_is_enforced() -> None:
    payload = _case("case_01_low_risk_low_load_low_budget")
    payload["security"]["external_service_permission"] = "allowed_specific"
    payload["security"]["external_service_regions"] = None
    with pytest.raises(Exception) as excinfo:
        CompanyProfile.model_validate(payload)
    assert "external_service_regions" in str(excinfo.value)

    payload = _case("case_01_low_risk_low_load_low_budget")
    payload["security"]["external_service_permission"] = "not_allowed"
    payload["security"]["external_service_regions"] = ["domestic_only"]
    with pytest.raises(Exception) as excinfo:
        CompanyProfile.model_validate(payload)
    assert "external_service_regions" in str(excinfo.value)

    payload = _case("case_01_low_risk_low_load_low_budget")
    payload["security"]["external_service_permission"] = "unknown"
    payload["security"]["external_service_regions"] = ["domestic_only"]
    with pytest.raises(Exception) as excinfo:
        CompanyProfile.model_validate(payload)
    assert "external_service_regions" in str(excinfo.value)
