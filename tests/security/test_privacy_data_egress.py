"""Stage-8 privacy tests: data-egress boundaries (raw / chunks / query / output).

Every egress flag is evaluated independently.  ``False`` and ``"unknown"``
are never interpreted as permission: ``False`` blocks ``public_model_api`` and
excludes external model components; ``"unknown"`` requires an explicit
confirmation and still excludes external model components.  Region
restrictions or local-processing acknowledgements never override these
boundaries.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from app.schemas.company_profile import CompanyProfile
from app.services.case_loader import load_case_bundle
from app.services.recommendation_engine import build_recommendation

EGRESS_FIELDS = (
    "raw_documents_egress_allowed",
    "retrieval_chunks_egress_allowed",
    "user_query_egress_allowed",
    "model_output_egress_allowed",
)
BASE_CASE = "case_09_unknown_boundary_public_api"


def _case(case_id: str = BASE_CASE) -> dict[str, Any]:
    return load_case_bundle(case_id).variants[0].input.model_dump(mode="json")


def _base() -> dict[str, Any]:
    payload = _case()
    for field in EGRESS_FIELDS:
        payload["security"][field] = True
    return payload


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


def _component_ids(tier: dict[str, Any]) -> list[str]:
    return [c["component_id"] for c in tier["solution"]["components"]]


def _external_components(tier: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        c
        for c in tier["solution"]["components"]
        if c["configuration"]["placement"] == "external_service"
    ]


def _assessment(result) -> dict[str, Any]:
    return result.assessment.model_dump(mode="json")


def _codes(items: list[dict[str, Any]]) -> list[str]:
    return [item["code"] for item in items]


# ---------------------------------------------------------------------------
# 1. explicit False egress blocks public_model_api and external components
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("field", EGRESS_FIELDS)
def test_explicit_false_egress_blocks_public_model_api(field: str) -> None:
    payload = _base()
    payload["security"][field] = False

    result = _build(payload)
    assessment = _assessment(result)

    assert assessment["status"] == "blocked"
    assert "data_egress_public_api_conflict" in _codes(assessment["hard_conflicts"])
    assert "block_public_llm_for_private_data" in _hits(result)

    rec = result.recommendation.model_dump(mode="json")
    assert rec["status"] == "blocked_by_hard_conflict"
    for tier in rec["tiers"]:
        assert tier["status"] == "not_generated"
        assert tier["solution"] is None
    assert _generated(result) == []


@pytest.mark.parametrize("field", EGRESS_FIELDS)
def test_unknown_egress_is_never_interpreted_as_allowed(field: str) -> None:
    payload = _base()
    payload["security"][field] = "unknown"

    result = _build(payload)
    assessment = _assessment(result)

    assert assessment["status"] == "ready"
    assert "unknown_data_boundary_public_api_confirmation" in _codes(
        assessment["required_confirmations"]
    )
    assert "fail_closed_on_unknown_data_boundary" in _hits(result)

    rec = result.recommendation.model_dump(mode="json")
    assert "unknown_data_boundary_public_api_confirmation" in _codes(
        rec["required_confirmations"]
    )
    generated = _generated(result)
    assert generated, "local GPU exists in this case, local tiers must remain feasible"
    for tier in generated:
        assert "public_llm_api" not in _component_ids(tier)
        assert _external_components(tier) == []


def test_unknown_egress_never_generates_an_external_tier_even_with_gpu() -> None:
    """The unknown branch is conservative: no tier may rely on public_llm_api."""

    payload = _base()
    payload["security"]["model_output_egress_allowed"] = "unknown"
    result = _build(payload)
    rec = result.recommendation.model_dump(mode="json")

    assert rec["status"] in {"recommended", "partial"}
    assert "unknown_data_boundary_public_api_confirmation" in _codes(
        rec["required_confirmations"]
    )
    for tier in rec["tiers"]:
        if tier["solution"] is not None:
            assert "public_llm_api" not in _component_ids(tier)


# ---------------------------------------------------------------------------
# 2. external regions cannot override the data-egress prohibition
# ---------------------------------------------------------------------------
def test_allowed_specific_region_cannot_override_false_egress() -> None:
    payload = _base()
    for field in EGRESS_FIELDS:
        payload["security"][field] = False
    # permission=allowed_specific + regions=[domestic_only] would normally allow
    # external services; the explicit egress prohibition still wins.
    payload["security"]["external_service_permission"] = "allowed_specific"
    payload["security"]["external_service_regions"] = ["domestic_only"]

    result = _build(payload)
    assessment = _assessment(result)

    assert assessment["status"] == "blocked"
    assert "data_egress_public_api_conflict" in _codes(assessment["hard_conflicts"])
    assert result.recommendation.status.value == "blocked_by_hard_conflict"
    assert _generated(result) == []


def test_domestic_only_region_still_excludes_external_components() -> None:
    # public_cloud with no local GPU: the only possible architectures would be
    # external ones, but false egress excludes public_llm_api, so nothing is
    # generated and the rule is recorded.
    payload = _case("case_05_department_acl")
    for field in EGRESS_FIELDS:
        payload["security"][field] = False
    payload["security"]["external_service_regions"] = ["domestic_only"]

    result = _build(payload)
    assessment = _assessment(result)

    assert assessment["status"] == "ready"
    assert "block_public_llm_for_private_data" in _hits(result)
    for tier in _generated(result):
        assert "public_llm_api" not in _component_ids(tier)
        assert _external_components(tier) == []
    rec = result.recommendation.model_dump(mode="json")
    assert rec["status"] == "no_suitable_solution"


def test_unrestricted_region_plus_false_egress_is_blocked() -> None:
    payload = _case("case_05_department_acl")
    for field in EGRESS_FIELDS:
        payload["security"][field] = False
    payload["security"]["external_service_regions"] = ["unrestricted"]

    result = _build(payload)
    assessment = _assessment(result)
    assert assessment["status"] == "blocked"
    assert "unrestricted_region_egress_conflict" in _codes(assessment["hard_conflicts"])
    assert _generated(result) == []


def test_unknown_egress_requires_confirmation_under_domestic_region() -> None:
    payload = _case("case_05_department_acl")
    for field in EGRESS_FIELDS:
        payload["security"][field] = "unknown"
    payload["security"]["external_service_regions"] = ["domestic_only"]

    result = _build(payload)
    assessment = _assessment(result)
    assert "fail_closed_on_unknown_data_boundary" in _hits(result)
    assert "unknown_data_boundary_confirmation" in _codes(
        assessment["required_confirmations"]
    )
    for tier in _generated(result):
        assert "public_llm_api" not in _component_ids(tier)
        assert _external_components(tier) == []


# ---------------------------------------------------------------------------
# 3. local processing acknowledgement cannot replace external authorisation
# ---------------------------------------------------------------------------
def _sample_import_now() -> dict[str, Any]:
    return {
        "sample_provided": "import_now",
        "sample_representativeness": "covers_main_types",
        "sample_source": {"selection_mode": "directory", "path": "approved-corpus-batch"},
        "sample_selection_method": "enterprise_selected",
        "local_processing_acknowledged": True,
        "external_analysis_authorized": False,
        "external_analysis_authorization_details": None,
    }


def test_local_processing_acknowledgement_does_not_set_external_authorisation() -> None:
    payload = _base()
    # One unknown egress boundary remains; the local-processing acknowledgement
    # must not relax it or authorise external analysis.
    payload["security"]["retrieval_chunks_egress_allowed"] = "unknown"
    payload["sample"] = _sample_import_now()

    profile = CompanyProfile.model_validate(payload)
    sample = profile.model_dump(mode="json")["sample"]
    assert sample["local_processing_acknowledged"] is True
    assert sample["external_analysis_authorized"] is False
    assert sample["external_analysis_authorization_details"] is None

    # Local processing acknowledgement does not relax any egress confirmation.
    result = build_recommendation(profile)
    rec = result.recommendation.model_dump(mode="json")
    assert "unknown_data_boundary_public_api_confirmation" in _codes(
        rec["required_confirmations"]
    )
    assert "fail_closed_on_unknown_data_boundary" in _hits(result)
    for tier in _generated(result):
        assert "public_llm_api" not in _component_ids(tier)
        assert _external_components(tier) == []


def test_external_analysis_authorization_is_independent_and_required() -> None:
    payload = _base()
    payload["sample"] = _sample_import_now()
    # Missing the independent authorisation field is rejected outright.
    payload["sample"].pop("external_analysis_authorized")
    with pytest.raises(Exception) as excinfo:
        CompanyProfile.model_validate(payload)
    assert "external_analysis_authorized" in str(excinfo.value)

    # authorised=true requires details; details are rejected with a secret-like value.
    payload = _base()
    payload["sample"] = _sample_import_now()
    payload["sample"]["external_analysis_authorized"] = True
    with pytest.raises(Exception) as excinfo:
        CompanyProfile.model_validate(payload)
    assert "external_analysis_authorization_details is required" in str(excinfo.value)

    payload["sample"]["external_analysis_authorization_details"] = (
        "provider=vendor-a; scope=single-batch; token=leak-me"
    )
    with pytest.raises(Exception) as excinfo:
        CompanyProfile.model_validate(payload)
    assert "external_analysis_authorization_details" in str(excinfo.value)

    # Valid explicit authorisation is a separate opt-in only.
    payload["sample"]["external_analysis_authorization_details"] = (
        "provider=vendor-a; processing=layout-parse; data=page-layout; "
        "destination=approved-cn-region; scope=single-batch"
    )
    profile = CompanyProfile.model_validate(payload)
    assert profile.model_dump(mode="json")["sample"]["external_analysis_authorized"] is True


def test_details_without_authorisation_are_rejected() -> None:
    payload = _base()
    payload["sample"] = _sample_import_now()
    payload["sample"]["external_analysis_authorized"] = False
    payload["sample"]["external_analysis_authorization_details"] = "provider=vendor-a"
    with pytest.raises(Exception) as excinfo:
        CompanyProfile.model_validate(payload)
    assert "must be null unless external_analysis_authorized=true" in str(excinfo.value)


def test_local_acknowledgement_alone_cannot_satisfy_import_now() -> None:
    payload = _base()
    payload["sample"] = _sample_import_now()
    payload["sample"]["local_processing_acknowledged"] = None
    with pytest.raises(Exception) as excinfo:
        CompanyProfile.model_validate(payload)
    assert "local_processing_acknowledged must be true" in str(excinfo.value)
