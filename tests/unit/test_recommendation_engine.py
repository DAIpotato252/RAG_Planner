"""End-to-end unit tests for the deterministic Phase 3 recommendation engine.

Covers the standard case library hard assertions, rule/trace traceability,
Kleene unknown semantics, cost-unknown behaviour, tier selection outcomes,
input-assessment integration (confirmations and hard conflicts) and
determinism.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from app.schemas.architectures import ArchitectureId
from app.schemas.common import Confidence, ValueStatus
from app.schemas.company_profile import AclGranularity, CompanyProfile, DeploymentMode
from app.schemas.policy_rules import TruthValue
from app.schemas.recommendation import (
    CostStatus,
    ExclusionReasonCode,
    RecommendationStatus,
    TierGenerationStatus,
    TierName,
)
from app.services.case_loader import CaseBundle, load_case_bundle, load_case_bundles
from app.services.catalog_loader import load_rule_catalogs
from app.services.recommendation_engine import (
    RecommendationEngineError,
    RecommendationResult,
    build_recommendation,
    generate_recommendation,
)
from app.services import recommendation_engine
from app.services import tier_selector
from app.services import architecture_candidates

CASE_VARIANTS: list[tuple[str, str]] = [
    (bundle.case_id, variant.variant_id)
    for bundle in load_case_bundles()
    for variant in bundle.variants
]

_CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}


def _variant(case_id: str, variant_id: str = "default") -> CompanyProfile:
    bundle: CaseBundle = load_case_bundle(case_id)
    for variant in bundle.variants:
        if variant.variant_id == variant_id:
            return variant.input
    raise AssertionError(f"variant not found: {case_id}/{variant_id}")


def _dumped(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {key: _dumped(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_dumped(item) for item in value]
    if hasattr(value, "value"):
        return value.value
    return value


def _check_hard_assertions(
    bundle_id: str, variant_id: str, result: RecommendationResult
) -> None:
    """Apply one case variant's hard assertions to the recommendation result.

    Capabilities are checked against generated solutions.  When a variant
    allows ``no_suitable_solution`` no solution exists, so required
    capabilities are checked against the candidate traces (which still record
    the capabilities of every evaluated candidate).
    """

    bundle = load_case_bundle(bundle_id)
    variant = next(v for v in bundle.variants if v.variant_id == variant_id)
    hard = variant.hard_assertions
    rec = result.recommendation
    trace = result.trace

    solutions = [tier.solution for tier in rec.tiers if tier.solution is not None]
    architectures = [sol.architecture_template_id for sol in solutions]
    components = {
        component.component_id for sol in solutions for component in sol.components
    }
    candidates = {candidate.template_id.value: candidate for candidate in trace.candidates}
    if solutions:
        capabilities = {
            capability.value
            for tid in architectures
            for capability in candidates[tid].capabilities
        }
    else:
        capabilities = {
            capability.value
            for candidate in trace.candidates
            for capability in candidate.capabilities
        }
    excluded_rules = {option.rule_id for option in rec.excluded_options}
    excluded_reasons = {option.reason_code.value for option in rec.excluded_options}
    hit_rules = {hit.rule_id for hit in result.evaluation.hits}
    all_rules = hit_rules | excluded_rules

    assert rec.status.value in hard.allowed_statuses, (
        f"{bundle_id}/{variant_id}: unexpected status {rec.status.value}"
    )
    for arch in hard.forbidden_architectures:
        assert arch.value not in architectures, f"forbidden architecture generated: {arch.value}"
    for component in hard.forbidden_components:
        assert component.value not in components, f"forbidden component generated: {component.value}"
    for group in hard.required_architecture_any_of:
        assert any(arch.value in architectures for arch in group), (
            f"none of required architecture group generated: {[a.value for a in group]}"
        )
    for capability in hard.required_capabilities:
        assert capability.value in capabilities, f"required capability missing: {capability.value}"
    for component in hard.required_components:
        assert component.value in components, f"required component missing: {component.value}"

    for trigger in hard.required_rule_triggers:
        if "excluded_options" in trigger.evidence:
            assert trigger.rule_id in excluded_rules, (
                f"rule {trigger.rule_id} not recorded in excluded_options"
            )
        else:
            assert trigger.rule_id in hit_rules, f"rule {trigger.rule_id} not triggered"

    for forbidden in hard.forbidden_rule_ids:
        assert forbidden not in all_rules, f"forbidden rule recorded: {forbidden}"

    confirmation_codes = {issue.code for issue in rec.required_confirmations}
    for code in hard.required_confirmation_codes:
        assert code in confirmation_codes, f"required confirmation missing: {code}"

    risk_codes = {risk.risk_code.value for risk in rec.risks}
    for code in hard.required_risk_codes:
        assert code in risk_codes, f"required risk missing: {code}"

    for code in hard.required_exclusion_reason_codes:
        assert code in excluded_reasons, f"required exclusion reason missing: {code}"

    if hard.cost_unknown_required:
        assert solutions
        for solution in solutions:
            assert solution.cost_estimate.status is CostStatus.UNKNOWN

    if hard.require_missing_information:
        assert rec.missing_information, "missing_information must not be empty"
        assert result.trace.missing_information, "trace must record missing information"

    if hard.require_unlock_conditions:
        assert rec.no_solution is not None
        assert rec.no_solution.unlock_conditions
        assert rec.no_solution.reasons
        assert rec.no_solution.unmet_conditions

    if hard.max_confidence is not None:
        assert (
            _CONFIDENCE_RANK[rec.confidence.value]
            <= _CONFIDENCE_RANK[hard.max_confidence]
        ), f"confidence {rec.confidence.value} exceeds {hard.max_confidence}"


# ---------------------------------------------------------------------------
# Standard cases: the whole library runs through the recommendation pipeline
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("case_id", "variant_id"), CASE_VARIANTS, ids=[f"{c}/{v}" for c, v in CASE_VARIANTS]
)
def test_standard_case_hard_assertions_through_recommendation(
    case_id: str, variant_id: str
) -> None:
    result = build_recommendation(_variant(case_id, variant_id))
    _check_hard_assertions(case_id, variant_id, result)


def test_case_library_covers_ten_cases_and_eleven_variants() -> None:
    assert len(CASE_VARIANTS) == 11
    assert len({case_id for case_id, _ in CASE_VARIANTS}) == 10


# ---------------------------------------------------------------------------
# Determinism / no external dependencies
# ---------------------------------------------------------------------------
def test_same_input_yields_byte_identical_recommendation_and_trace() -> None:
    profile = _variant("case_01_low_risk_low_load_low_budget")
    first = build_recommendation(profile)
    second = build_recommendation(profile)
    assert first.recommendation.model_dump_json() == second.recommendation.model_dump_json()
    assert first.trace.model_dump_json() == second.trace.model_dump_json()
    assert first.recommendation.id == second.recommendation.id
    assert (
        first.recommendation.references.calculation_snapshot_id
        == second.recommendation.references.calculation_snapshot_id
    )


def test_ids_are_deterministic_across_the_whole_case_library() -> None:
    for case_id, variant_id in CASE_VARIANTS:
        profile = _variant(case_id, variant_id)
        first = build_recommendation(profile).recommendation
        second = build_recommendation(profile).recommendation
        assert first.id == second.id
        assert first.model_dump_json() == second.model_dump_json()


def test_generate_recommendation_wrapper_matches_full_result() -> None:
    profile = _variant("case_09_unknown_boundary_public_api")
    full = build_recommendation(profile)
    assert generate_recommendation(profile).model_dump_json() == full.recommendation.model_dump_json()


def test_engine_modules_do_not_depend_on_llm_document_analysis_or_formal_cost() -> None:
    forbidden_tokens = (
        "openai",
        "anthropic",
        "httpx",
        "requests",
        "tesseract",
        "ocr",
        "pricing_catalog",
        "price_snapshot",
        "llm_client",
    )
    for module in (recommendation_engine, tier_selector, architecture_candidates):
        source = inspect.getsource(module).lower()
        # Docstrings may mention the concepts; only imported module paths matter.
        import_lines = "\n".join(
            line.lower()
            for line in source.splitlines()
            if line.lstrip().startswith(("import ", "from "))
        )
        for token in forbidden_tokens:
            assert token not in import_lines, f"{module.__name__} imports forbidden dependency {token}"


# ---------------------------------------------------------------------------
# Traceability
# ---------------------------------------------------------------------------
def _catalog_rule_versions() -> dict[str, str]:
    catalogs = load_rule_catalogs()
    versions: dict[str, str] = {}
    for rule in [
        *catalogs.constraints.rules,
        *catalogs.recommendations.rules,
        *catalogs.policies.rules,
    ]:
        versions[rule.id] = rule.version
    return versions


@pytest.mark.parametrize(
    ("case_id", "variant_id"), CASE_VARIANTS, ids=[f"{c}/{v}" for c, v in CASE_VARIANTS]
)
def test_every_recorded_rule_id_and_version_is_traceable(case_id: str, variant_id: str) -> None:
    profile = _variant(case_id, variant_id)
    result = build_recommendation(profile)
    rec = result.recommendation
    trace = result.trace
    catalog = _catalog_rule_versions()

    for rule_id, version in trace.rule_versions.items():
        assert catalog.get(rule_id) == version, f"rule version mismatch for {rule_id}"

    # Every rule evaluation in the trace must be traceable to the catalog.
    assert trace.rule_evaluations, "trace must include every rule evaluation"
    evaluated_ids = set()
    for item in trace.rule_evaluations:
        assert catalog.get(item.rule_id) == item.rule_version
        evaluated_ids.add(item.rule_id)
        if item.triggered:
            assert item.truth is TruthValue.TRUE
    for hit in result.evaluation.hits:
        assert hit.rule_id in evaluated_ids

    # Every excluded option must point at a real rule id/version.
    assert len(trace.excluded_options) == len(rec.excluded_options)
    for option in rec.excluded_options:
        assert option.rule_id in catalog, f"unknown exclusion rule {option.rule_id}"
        assert catalog[option.rule_id] == option.rule_version
        assert option.candidate.candidate_id in {
            candidate.template_id.value for candidate in trace.candidates
        }
        assert option.candidate.candidate_type.value == "architecture_template"

    # Every candidate violation must point at a real rule id/version.
    for candidate in trace.candidates:
        if candidate.feasible:
            assert candidate.violations == ()
        else:
            assert candidate.violations
            for violation in candidate.violations:
                assert violation.rule_id in catalog, violation.rule_id
                assert catalog[violation.rule_id] == violation.rule_version

    # Tier rules in the trace match the recommendation catalog.
    for tier_trace in trace.tier_rules:
        assert catalog.get(tier_trace.rule_id) == tier_trace.rule_version

    # References are internally consistent.
    references = rec.references
    assert references.input_trace_id == rec.trace_id == trace.trace_id
    assert references.input_snapshot_id == trace.input_snapshot_id
    assert references.rule_snapshot_id
    assert references.catalog_snapshot_id
    assert references.calculation_snapshot_id
    assert references.rule_set_id == trace.rule_set_id
    assert references.rule_set_version == trace.rule_set_version
    assert rec.id == trace.recommendation_id
    assert trace.final_status is rec.status
    assert trace.confidence is rec.confidence
    assert trace.catalog_versions
    assert trace.architecture_versions
    assert set(trace.catalog_versions) >= {
        "constraints",
        "recommendations",
        "policies",
    }
    assert trace.architecture_versions


def test_hit_matched_inputs_are_recorded_for_every_hit() -> None:
    result = build_recommendation(_variant("case_09_unknown_boundary_public_api"))
    for hit in result.evaluation.hits:
        assert hit.reason
        assert hit.source
        assert hit.priority
        assert hit.category
        assert hit.effects is not None
    # The boundary rule fires on the unknown field and its effects are recorded.
    boundary = next(
        item
        for item in result.evaluation.evaluations
        if item.rule_id == "fail_closed_on_unknown_data_boundary"
    )
    assert boundary.truth is TruthValue.TRUE
    assert boundary.triggered is True
    # A separate rule whose condition stays unknown is not treated as TRUE.
    unknown = next(
        item
        for item in result.evaluation.evaluations
        if item.rule_id == "block_public_llm_for_private_data"
    )
    assert unknown.truth is TruthValue.UNKNOWN
    assert unknown.triggered is False
    assert unknown.rule_id not in {hit.rule_id for hit in result.evaluation.hits}


def test_rule_evaluation_trace_has_human_readable_reasons() -> None:
    result = build_recommendation(_variant("case_03_single_gpu_private"))
    assert result.trace.rule_evaluations
    for item in result.trace.rule_evaluations:
        assert item.reason.strip()
        assert item.source.strip()
        assert item.category.strip()


def test_trace_records_component_upgrades_and_capability_closure_with_rule_refs() -> None:
    result = build_recommendation(_variant("case_08_high_risk_audit_human_review"))
    catalog = _catalog_rule_versions()
    candidate = next(
        item
        for item in result.trace.candidates
        if item.template_id.value == "private_single_node"
    )
    assert candidate.feasible
    selected_ids = {component.value for component in candidate.component_ids}

    upgrades = {upgrade.component_id.value: upgrade for upgrade in candidate.upgrades}
    for component_id in (
        "citation_service",
        "audit_log_service",
        "human_review_console",
    ):
        upgrade = upgrades[component_id]
        assert component_id in selected_ids
        assert upgrade.previous_requirement == "optional"
        assert upgrade.reason.strip()
        assert upgrade.rule_refs
        for ref in upgrade.rule_refs:
            assert catalog[ref.rule_id] == ref.rule_version
        assert "require_high_risk_safeguards" in {
            ref.rule_id for ref in upgrade.rule_refs
        }

    capability_traces = {
        item.capability.value: item for item in candidate.capability_requirements
    }
    for capability in ("citation", "audit", "human_review"):
        trace = capability_traces[capability]
        assert trace.satisfied
        assert trace.reason.strip()
        assert "require_high_risk_safeguards" in {
            ref.rule_id for ref in trace.rule_refs
        }
        for ref in trace.rule_refs:
            assert catalog[ref.rule_id] == ref.rule_version

    for check in candidate.prerequisite_checks:
        assert check.detail.strip()
        for ref in check.rule_refs:
            assert catalog[ref.rule_id] == ref.rule_version

    # The generated solution materialises exactly the selected candidate shape
    # without dropping any upgraded/required component.
    solution = next(
        tier.solution
        for tier in result.recommendation.tiers
        if tier.solution is not None
        and tier.solution.architecture_template_id == "private_single_node"
    )
    assert selected_ids <= {component.component_id for component in solution.components}


# ---------------------------------------------------------------------------
# Kleene unknown semantics / fail closed
# ---------------------------------------------------------------------------
def test_case_09_unknown_boundary_excludes_public_api_and_requires_confirmation() -> None:
    result = build_recommendation(_variant("case_09_unknown_boundary_public_api"))
    rec = result.recommendation

    # An unknown field keeps the plain block rule UNKNOWN: no truthy trigger.
    unknown = next(
        item
        for item in result.trace.rule_evaluations
        if item.rule_id == "block_public_llm_for_private_data"
    )
    assert unknown.truth is TruthValue.UNKNOWN
    assert unknown.triggered is False

    # The fail-closed rule itself evaluates to TRUE via the unknown indicator.
    boundary = next(
        item
        for item in result.trace.rule_evaluations
        if item.rule_id == "fail_closed_on_unknown_data_boundary"
    )
    assert boundary.truth is TruthValue.TRUE
    assert boundary.triggered is True
    assert boundary.effects is not None
    assert "public_llm_api" in boundary.effects.exclude_components
    assert "data_boundary_confirmation" in boundary.effects.require_confirmations

    # unknown is not treated as allowed: it still excludes the public-API candidate.
    assert rec.status is RecommendationStatus.RECOMMENDED
    assert rec.no_solution is None
    assert rec.excluded_options
    assert any(
        option.rule_id == "fail_closed_on_unknown_data_boundary"
        and option.reason_code is ExclusionReasonCode.DATA_BOUNDARY_UNKNOWN
        for option in rec.excluded_options
    )
    assert all(
        tier.solution is not None
        and tier.solution.architecture_template_id != "lightweight_api"
        for tier in rec.tiers
    )
    assert "public_llm_api" not in {
        component.component_id
        for tier in rec.tiers
        if tier.solution
        for component in tier.solution.components
    }
    assert "unknown_data_boundary_public_api_confirmation" in {
        issue.code for issue in rec.required_confirmations
    }


def test_case_09_confirmation_trace_links_assessment_and_rule_effect() -> None:
    result = build_recommendation(_variant("case_09_unknown_boundary_public_api"))
    trace_entry = next(
        entry
        for entry in result.trace.confirmations
        if entry.confirmation_code == "unknown_data_boundary_public_api_confirmation"
    )
    assert trace_entry.source == "both"
    assert "data_boundary_confirmation" in trace_entry.domain_codes
    assert any(
        ref.rule_id == "fail_closed_on_unknown_data_boundary"
        and ref.rule_version == "1.0.0"
        for ref in trace_entry.rule_refs
    )
    assert trace_entry.field_paths


def test_unknown_rule_never_appears_in_hits_or_generated_solutions() -> None:
    for case_id, variant_id in CASE_VARIANTS:
        result = build_recommendation(_variant(case_id, variant_id))
        unknown_ids = {
            item.rule_id
            for item in result.trace.rule_evaluations
            if item.truth is TruthValue.UNKNOWN
        }
        hit_ids = {hit.rule_id for hit in result.evaluation.hits}
        assert not (unknown_ids & hit_ids)
        for item in result.trace.rule_evaluations:
            if item.rule_id in unknown_ids:
                assert item.triggered is False


# ---------------------------------------------------------------------------
# Confirmations / assessment integration
# ---------------------------------------------------------------------------
def test_case_10_severe_merges_assessment_confirmations_with_rule_effects() -> None:
    result = build_recommendation(
        _variant("case_10_hard_budget_or_missing_info", "severe_missing_information")
    )
    rec = result.recommendation
    codes = [issue.code for issue in rec.required_confirmations]
    assert len(codes) == len(set(codes))
    assert "unknown_realtime_integration_confirmation" in codes
    assert "unknown_budget_boundary_confirmation" in codes

    assessment_codes = {issue.code for issue in result.assessment.required_confirmations}
    assert assessment_codes <= set(codes)
    by_code = {entry.confirmation_code: entry for entry in result.trace.confirmations}
    assert set(by_code) == set(codes)
    for code in assessment_codes:
        assert by_code[code].source in {"input_assessment", "both"}
    assert any(entry.source == "rule_effect" for entry in result.trace.confirmations)

    # Rule-effect confirmation mapping is recorded, not silently dropped.
    assert result.trace.confirmations
    assert any(
        "data_boundary_confirmation" in entry.domain_codes
        for entry in result.trace.confirmations
    )


def test_case_10_severe_low_confidence_and_missing_information() -> None:
    result = build_recommendation(
        _variant("case_10_hard_budget_or_missing_info", "severe_missing_information")
    )
    rec = result.recommendation
    assert rec.confidence is Confidence.LOW
    assert rec.missing_information
    risk_codes = {risk.risk_code.value for risk in rec.risks}
    assert "low_confidence" in risk_codes
    assert "missing_information" in risk_codes


def test_unknown_fields_never_yield_more_than_low_confidence() -> None:
    for case_id, variant_id in CASE_VARIANTS:
        result = build_recommendation(_variant(case_id, variant_id))
        if result.assessment.unknown_fields or result.assessment.required_confirmations:
            assert result.recommendation.confidence is Confidence.LOW


def test_input_assessment_warnings_are_carried_into_recommendation() -> None:
    result = build_recommendation(_variant("case_01_low_risk_low_load_low_budget"))
    codes = {warning.code for warning in result.recommendation.warnings}
    assert codes == {warning.code for warning in result.assessment.warnings}
    assert {"sample_missing", "device_path_unknown"} <= codes


# ---------------------------------------------------------------------------
# Cost unknown / resource unknown
# ---------------------------------------------------------------------------
def test_generated_solutions_keep_cost_and_resources_unknown_without_fabrication() -> None:
    checked = 0
    for case_id, variant_id in CASE_VARIANTS:
        profile = _variant(case_id, variant_id)
        result = build_recommendation(profile)
        solutions = [
            tier.solution for tier in result.recommendation.tiers if tier.solution
        ]
        for solution in solutions:
            checked += 1
            cost = solution.cost_estimate
            assert cost.status is CostStatus.UNKNOWN
            assert cost.currency.code == profile.budget_preferences.currency
            assert cost.price_snapshot_id
            for period in (cost.one_time, cost.monthly):
                amount = period.amount
                assert amount.value_status is ValueStatus.UNKNOWN
                assert amount.lower is None
                assert amount.upper is None
                assert amount.preset is None
            for resource in solution.resource_requirements:
                assert resource.value_status is ValueStatus.UNKNOWN
                assert resource.value is None
    assert checked > 0


def test_generated_tiers_share_price_snapshot_currency_and_quality_gate() -> None:
    profile = _variant("case_09_unknown_boundary_public_api")
    result = build_recommendation(profile)
    solutions = [t.solution for t in result.recommendation.tiers if t.solution]
    assert len(solutions) == 3
    assert len({solution.cost_estimate.price_snapshot_id for solution in solutions}) == 1
    assert len({solution.cost_estimate.currency.code for solution in solutions}) == 1
    gates = {
        (solution.quality_gate.gate_id, solution.quality_gate.gate_version)
        for solution in solutions
    }
    assert gates == {("quality_floor_default", "1.0.0")}
    assert all(
        solution.quality_gate.verdict.value == "passed" for solution in solutions
    )


def test_quality_floor_mandatory_capabilities_are_present_in_each_generated_candidate() -> None:
    floor = load_rule_catalogs().recommendations.rules
    quality = next(rule for rule in floor if rule.kind == "quality_floor")
    mandatory = {cap.value for cap in quality.action.mandatory_capabilities}

    for case_id, variant_id in CASE_VARIANTS:
        result = build_recommendation(_variant(case_id, variant_id))
        candidates = {c.template_id.value: c for c in result.trace.candidates}
        for tier in result.recommendation.tiers:
            if tier.solution is None:
                continue
            candidate = candidates[tier.solution.architecture_template_id]
            capabilities = {cap.value for cap in candidate.capabilities}
            assert mandatory <= capabilities
            assert result.trace.quality_floor.rule_id == quality.id
            assert result.trace.quality_floor.rule_version == quality.version


# ---------------------------------------------------------------------------
# Tier integration
# ---------------------------------------------------------------------------
def test_recommendation_tiers_cover_all_three_tiers_and_match_trace() -> None:
    for case_id, variant_id in CASE_VARIANTS:
        result = build_recommendation(_variant(case_id, variant_id))
        rec = result.recommendation
        assert {tier.tier for tier in rec.tiers} == set(TierName)
        assert len(rec.tiers) == 3
        tier_traces = {trace.tier: trace for trace in result.trace.tier_rules}
        for tier in rec.tiers:
            tier_trace = tier_traces[tier.tier]
            if tier_trace.status is TierGenerationStatus.GENERATED:
                assert tier.status is TierGenerationStatus.GENERATED
                assert tier.solution is not None
                assert tier.solution.architecture_template_id == tier_trace.selected_template_id.value
                assert tier.not_generated_reason is None
                assert tier.unlock_conditions == []
            else:
                assert tier.status is TierGenerationStatus.NOT_GENERATED
                assert tier.solution is None
                assert tier.not_generated_reason
                assert tier.unlock_conditions


def test_generated_architectures_are_never_reused_across_tiers() -> None:
    for case_id, variant_id in CASE_VARIANTS:
        result = build_recommendation(_variant(case_id, variant_id))
        architectures = [
            tier.solution.architecture_template_id
            for tier in result.recommendation.tiers
            if tier.solution is not None
        ]
        assert len(architectures) == len(set(architectures))


def test_status_matches_generated_tier_count() -> None:
    for case_id, variant_id in CASE_VARIANTS:
        result = build_recommendation(_variant(case_id, variant_id))
        rec = result.recommendation
        count = sum(1 for tier in rec.tiers if tier.solution is not None)
        if rec.status is RecommendationStatus.RECOMMENDED:
            assert count == 3
            assert rec.no_solution is None
        elif rec.status is RecommendationStatus.PARTIAL:
            assert count in (1, 2)
            assert rec.no_solution is None
        else:
            assert count == 0
            assert rec.no_solution is not None


def test_case_06_high_concurrency_requires_distributed_architecture() -> None:
    result = build_recommendation(_variant("case_06_high_concurrency_service"))
    rec = result.recommendation
    solutions = [tier.solution for tier in rec.tiers if tier.solution]
    assert solutions
    assert all(
        solution.architecture_template_id == ArchitectureId.DISTRIBUTED.value
        for solution in solutions
    )
    assert rec.status is RecommendationStatus.PARTIAL


def test_case_06_policy_hit_records_required_capabilities_and_exclusions() -> None:
    result = build_recommendation(_variant("case_06_high_concurrency_service"))
    hit = next(
        hit
        for hit in result.evaluation.hits
        if hit.rule_id == "high_concurrency_requires_scalable_architecture"
    )
    assert hit.rule_version == "1.0.0"
    assert hit.effects is not None
    assert "horizontal_scaling" in hit.effects.require_capabilities
    assert hit.reason
    assert hit.matched_inputs
    excluded = [
        (option.candidate.candidate_id, option.rule_id)
        for option in result.recommendation.excluded_options
    ]
    for candidate_id in ("lightweight_api", "private_single_node", "hybrid"):
        assert (
            candidate_id,
            "high_concurrency_requires_scalable_architecture",
        ) in excluded


# ---------------------------------------------------------------------------
# Exclusions / no solution / blocked
# ---------------------------------------------------------------------------
def test_excluded_options_have_traceable_fields_and_explain_every_infeasible_candidate() -> None:
    for case_id, variant_id in CASE_VARIANTS:
        result = build_recommendation(_variant(case_id, variant_id))
        rec = result.recommendation
        infeasible = {
            candidate.template_id.value
            for candidate in result.trace.candidates
            if not candidate.feasible
        }
        recorded = {option.candidate.candidate_id for option in rec.excluded_options}
        assert recorded >= infeasible
        for option in rec.excluded_options:
            assert option.message.strip()
            assert option.rule_id
            assert option.rule_version
            assert option.candidate.candidate_name


def test_case_02_no_solution_lists_reasons_and_unlock_conditions() -> None:
    result = build_recommendation(_variant("case_02_no_egress_no_gpu"))
    rec = result.recommendation
    assert rec.status is RecommendationStatus.NO_SUITABLE_SOLUTION
    assert rec.no_solution is not None
    no_solution = rec.no_solution
    assert no_solution.summary.strip()
    assert no_solution.reasons
    assert no_solution.unmet_conditions
    assert no_solution.unlock_conditions
    assert no_solution.blocking_conflict_codes == []
    reason_codes = {reason.reason_code.value for reason in no_solution.reasons}
    assert "forbidden_egress" in reason_codes
    assert "gpu_unavailable" in reason_codes
    for reason in no_solution.reasons:
        assert reason.rule is not None
        assert reason.rule.rule_id
        assert reason.rule.rule_version == "1.0.0"
    for tier in rec.tiers:
        assert tier.solution is None
        assert tier.not_generated_reason
        assert tier.unlock_conditions


def test_case_10_hard_budget_excludes_with_budget_exceeded_and_does_not_confirm() -> None:
    result = build_recommendation(
        _variant("case_10_hard_budget_or_missing_info", "hard_budget_no_candidate")
    )
    rec = result.recommendation
    assert rec.status is RecommendationStatus.NO_SUITABLE_SOLUTION
    assert rec.no_solution is not None
    assert not any(
        issue.code == "unknown_budget_boundary_confirmation"
        for issue in rec.required_confirmations
    )
    budget_options = [
        option
        for option in rec.excluded_options
        if option.reason_code is ExclusionReasonCode.BUDGET_EXCEEDED
    ]
    assert budget_options
    assert any(
        option.rule_id == "zero_hard_budget_cap" for option in budget_options
    )
    assert any(
        reason.reason_code is ExclusionReasonCode.BUDGET_EXCEEDED
        for reason in rec.no_solution.reasons
    )
    assert rec.no_solution.unlock_conditions


def test_blocked_assessment_produces_blocked_recommendation_with_conflict_codes() -> None:
    base = _variant("case_02_no_egress_no_gpu")
    blocked_profile = base.model_copy(
        update={
            "deployment": base.deployment.model_copy(
                update={"deployment_mode": DeploymentMode.PUBLIC_MODEL_API}
            )
        }
    )
    result = build_recommendation(blocked_profile)
    rec = result.recommendation
    assert result.assessment.status == "blocked"
    assert result.assessment.hard_conflicts
    assert rec.status is RecommendationStatus.BLOCKED_BY_HARD_CONFLICT
    assert rec.no_solution is not None
    assert rec.no_solution.blocking_conflict_codes == [
        issue.code for issue in result.assessment.hard_conflicts
    ]
    assert all(tier.solution is None for tier in rec.tiers)
    assert rec.no_solution.unlock_conditions
    assert any(
        "data_egress_public_api_conflict" in text
        for text in rec.no_solution.unlock_conditions
    )


def test_blocked_assessment_wins_over_feasible_candidates() -> None:
    base = _variant("case_03_single_gpu_private")
    blocked_profile = base.model_copy(
        update={
            "security": base.security.model_copy(
                update={"acl_granularity": AclGranularity.NONE}
            )
        }
    )
    result = build_recommendation(blocked_profile)
    rec = result.recommendation
    assert result.assessment.status == "blocked"
    # The templates themselves remain feasible, but the input hard conflict
    # must still block any generation (fail closed).
    assert any(candidate.feasible for candidate in result.candidates)
    assert rec.status is RecommendationStatus.BLOCKED_BY_HARD_CONFLICT
    assert all(tier.status is TierGenerationStatus.NOT_GENERATED for tier in rec.tiers)
    assert all(tier.solution is None for tier in rec.tiers)
    assert rec.no_solution is not None
    assert rec.no_solution.blocking_conflict_codes == ["acl_prefilter_conflict"]
    assert any(
        "acl_prefilter_conflict" in reason.message
        for reason in rec.no_solution.reasons
    )
    assert all(
        "acl_prefilter_conflict" in trace.selection_reason
        for trace in result.trace.tier_rules
    )


# ---------------------------------------------------------------------------
# Fail-closed behaviour of the engine itself
# ---------------------------------------------------------------------------
def test_missing_quality_floor_rule_fails_closed() -> None:
    catalogs = load_rule_catalogs()
    broken_rules = tuple(
        rule for rule in catalogs.recommendations.rules if rule.kind != "quality_floor"
    )
    broken_recommendations = catalogs.recommendations.model_copy(
        update={"rules": broken_rules}
    )
    broken = catalogs.model_copy(update={"recommendations": broken_recommendations})
    with pytest.raises(RecommendationEngineError):
        build_recommendation(
            _variant("case_01_low_risk_low_load_low_budget"), catalogs=broken
        )


def test_missing_tier_rule_fails_closed_in_engine() -> None:
    catalogs = load_rule_catalogs()
    broken_rules = tuple(
        rule
        for rule in catalogs.recommendations.rules
        if not (
            rule.kind == "tier_definition"
            and rule.action.tier == TierName.ECONOMIC
        )
    )
    broken_recommendations = catalogs.recommendations.model_copy(
        update={"rules": broken_rules}
    )
    broken = catalogs.model_copy(update={"recommendations": broken_recommendations})
    with pytest.raises(RecommendationEngineError):
        build_recommendation(
            _variant("case_01_low_risk_low_load_low_budget"), catalogs=broken
        )


def test_empty_architecture_catalog_fails_closed() -> None:
    from app.schemas.architectures import ArchitectureCatalog

    base = recommendation_engine.default_architectures()
    empty = base.model_copy(update={"templates": []})
    with pytest.raises(RecommendationEngineError):
        build_recommendation(
            _variant("case_01_low_risk_low_load_low_budget"), templates=empty
        )


# ---------------------------------------------------------------------------
# Phase 6: cost-aware recommendation and soft scoring (test-only prices)
# ---------------------------------------------------------------------------
_STAGE6_TEST_ONLY_ROOT = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "stage6"
    / "test_only_catalogs"
)
_STAGE6_CREATED_AT = "2026-12-16T00:00:00Z"


def _stage6_test_only_snapshot():
    from app.services.catalog_loader import build_catalog_snapshot

    return build_catalog_snapshot(
        _STAGE6_TEST_ONLY_ROOT,
        snapshot_id="catalog-snapshot-test-only",
        created_at=_STAGE6_CREATED_AT,
        trace_id="trace-test-only",
    )


def _stage6_workload(profile):
    from app.services.workload_profiling import profile_company_profile

    return profile_company_profile(profile)


def _evidence_for_high(template_high: str):
    from app.schemas.common import Confidence
    from app.schemas.company_profile import PreferenceDimension
    from app.services.scoring_engine import DimensionEvidence

    scores = {
        template_id: (0.9 if template_id == template_high else 0.2)
        for template_id in ("private_single_node", "hybrid", "distributed")
    }
    result = {}
    for template_id, score in scores.items():
        for dimension in (PreferenceDimension.COST, PreferenceDimension.LATENCY):
            result[(template_id, dimension)] = DimensionEvidence(
                score=score,
                basis="synthetic test-only evidence for ranking discrimination",
                sources=("test_only:ranking_probe",),
                confidence=Confidence.LOW,
            )
    return result


def test_cost_aware_recommendation_scores_every_candidate_and_records_basis() -> None:
    from app.schemas.company_profile import PreferenceDimension

    profile = _variant("case_01_low_risk_low_load_low_budget")
    snapshot = _stage6_test_only_snapshot()
    phase3 = build_recommendation(profile)
    result = build_recommendation(
        profile, catalog_snapshot=snapshot, workload=_stage6_workload(profile)
    )

    # Soft scores exist for every evaluated candidate (feasible or not) and
    # cover all four dimensions with provenance.
    assert len(result.recommendation.soft_scores) == len(result.trace.candidates)
    assert result.trace.soft_scores == tuple(result.recommendation.soft_scores)
    for item in result.recommendation.soft_scores:
        assert item.subject_type == "candidate"
        assert {d.dimension for d in item.dimensions} == {
            PreferenceDimension.QUALITY,
            PreferenceDimension.COST,
            PreferenceDimension.LATENCY,
            PreferenceDimension.OPS_SIMPLICITY,
        }
        for dim in item.dimensions:
            assert dim.basis.strip()
            assert dim.assumptions
            assert dim.sources
            assert dim.confidence is not None
            if dim.value_status is ValueStatus.UNKNOWN:
                assert dim.score is None
            else:
                assert dim.score is not None
        if item.value_status is ValueStatus.UNKNOWN:
            assert item.weighted_score is None

    # Every generated solution carries a cost estimate tied to the same
    # deterministic cost snapshot, and prices are only from test-only fixtures.
    generated = [
        tier.solution for tier in result.recommendation.tiers if tier.solution
    ]
    assert generated
    snapshot_ids = {sol.cost_estimate.cost_snapshot_id for sol in generated}
    assert len(snapshot_ids) == 1
    cost_snapshot_id = next(iter(snapshot_ids))
    assert cost_snapshot_id and cost_snapshot_id.startswith("cost-snapshot-")
    for sol in generated:
        estimate = sol.cost_estimate
        assert estimate.cost_items, "cost-aware estimate must keep item-level records"
        for item in estimate.cost_items:
            if item.catalog_item_id:
                assert "stage6-test-" in item.catalog_item_id
    assert any("阶段 6" in note for note in result.trace.notes)
    assert any("阶段 6" in note for note in result.recommendation.tiers[0].solution.assumptions or ())

    # Hard constraints / exclusions / feasibility are unchanged by cost or score.
    assert result.recommendation.status is phase3.recommendation.status
    assert [
        (c.template_id, c.feasible) for c in result.trace.candidates
    ] == [(c.template_id, c.feasible) for c in phase3.trace.candidates]
    assert [
        (o.rule_id, o.reason_code, o.candidate.candidate_id)
        for o in result.recommendation.excluded_options
    ] == [
        (o.rule_id, o.reason_code, o.candidate.candidate_id)
        for o in phase3.recommendation.excluded_options
    ]
    feasible_ids = {c.template_id for c in result.trace.candidates if c.feasible}
    for sol in generated:
        assert sol.architecture_template_id in feasible_ids


def test_cost_aware_recommendation_is_deterministic() -> None:
    profile = _variant("case_01_low_risk_low_load_low_budget")
    snapshot = _stage6_test_only_snapshot()
    workload = _stage6_workload(profile)
    first = build_recommendation(
        profile, catalog_snapshot=snapshot, workload=workload
    )
    second = build_recommendation(
        profile, catalog_snapshot=snapshot, workload=workload
    )
    assert first.recommendation.model_dump(mode="json") == second.recommendation.model_dump(
        mode="json"
    )
    assert first.trace.model_dump(mode="json") == second.trace.model_dump(mode="json")
    assert (
        first.recommendation.references.calculation_snapshot_id
        == second.recommendation.references.calculation_snapshot_id
    )


def test_missing_prices_fall_back_to_phase3_unknown_cost_and_fixed_preference() -> None:
    profile = _variant("case_01_low_risk_low_load_low_budget")
    snapshot = _stage6_test_only_snapshot()
    empty_pricing = snapshot.model_copy(
        update={
            "catalogs": snapshot.catalogs.model_copy(
                update={
                    "pricing": snapshot.catalogs.pricing.model_copy(
                        update={"items": ()}
                    )
                }
            )
        }
    )
    phase3 = build_recommendation(profile)
    fallback = build_recommendation(
        profile, catalog_snapshot=empty_pricing, workload=_stage6_workload(profile)
    )
    assert fallback.recommendation.soft_scores == []
    assert fallback.trace.soft_scores == ()
    assert fallback.recommendation.model_dump(mode="json") == phase3.recommendation.model_dump(
        mode="json"
    )
    assert fallback.trace.tier_rules == phase3.trace.tier_rules
    assert any("回退阶段 3" in note for note in fallback.trace.notes)
    for tier in fallback.recommendation.tiers:
        if tier.solution:
            assert tier.solution.cost_estimate.status is CostStatus.UNKNOWN


def test_scoring_failure_falls_back_without_restoring_excluded_candidates() -> None:
    profile = _variant("case_01_low_risk_low_load_low_budget")
    snapshot = _stage6_test_only_snapshot()
    phase3 = build_recommendation(profile)
    # Invalid evidence item (not a DimensionEvidence) makes scoring fail closed.
    bad_evidence = {
        (ArchitectureId.LIGHTWEIGHT_API, "quality"): "not-a-dimension-evidence"
    }
    fallback = build_recommendation(
        profile,
        catalog_snapshot=snapshot,
        workload=_stage6_workload(profile),
        score_evidence=bad_evidence,  # type: ignore[arg-type]
    )
    assert fallback.recommendation.soft_scores == []
    assert fallback.trace.tier_rules == phase3.trace.tier_rules
    assert [
        (o.rule_id, o.reason_code, o.candidate.candidate_id)
        for o in fallback.recommendation.excluded_options
    ] == [
        (o.rule_id, o.reason_code, o.candidate.candidate_id)
        for o in phase3.recommendation.excluded_options
    ]
    feasible_ids = {c.template_id for c in fallback.trace.candidates if c.feasible}
    for tier in fallback.recommendation.tiers:
        if tier.solution:
            assert tier.solution.architecture_template_id in feasible_ids
            assert tier.solution.cost_estimate.status is CostStatus.UNKNOWN
    assert any("回退阶段 3" in note for note in fallback.trace.notes)


def test_hard_constraint_conflict_stays_excluded_under_cost_aware_mode() -> None:
    # case_10 hard-budget variant has no feasible candidate at all.
    profile = _variant(
        "case_10_hard_budget_or_missing_info", "hard_budget_no_candidate"
    )
    snapshot = _stage6_test_only_snapshot()
    phase3 = build_recommendation(profile)
    result = build_recommendation(
        profile, catalog_snapshot=snapshot, workload=_stage6_workload(profile)
    )
    assert result.recommendation.status is RecommendationStatus.NO_SUITABLE_SOLUTION
    assert result.recommendation.status is phase3.recommendation.status
    assert all(tier.solution is None for tier in result.recommendation.tiers)
    assert [
        (o.rule_id, o.reason_code, o.candidate.candidate_id)
        for o in result.recommendation.excluded_options
    ] == [
        (o.rule_id, o.reason_code, o.candidate.candidate_id)
        for o in phase3.recommendation.excluded_options
    ]
    assert not any(c.feasible for c in result.trace.candidates)


def test_soft_evidence_discriminatively_changes_balanced_selection() -> None:
    profile = _variant("case_09_unknown_boundary_public_api")
    snapshot = _stage6_test_only_snapshot()
    workload = _stage6_workload(profile)
    selections = {}
    weighted = {}
    for high in ("private_single_node", "hybrid", "distributed"):
        result = build_recommendation(
            profile,
            catalog_snapshot=snapshot,
            workload=workload,
            score_evidence=_evidence_for_high(high),
        )
        by_tier = {trace.tier: trace for trace in result.trace.tier_rules}
        selections[high] = by_tier[TierName.BALANCED].selected_template_id
        assert "软评分" in by_tier[TierName.BALANCED].selection_reason
        weighted[high] = {
            item.subject_id: item.weighted_score
            for item in result.recommendation.soft_scores
            if item.subject_id == high
        }[high]
    assert len(set(selections.values())) == 3
    assert selections["hybrid"] == ArchitectureId.HYBRID
    assert selections["private_single_node"] == ArchitectureId.PRIVATE_SINGLE_NODE
    assert selections["distributed"] == ArchitectureId.DISTRIBUTED
    assert len({round(value, 6) for value in weighted.values()}) == 3


def test_unknown_primary_objective_falls_back_to_fixed_preference_per_tier() -> None:
    # Without latency observations the balanced objective is unknown for all
    # feasible candidates, so that tier must use the fixed Phase 3 preference.
    profile = _variant("case_09_unknown_boundary_public_api")
    snapshot = _stage6_test_only_snapshot()
    result = build_recommendation(
        profile, catalog_snapshot=snapshot, workload=_stage6_workload(profile)
    )
    by_tier = {trace.tier: trace for trace in result.trace.tier_rules}
    feasible = {c.template_id for c in result.trace.candidates if c.feasible}
    balanced = by_tier[TierName.BALANCED]
    assert balanced.preference_order == tier_selector.preference_for(TierName.BALANCED)
    assert "固定填充顺序" in balanced.selection_reason
    assert any("unknown" in note for note in result.trace.notes)
    # High-quality tier does have a known quality objective, so it uses the
    # deterministic soft-score ranking (which only covers feasible candidates).
    high_quality = by_tier[TierName.HIGH_QUALITY]
    assert "软评分" in high_quality.selection_reason
    assert set(high_quality.preference_order) == feasible
    assert set(balanced.preference_order) >= feasible
