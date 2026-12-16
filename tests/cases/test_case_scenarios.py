"""Scenario-semantics tests for the 10 standard cases (11 variants, T6).

The case library must not merely be schema-valid: each of the ten task
scenarios has to be encoded with the right input facts and the right
declarative criteria, so that a future recommendation engine can be judged
against it deterministically.  These tests inspect the inputs and the
hard/soft assertions *as data* (no recommendation engine is implemented or
called) and pin every scenario requirement from the task description.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.schemas.cases import CaseBundle
from app.schemas.company_profile import CompanyProfile, ShareRatioRange
from app.schemas.input_validation import assess_company_profile
from app.services.case_loader import load_case_bundles
from app.services.catalog_loader import capability_ids

from tests.cases.helpers import (
    ALL_CASE_IDS,
    CASE_01,
    CASE_02,
    CASE_03,
    CASE_04,
    CASE_05,
    CASE_06,
    CASE_07,
    CASE_08,
    CASE_09,
    CASE_10,
)

DEFAULT = "default"
EGRESS_FIELDS = (
    "raw_documents_egress_allowed",
    "retrieval_chunks_egress_allowed",
    "user_query_egress_allowed",
    "model_output_egress_allowed",
)


@pytest.fixture(scope="module")
def bundles() -> dict[str, CaseBundle]:
    return {bundle.case_id: bundle for bundle in load_case_bundles()}


def _default(bundles: dict[str, CaseBundle], case_id: str):
    return bundles[case_id].variant(DEFAULT)


def _weights(soft: Any) -> dict[str, float]:
    return {weight.dimension.value: weight.weight for weight in soft.dimension_weights}


def _trigger_ids(hard: Any) -> set[str]:
    return {trigger.rule_id for trigger in hard.required_rule_triggers}


def _assess(bundles: dict[str, CaseBundle], case_id: str, variant_id: str = DEFAULT):
    variant = bundles[case_id].variant(variant_id)
    assert isinstance(variant.input, CompanyProfile)
    return assess_company_profile(variant.input)


# ---------------------------------------------------------------------------
# Cross-cutting facts
# ---------------------------------------------------------------------------


def test_all_scenario_inputs_are_assessment_ready(bundles: dict[str, CaseBundle]) -> None:
    """No case input is a hard conflict; unknown boundaries go to confirmations."""

    for bundle in bundles.values():
        for variant in bundle.variants:
            assessment = assess_company_profile(variant.input)
            assert assessment.status == "ready", (
                f"{bundle.case_id}/{variant.variant_id} unexpectedly has hard conflicts: "
                f"{[issue.code for issue in assessment.hard_conflicts]}"
            )
            assert assessment.hard_conflicts == []


def test_case_09_is_the_only_case_with_security_unknown_driven_confirmation(
    bundles: dict[str, CaseBundle],
) -> None:
    confirmations = {
        bundle.case_id: {
            variant.variant_id: {
                issue.code for issue in assess_company_profile(variant.input).required_confirmations
            }
            for variant in bundle.variants
        }
        for bundle in bundles.values()
    }
    assert confirmations[CASE_09][DEFAULT] == {
        "unknown_data_boundary_public_api_confirmation"
    }
    assert confirmations[CASE_10]["severe_missing_information"] == {
        "unknown_realtime_integration_confirmation",
        "unknown_budget_boundary_confirmation",
    }
    for case_id in (CASE_01, CASE_02, CASE_03, CASE_04, CASE_05, CASE_06, CASE_07, CASE_08):
        assert confirmations[case_id][DEFAULT] == set(), case_id
    assert confirmations[CASE_10]["hard_budget_no_candidate"] == set()


def test_ocr_is_not_a_declared_architecture_capability() -> None:
    """The vocabulary must not let a case fabricate an OCR capability."""

    assert "ocr" not in set(capability_ids())
    assert not any("ocr" in capability for capability in capability_ids())


# ---------------------------------------------------------------------------
# Case 01: low risk, low load, low budget
# ---------------------------------------------------------------------------


def test_case_01_low_risk_low_load_low_budget(bundles: dict[str, CaseBundle]) -> None:
    variant = _default(bundles, CASE_01)
    profile = variant.input
    hard = variant.hard_assertions
    soft = variant.soft_preferences

    # Input: explicit safe values, low load, low budget, low sensitivity.
    assert all(getattr(profile.security, name) is True for name in EGRESS_FIELDS)
    assert profile.security.external_service_permission.value == "allowed_specific"
    assert profile.security.data_sensitivity.value == "public"
    assert profile.workload.daily_active_users.preset == "1_to_10"
    assert profile.workload.questions_per_user_per_day.preset == "1_to_5"
    assert profile.budget_preferences.one_time_budget.preset == "lt_50k"
    assert profile.budget_preferences.monthly_budget.preset == "lt_5k"

    # A feasible answer is required (never "no suitable solution").
    allowed = {status.value for status in hard.allowed_statuses}
    assert allowed <= {"recommended", "partial"}
    assert "no_suitable_solution" not in allowed
    assert "blocked_by_hard_conflict" not in allowed
    assert "recommended" in allowed

    # Lightweight API is the required/hinted direction.
    assert any(
        {arch.value for arch in group} == {"lightweight_api"}
        for group in hard.required_architecture_any_of
    )
    assert "external_model_api" in {cap.value for cap in hard.required_capabilities}
    assert "public_llm_api" in {comp.value for comp in hard.required_components}
    assert {arch.value for arch in hard.forbidden_architectures} == {
        "private_single_node",
        "distributed",
    }
    # No blocking rule may fire.
    assert _trigger_ids(hard) == set()
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
        "fail_closed_on_unknown_data_boundary",
        "fail_closed_on_unknown_external_service_permission",
        "exclude_local_inference_without_gpu",
    } <= set(hard.forbidden_rule_ids)

    # Soft preference: cost and ops simplicity dominate, lightweight first.
    assert soft is not None and variant.soft_preferences_absent_reason is None
    weights = _weights(soft)
    assert weights["cost"] == max(weights.values())
    assert weights["ops_simplicity"] >= 0.3
    assert [arch.value for arch in soft.preferred_architecture_order] == ["lightweight_api"]
    assert [tier.value for tier in soft.preferred_tier_order] == [
        "economic",
        "balanced",
        "high_quality",
    ]


# ---------------------------------------------------------------------------
# Case 02: no egress and no GPU
# ---------------------------------------------------------------------------


def test_case_02_no_egress_no_gpu(bundles: dict[str, CaseBundle]) -> None:
    variant = _default(bundles, CASE_02)
    profile = variant.input
    hard = variant.hard_assertions

    # Input: all four egress flags false, external services disallowed, no GPU.
    assert all(getattr(profile.security, name) is False for name in EGRESS_FIELDS)
    assert profile.security.external_service_permission.value == "not_allowed"
    servers = profile.deployment.servers
    assert servers and len(servers) >= 1
    assert all(server.gpu is not None and server.gpu.mode.value == "none" for server in servers)
    assert profile.deployment.device_path.value == "existing"

    # Expectation: no suitable solution / blocked by hard conflict.
    allowed = {status.value for status in hard.allowed_statuses}
    assert allowed <= {"no_suitable_solution", "blocked_by_hard_conflict"}
    assert "no_suitable_solution" in allowed
    assert "recommended" not in allowed and "partial" not in allowed

    # Every architecture and both GPU/no-GPU generation components are forbidden.
    assert {arch.value for arch in hard.forbidden_architectures} == {
        "lightweight_api",
        "private_single_node",
        "hybrid",
        "distributed",
    }
    assert {"public_llm_api", "local_llm_inference"} == {
        comp.value for comp in hard.forbidden_components
    }

    # Rules traceable to the exclusions.
    triggers = _trigger_ids(hard)
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
        "exclude_local_inference_without_gpu",
    } <= triggers
    assert {
        "forbidden_egress",
        "external_service_not_allowed",
        "gpu_unavailable",
    } <= {reason.value for reason in hard.required_exclusion_reason_codes}
    assert hard.require_unlock_conditions is True

    # No meaningful ordering for a certain no-solution case.
    assert variant.soft_preferences is None
    assert variant.soft_preferences_absent_reason
    assert len(variant.soft_preferences_absent_reason) >= 10


# ---------------------------------------------------------------------------
# Case 03: single-GPU private deployment
# ---------------------------------------------------------------------------


def test_case_03_single_gpu_private(bundles: dict[str, CaseBundle]) -> None:
    variant = _default(bundles, CASE_03)
    profile = variant.input
    hard = variant.hard_assertions
    soft = variant.soft_preferences

    # Input: egress forbidden, existing server with a GPU already installed.
    assert all(getattr(profile.security, name) is False for name in EGRESS_FIELDS)
    assert profile.security.external_service_permission.value == "not_allowed"
    servers = profile.deployment.servers
    assert servers and any(
        server.gpu is not None and server.gpu.mode.value in {"catalog", "custom"}
        for server in servers
    )
    assert profile.deployment.device_path.value == "existing"

    # Feasible private all-in-one recommendation required.
    allowed = {status.value for status in hard.allowed_statuses}
    assert allowed <= {"recommended", "partial"}
    assert "recommended" in allowed
    assert {arch.value for arch in hard.forbidden_architectures} == {"lightweight_api", "hybrid"}
    assert "public_llm_api" in {comp.value for comp in hard.forbidden_components}
    assert any(
        {arch.value for arch in group} == {"private_single_node"}
        for group in hard.required_architecture_any_of
    )
    capabilities = {cap.value for cap in hard.required_capabilities}
    assert {"local_generation_inference", "acl_prefilter", "citation", "audit"} <= capabilities
    components = {comp.value for comp in hard.required_components}
    assert {
        "local_llm_inference",
        "acl_policy_service",
        "citation_service",
        "audit_log_service",
    } <= components

    triggers = _trigger_ids(hard)
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
        "require_acl_prefilter",
        "require_citation_when_requested",
        "require_audit_when_requested",
    } <= triggers
    assert "exclude_local_inference_without_gpu" not in triggers
    assert "exclude_local_inference_without_gpu" in set(hard.forbidden_rule_ids)
    assert {"forbidden_egress", "external_service_not_allowed"} <= {
        reason.value for reason in hard.required_exclusion_reason_codes
    }

    # Soft preference: stability/ops or quality, with valid rationale.
    assert soft is not None
    assert soft.rationale.strip()
    assert [arch.value for arch in soft.preferred_architecture_order] == ["private_single_node"]
    weights = _weights(soft)
    assert weights["quality"] == max(weights.values())
    assert sum(weights.values()) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# Case 04: scanned documents
# ---------------------------------------------------------------------------


def test_case_04_scanned_documents(bundles: dict[str, CaseBundle]) -> None:
    variant = _default(bundles, CASE_04)
    profile = variant.input
    hard = variant.hard_assertions

    scan_ratio = profile.documents.scan_ratio
    assert isinstance(scan_ratio, ShareRatioRange)
    assert scan_ratio.value_status.value == "known"
    assert scan_ratio.preset == "most"  # > 80% scanned
    assert profile.documents.table_ratio is not None
    assert profile.documents.table_ratio.preset == "many"  # complex layout
    assert "image_scan" in {fmt.value for fmt in profile.documents.file_formats}

    # OCR/scan-quality risk must be surfaced and missing information requested.
    assert "ocr_quality" in {risk.value for risk in hard.required_risk_codes}
    assert "missing_information" in {risk.value for risk in hard.required_risk_codes}
    assert hard.require_missing_information is True

    # No fabricated OCR capability/component may be required.
    assert not any("ocr" in cap.value for cap in hard.required_capabilities)
    assert not any("ocr" in comp.value for comp in hard.required_components)
    # Egress forbidden: external architectures/public API excluded.
    assert "public_llm_api" in {comp.value for comp in hard.forbidden_components}
    assert {arch.value for arch in hard.forbidden_architectures} == {"lightweight_api", "hybrid"}

    triggers = _trigger_ids(hard)
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
        "require_acl_prefilter",
        "require_citation_when_requested",
        "require_audit_when_requested",
    } <= triggers


# ---------------------------------------------------------------------------
# Case 05: department-level ACL
# ---------------------------------------------------------------------------


def test_case_05_department_acl(bundles: dict[str, CaseBundle]) -> None:
    variant = _default(bundles, CASE_05)
    profile = variant.input
    hard = variant.hard_assertions

    assert profile.security.acl_granularity.value == "department"
    assert profile.security.must_acl_prefilter is True

    assert "acl_prefilter" in {cap.value for cap in hard.required_capabilities}
    assert "acl_policy_service" in {comp.value for comp in hard.required_components}
    assert "citation" in {cap.value for cap in hard.required_capabilities}
    assert "audit" in {cap.value for cap in hard.required_capabilities}
    assert "require_acl_prefilter" in _trigger_ids(hard)
    assert "require_citation_when_requested" in _trigger_ids(hard)
    assert "require_audit_when_requested" in _trigger_ids(hard)

    # No blocking rule applies for this input.
    forbidden = set(hard.forbidden_rule_ids)
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
        "fail_closed_on_unknown_data_boundary",
        "exclude_local_inference_without_gpu",
    } <= forbidden

    assert variant.soft_preferences is not None
    soft = variant.soft_preferences
    assert [arch.value for arch in soft.preferred_architecture_order][0] == "lightweight_api"
    weights = _weights(soft)
    assert set(weights) == {"quality", "cost", "latency", "ops_simplicity"}
    assert weights["quality"] == max(weights.values())


# ---------------------------------------------------------------------------
# Case 06: high-concurrency customer service
# ---------------------------------------------------------------------------


def test_case_06_high_concurrency_service(bundles: dict[str, CaseBundle]) -> None:
    variant = _default(bundles, CASE_06)
    profile = variant.input
    hard = variant.hard_assertions
    soft = variant.soft_preferences

    # Input: high DAU, high per-user volume, peak, latency sensitivity.
    assert profile.workload.daily_active_users.preset == "1001_to_10000"
    assert profile.workload.questions_per_user_per_day.preset == "21_to_50"
    assert profile.workload.request_concentration.value == "high"
    assert profile.workload.main_usage_periods.value == "clear_peak"
    assert profile.workload.peak_hours is not None
    assert profile.workload.acceptable_wait_time.preset == "2_to_5s"
    assert profile.project.main_scenarios[0].value == "customer_service_assist"

    # Distributed architecture with horizontal scaling required; single-node excluded.
    assert {arch.value for arch in hard.forbidden_architectures} == {
        "lightweight_api",
        "hybrid",
        "private_single_node",
    }
    assert any(
        {arch.value for arch in group} == {"distributed"}
        for group in hard.required_architecture_any_of
    )
    capabilities = {cap.value for cap in hard.required_capabilities}
    assert {"horizontal_scaling", "independent_component_scaling"} <= capabilities
    assert "local_llm_inference" in {comp.value for comp in hard.required_components}

    triggers = _trigger_ids(hard)
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
        "require_audit_when_requested",
    } <= triggers
    assert "exclude_local_inference_without_gpu" in set(hard.forbidden_rule_ids)
    assert "require_acl_prefilter" in set(hard.forbidden_rule_ids)

    assert soft is not None
    weights = _weights(soft)
    assert weights["latency"] == max(weights.values())
    assert [arch.value for arch in soft.preferred_architecture_order] == ["distributed"]


# ---------------------------------------------------------------------------
# Case 07: real-time business tools
# ---------------------------------------------------------------------------


def test_case_07_realtime_business_tools(bundles: dict[str, CaseBundle]) -> None:
    variant = _default(bundles, CASE_07)
    profile = variant.input
    hard = variant.hard_assertions

    assert "realtime_business_query" in {q.value for q in profile.project.query_types}
    assert profile.security.needs_realtime_business_systems is True
    business_types = profile.security.business_system_types
    assert business_types is not None
    assert {"order", "inventory"} <= {item.value for item in business_types}

    assert "business_tool_integration" in {cap.value for cap in hard.required_capabilities}
    assert "business_api_tool" in {comp.value for comp in hard.required_components}
    triggers = _trigger_ids(hard)
    assert "require_business_tool_for_realtime_order" in triggers
    assert triggers == {"require_business_tool_for_realtime_order"}
    assert "fail_closed_on_unknown_realtime_integration" in set(hard.forbidden_rule_ids)

    # Egress is allowed for this case, so blocking rules must not fire.
    forbidden = set(hard.forbidden_rule_ids)
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
        "exclude_local_inference_without_gpu",
    } <= forbidden

    assert variant.soft_preferences is not None
    weights = _weights(variant.soft_preferences)
    assert weights["latency"] == max(weights.values())


# ---------------------------------------------------------------------------
# Case 08: high-risk decision support with audit and human review
# ---------------------------------------------------------------------------


def test_case_08_high_risk_audit_human_review(bundles: dict[str, CaseBundle]) -> None:
    variant = _default(bundles, CASE_08)
    profile = variant.input
    hard = variant.hard_assertions
    soft = variant.soft_preferences

    assert "high_risk_decision_support" in {q.value for q in profile.project.query_types}
    assert profile.security.must_provide_citation is True
    assert profile.security.must_retain_audit is True
    assert profile.security.must_human_review is True

    capabilities = {cap.value for cap in hard.required_capabilities}
    assert {"citation", "audit", "human_review", "acl_prefilter"} <= capabilities
    components = {comp.value for comp in hard.required_components}
    assert {
        "citation_service",
        "audit_log_service",
        "human_review_console",
        "acl_policy_service",
    } <= components

    triggers = _trigger_ids(hard)
    assert "require_high_risk_safeguards" in triggers
    assert "require_human_review_when_requested" in triggers
    assert "require_audit_when_requested" in triggers
    assert "require_citation_when_requested" in triggers
    assert "require_acl_prefilter" in triggers

    risks = {risk.value for risk in hard.required_risk_codes}
    assert {"human_review_required", "audit_required"} <= risks

    # Egress forbidden: external/public options must be excluded.
    assert "public_llm_api" in {comp.value for comp in hard.forbidden_components}
    assert {arch.value for arch in hard.forbidden_architectures} == {"lightweight_api", "hybrid"}
    assert any(
        {arch.value for arch in group} == {"private_single_node", "distributed"}
        for group in hard.required_architecture_any_of
    )

    # Soft preference: quality/verifiability first.
    assert soft is not None
    weights = _weights(soft)
    assert weights["quality"] == max(weights.values())
    assert [tier.value for tier in soft.preferred_tier_order][0] == "high_quality"
    assert soft.preferred_architecture_order


# ---------------------------------------------------------------------------
# Case 09: unknown data boundary with public API requested
# ---------------------------------------------------------------------------


def test_case_09_unknown_boundary_public_api(bundles: dict[str, CaseBundle]) -> None:
    variant = _default(bundles, CASE_09)
    profile = variant.input
    hard = variant.hard_assertions
    soft = variant.soft_preferences

    egress_values = [getattr(profile.security, name) for name in EGRESS_FIELDS]
    assert egress_values.count("unknown") >= 1
    assert any(value is True for value in egress_values)
    assert profile.deployment.deployment_mode.value == "public_model_api"
    servers = profile.deployment.servers
    assert servers and any(
        server.gpu is not None and server.gpu.mode.value in {"catalog", "custom"}
        for server in servers
    )
    assert profile.deployment.device_path.value == "existing"

    # Not a hard conflict: local fallback is possible; public API is forbidden.
    assessment = assess_company_profile(profile)
    assert assessment.status == "ready"
    assert "unknown_data_boundary_public_api_confirmation" in {
        issue.code for issue in assessment.required_confirmations
    }

    allowed = {status.value for status in hard.allowed_statuses}
    assert "blocked_by_hard_conflict" not in allowed
    assert allowed <= {"recommended", "partial", "no_suitable_solution"}
    assert "partial" in allowed  # local candidate or no-solution are both allowed
    assert "public_llm_api" in {comp.value for comp in hard.forbidden_components}
    assert "lightweight_api" in {arch.value for arch in hard.forbidden_architectures}

    triggers = _trigger_ids(hard)
    assert "fail_closed_on_unknown_data_boundary" in triggers
    assert "require_acl_prefilter" in triggers
    assert "require_citation_when_requested" in triggers
    assert "require_audit_when_requested" in triggers
    # A single unknown is not a proven prohibition: the "false" rules must not fire.
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
        "exclude_local_inference_without_gpu",
    } <= set(hard.forbidden_rule_ids)

    assert "unknown_data_boundary_public_api_confirmation" in set(
        hard.required_confirmation_codes
    )
    assert "data_boundary_unknown" in {risk.value for risk in hard.required_risk_codes}
    assert "data_boundary_unknown" in {
        reason.value for reason in hard.required_exclusion_reason_codes
    }
    assert soft is not None
    assert soft.rationale.strip()
    assert soft.preferred_architecture_order


# ---------------------------------------------------------------------------
# Case 10 variant 1: hard budget with no candidate
# ---------------------------------------------------------------------------


def test_case_10_hard_budget_no_candidate(bundles: dict[str, CaseBundle]) -> None:
    variant = bundles[CASE_10].variant("hard_budget_no_candidate")
    profile = variant.input
    hard = variant.hard_assertions

    # Input: hard budget cap, zero budget, purchase path, no existing hardware.
    assert profile.budget_preferences.budget_is_hard_cap is True
    assert profile.budget_preferences.one_time_budget.value_status.value == "known"
    assert profile.budget_preferences.one_time_budget.upper == 0
    assert profile.budget_preferences.monthly_budget.value_status.value == "known"
    assert profile.budget_preferences.monthly_budget.upper == 0
    assert profile.deployment.device_path.value == "purchase_by_budget"
    assert not profile.deployment.servers
    assert profile.deployment.deployment_mode.value == "enterprise_local"

    allowed = {status.value for status in hard.allowed_statuses}
    assert allowed <= {"no_suitable_solution", "blocked_by_hard_conflict"}
    assert "recommended" not in allowed and "partial" not in allowed
    assert {arch.value for arch in hard.forbidden_architectures} == {
        "lightweight_api",
        "private_single_node",
        "hybrid",
        "distributed",
    }
    assert {"public_llm_api", "local_llm_inference"} <= {
        comp.value for comp in hard.forbidden_components
    }

    triggers = _trigger_ids(hard)
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
    } <= triggers
    assert {"budget_exceeded", "forbidden_egress", "external_service_not_allowed"} <= {
        reason.value for reason in hard.required_exclusion_reason_codes
    }
    assert hard.require_unlock_conditions is True
    # The budget hard cap is known true, so its confirmation rule must not fire.
    assert "require_budget_hard_cap_confirmation" in set(hard.forbidden_rule_ids)

    # No meaningful ranking: no-solution, with the tolerance structure retained.
    assert variant.soft_preferences is None
    assert variant.soft_preferences_absent_reason
    assert len(variant.soft_preferences_absent_reason) >= 10
    assert variant.numeric_tolerance.rules


# ---------------------------------------------------------------------------
# Case 10 variant 2: severe missing information
# ---------------------------------------------------------------------------


def test_case_10_severe_missing_information(bundles: dict[str, CaseBundle]) -> None:
    variant = bundles[CASE_10].variant("severe_missing_information")
    profile = variant.input
    hard = variant.hard_assertions
    soft = variant.soft_preferences

    # Input: mostly unknown; no security field is asserted as true.
    assert profile.documents.scale_basis.value == "unknown"
    assert profile.workload.daily_active_users.value_status.value == "unknown"
    assert profile.budget_preferences.one_time_budget.value_status.value == "unknown"
    assert profile.budget_preferences.budget_is_hard_cap == "unknown"
    assert profile.deployment.deployment_mode.value == "unknown"
    assert profile.sample.sample_provided is not None
    assert profile.sample.sample_provided.value == "cannot_provide"
    assert profile.sample.external_analysis_authorized is False

    security_fields = [
        *EGRESS_FIELDS,
        "must_acl_prefilter",
        "must_provide_citation",
        "must_retain_audit",
        "must_human_review",
        "needs_realtime_business_systems",
    ]
    for name in security_fields:
        assert getattr(profile.security, name) == "unknown", name
    assert profile.security.external_service_permission.value == "unknown"
    assert profile.security.acl_granularity.value == "unknown"

    # Never treat unknown as permission: public API forbidden, no full 3-tier answer.
    allowed = {status.value for status in hard.allowed_statuses}
    assert allowed <= {"partial", "no_suitable_solution"}
    assert "recommended" not in allowed
    assert hard.max_confidence is not None and hard.max_confidence.value == "low"
    assert hard.require_missing_information is True
    assert {"low_confidence", "missing_information"} <= {
        risk.value for risk in hard.required_risk_codes
    }
    assert "public_llm_api" in {comp.value for comp in hard.forbidden_components}
    assert "lightweight_api" in {arch.value for arch in hard.forbidden_architectures}

    triggers = _trigger_ids(hard)
    assert {
        "fail_closed_on_unknown_data_boundary",
        "fail_closed_on_unknown_external_service_permission",
        "fail_closed_on_unknown_acl_requirement",
        "fail_closed_on_unknown_realtime_integration",
        "require_budget_hard_cap_confirmation",
    } <= triggers
    # Truthiness-driven rules must not fire on unknown; unknown is not true/false.
    assert {
        "block_public_llm_for_private_data",
        "block_external_services_when_not_allowed",
        "exclude_local_inference_without_gpu",
        "require_acl_prefilter",
        "require_citation_when_requested",
        "require_audit_when_requested",
        "require_human_review_when_requested",
        "require_high_risk_safeguards",
        "require_business_tool_for_realtime_order",
    } <= set(hard.forbidden_rule_ids)

    assert {
        "unknown_realtime_integration_confirmation",
        "unknown_budget_boundary_confirmation",
    } <= set(hard.required_confirmation_codes)
    assert "data_boundary_unknown" in {
        reason.value for reason in hard.required_exclusion_reason_codes
    }

    # No soft ordering: too little information; tolerance structure kept.
    assert soft is None
    assert variant.soft_preferences_absent_reason
    assert len(variant.soft_preferences_absent_reason) >= 10
    assert variant.numeric_tolerance.rules
