"""End-to-end hard assertions for the ten standard cases (11 variants).

Every variant is executed through the real recommendation engine built from the
checked-in case/rule/architecture snapshots.  The expected files are read as-is
and are never rewritten or relaxed; soft preferences are only recorded here and
are explicitly *not* part of formal scoring in phase 3.

The actual assertion semantics live in
``tests/cases/test_recommendation_assertions.py`` (see the docstring at the top
of ``app/schemas/cases.py``), so the checks are independent of the engine.
"""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass

import pytest

from app.schemas.cases import CaseScenarioCode, HardAssertions, ResolvedCaseVariant
from app.schemas.recommendation import CostStatus, Recommendation, RecommendationStatus
from app.schemas.recommendation_trace import RecommendationTrace
from app.services.case_loader import load_case_bundles
from app.services.catalog_loader import load_architectures, load_rule_catalogs
from app.services.recommendation_engine import RecommendationResult, build_recommendation
from tests.cases.helpers import ALL_CASE_IDS, CASE_01, CASE_02, CASE_03, CASE_08, CASE_10
from tests.cases.test_recommendation_assertions import (
    HardAssertionError,
    verify_capability_upgrades,
    verify_cost_placeholders,
    verify_exclusion_traceability,
    verify_hard_assertions,
    verify_rule_trace,
)

_BUNDLES = load_case_bundles()
_VARIANTS: tuple[tuple[str, ResolvedCaseVariant], ...] = tuple(
    (bundle.case_id, variant) for bundle in _BUNDLES for variant in bundle.variants
)
_VARIANT_IDS = [f"{case_id}::{variant.variant_id}" for case_id, variant in _VARIANTS]
_VARIANT_PARAMS = [pytest.param(case_id, variant.variant_id, id=variant_key) for (case_id, variant), variant_key in zip(_VARIANTS, _VARIANT_IDS)]


@dataclass(frozen=True)
class _Executed:
    case_id: str
    variant: ResolvedCaseVariant
    result: RecommendationResult

    @property
    def rec(self) -> Recommendation:
        return self.result.recommendation

    @property
    def trace(self) -> RecommendationTrace:
        return self.result.trace

    @property
    def hard(self) -> HardAssertions:
        return self.variant.hard_assertions


@pytest.fixture(scope="module")
def catalogs():
    return load_rule_catalogs()


@pytest.fixture(scope="module")
def templates():
    return load_architectures()


@pytest.fixture(scope="module")
def executed() -> dict[tuple[str, str], _Executed]:
    """Run every variant exactly once through the real recommendation engine."""

    run: dict[tuple[str, str], _Executed] = {}
    for case_id, variant in _VARIANTS:
        result = build_recommendation(variant.input)
        run[(case_id, variant.variant_id)] = _Executed(case_id, variant, result)
    return run


def _variant_of(case_id: str, variant_id: str) -> ResolvedCaseVariant:
    for bundle in _BUNDLES:
        if bundle.case_id != case_id:
            continue
        for candidate in bundle.variants:
            if candidate.variant_id == variant_id:
                return candidate
    raise AssertionError(f"variant {case_id}::{variant_id} not found")


def _canonical(model) -> str:
    return json.dumps(model.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def test_case_library_covers_ten_cases_and_eleven_variants() -> None:
    assert tuple(bundle.case_id for bundle in _BUNDLES) == ALL_CASE_IDS
    assert len(_BUNDLES) == 10
    assert len(_VARIANTS) == 11
    assert len(_VARIANT_IDS) == 11
    assert sorted(variant_id for case_id, variant_id in ((c, v.variant_id) for c, v in _VARIANTS) if case_id == CASE_10) == [
        "hard_budget_no_candidate",
        "severe_missing_information",
    ]
    assert len({case_id for case_id, _ in _VARIANTS}) == 10


def test_all_eleven_scenarios_are_actually_exercised() -> None:
    scenarios = {entry.variant.scenario.value for entry in _build_all()}
    assert scenarios == {code.value for code in CaseScenarioCode}
    assert len(scenarios) == 11


def _build_all() -> list[_Executed]:
    return [_Executed(case_id, variant, build_recommendation(variant.input)) for case_id, variant in _VARIANTS]


def test_all_ten_cases_and_eleven_variants_are_executed(executed) -> None:
    assert set(executed) == {(case_id, variant.variant_id) for case_id, variant in _VARIANTS}
    assert len(executed) == 11
    assert {case_id for case_id, _ in executed} == set(ALL_CASE_IDS)
    case_10 = sorted(variant_id for case_id, variant_id in executed if case_id == CASE_10)
    assert case_10 == ["hard_budget_no_candidate", "severe_missing_information"]
    # Every run produces both deliverables and a non-empty trace.
    for entry in executed.values():
        assert entry.rec.tiers
        assert entry.rec.trace_id == entry.trace.trace_id
        assert entry.trace.rule_evaluations
        assert entry.trace.candidates


# -- hard assertions, one parametrized test per variant ---------------------


@pytest.mark.parametrize("case_id,variant_id", _VARIANT_PARAMS)
def test_case_passes_hard_assertions(executed, catalogs, templates, case_id, variant_id) -> None:
    entry = executed[(case_id, variant_id)]
    notes = verify_hard_assertions(
        entry.hard, entry.rec, entry.trace, catalogs=catalogs, templates=templates
    )
    assert notes, "hard assertion checker must report what it verified"
    # Exactly the 11 variants exist; run the checks explicitly for both case_10 variants.
    assert entry.variant.scenario.value in {code.value for code in CaseScenarioCode}


@pytest.mark.parametrize("case_id,variant_id", _VARIANT_PARAMS)
def test_case_rule_trace_matches_catalog_snapshots(executed, catalogs, templates, case_id, variant_id) -> None:
    entry = executed[(case_id, variant_id)]
    notes = verify_rule_trace(entry.trace, catalogs=catalogs, templates=templates)
    assert notes


@pytest.mark.parametrize("case_id,variant_id", _VARIANT_PARAMS)
def test_case_exclusion_reasons_are_traceable_to_rules(executed, catalogs, case_id, variant_id) -> None:
    entry = executed[(case_id, variant_id)]
    notes = verify_exclusion_traceability(entry.rec, entry.trace, catalogs=catalogs)
    assert notes


@pytest.mark.parametrize("case_id,variant_id", _VARIANT_PARAMS)
def test_case_capability_upgrades_have_trigger_rules_and_reason(executed, catalogs, templates, case_id, variant_id) -> None:
    entry = executed[(case_id, variant_id)]
    notes = verify_capability_upgrades(
        entry.rec, entry.trace, catalogs=catalogs, templates=templates
    )
    assert notes


@pytest.mark.parametrize("case_id,variant_id", _VARIANT_PARAMS)
def test_case_cost_and_resource_placeholders_stay_unknown(executed, case_id, variant_id) -> None:
    entry = executed[(case_id, variant_id)]
    notes = verify_cost_placeholders(entry.rec, entry.trace)
    assert notes


@pytest.mark.parametrize("case_id,variant_id", _VARIANT_PARAMS)
def test_required_rule_triggers_are_validated_including_empty_evidence(executed, case_id, variant_id) -> None:
    entry = executed[(case_id, variant_id)]
    evaluations = {evaluation.rule_id: evaluation for evaluation in entry.trace.rule_evaluations}
    for trigger in entry.hard.required_rule_triggers:
        evaluation = evaluations.get(trigger.rule_id)
        assert evaluation is not None, f"{case_id}::{variant_id}: {trigger.rule_id} missing from rule trace"
        assert evaluation.rule_version == trigger.rule_version
        assert evaluation.triggered is True, (
            f"{case_id}::{variant_id}: required rule {trigger.rule_id} did not fire in the rule trace"
        )
        if not trigger.evidence:
            # Empty evidence is proven by the rule trace firing above.
            continue
        for channel in trigger.evidence:
            if channel == "excluded_options":
                assert any(
                    option.rule_id == trigger.rule_id and option.rule_version == trigger.rule_version
                    for option in entry.rec.excluded_options
                ), f"{case_id}::{variant_id}: {trigger.rule_id} has no excluded_options evidence"
            elif channel == "no_solution_reasons":
                reasons = entry.rec.no_solution.reasons if entry.rec.no_solution is not None else []
                assert any(
                    reason.rule is not None
                    and reason.rule.rule_id == trigger.rule_id
                    and reason.rule.rule_version == trigger.rule_version
                    for reason in reasons
                ), f"{case_id}::{variant_id}: {trigger.rule_id} has no no_solution_reasons evidence"
            elif channel == "risk_rule_refs":
                assert any(
                    ref.rule_id == trigger.rule_id and ref.rule_version == trigger.rule_version
                    for risk in entry.rec.risks
                    for ref in risk.rule_refs
                ), f"{case_id}::{variant_id}: {trigger.rule_id} has no risk_rule_refs evidence"
            else:
                raise AssertionError(f"unsupported evidence channel {channel!r}")


def test_standard_cases_exercise_channel_and_empty_evidence_forms() -> None:
    triggers = [
        (case_id, variant.variant_id, trigger)
        for case_id, variant in _VARIANTS
        for trigger in variant.hard_assertions.required_rule_triggers
    ]
    forms = {tuple(trigger.evidence) for _, _, trigger in triggers}
    assert ("excluded_options",) in forms
    assert () in forms
    empty = [(case_id, variant_id, trigger.rule_id) for case_id, variant_id, trigger in triggers if not trigger.evidence]
    assert empty, "empty-evidence rule triggers must be exercised and verified through the rule trace"
    assert any(case_id == CASE_10 and variant_id == "severe_missing_information" for case_id, variant_id, _ in empty)
    assert any(case_id == CASE_02 for case_id, _, _ in triggers)


def test_no_solution_and_risk_evidence_channels_are_verified(executed) -> None:
    """The standard expected files declare only excluded_options and empty
    evidence, so the other two documented channels are exercised directly
    against real engine output using synthetic HardAssertions copies."""
    no_solution_entry = executed[(CASE_02, "default")]
    assert no_solution_entry.rec.no_solution is not None
    no_solution_trigger = next(
        trigger
        for trigger in no_solution_entry.hard.required_rule_triggers
        if trigger.rule_id == "block_public_llm_for_private_data"
    ).model_copy(update={"evidence": ["no_solution_reasons"]})
    verify_hard_assertions(
        no_solution_entry.hard.model_copy(update={"required_rule_triggers": [no_solution_trigger]}),
        no_solution_entry.rec,
        no_solution_entry.trace,
    )
    wrong_channel = no_solution_trigger.model_copy(update={"evidence": ["risk_rule_refs"]})
    with pytest.raises(HardAssertionError, match="risk_rule_refs"):
        verify_hard_assertions(
            no_solution_entry.hard.model_copy(update={"required_rule_triggers": [wrong_channel]}),
            no_solution_entry.rec,
            no_solution_entry.trace,
        )

    risk_entry = executed[(CASE_08, "default")]
    risk_trigger = next(
        trigger
        for trigger in risk_entry.hard.required_rule_triggers
        if trigger.rule_id == "require_high_risk_safeguards"
    ).model_copy(update={"evidence": ["risk_rule_refs"]})
    verify_hard_assertions(
        risk_entry.hard.model_copy(update={"required_rule_triggers": [risk_trigger]}),
        risk_entry.rec,
        risk_entry.trace,
    )
    wrong_channel = risk_trigger.model_copy(update={"evidence": ["excluded_options"]})
    with pytest.raises(HardAssertionError, match="excluded_options"):
        verify_hard_assertions(
            risk_entry.hard.model_copy(update={"required_rule_triggers": [wrong_channel]}),
            risk_entry.rec,
            risk_entry.trace,
        )


# -- determinism ------------------------------------------------------------


@pytest.mark.parametrize("case_id,variant_id", _VARIANT_PARAMS)
def test_same_input_and_snapshots_repeat_identical_result(case_id, variant_id) -> None:
    variant = _variant_of(case_id, variant_id)
    run_a = build_recommendation(
        variant.input, catalogs=load_rule_catalogs(), templates=load_architectures()
    )
    run_b = build_recommendation(
        variant.input, catalogs=load_rule_catalogs(), templates=load_architectures()
    )
    run_default = build_recommendation(variant.input)

    for field_name in ("recommendation", "trace"):
        value_a = getattr(run_a, field_name)
        value_b = getattr(run_b, field_name)
        value_default = getattr(run_default, field_name)
        assert value_a.model_dump_json() == value_b.model_dump_json(), (
            f"{case_id}::{variant_id}: {field_name} JSON differs between identical runs"
        )
        assert value_a.model_dump_json() == value_default.model_dump_json(), (
            f"{case_id}::{variant_id}: {field_name} depends on how the snapshots were loaded"
        )
        assert _canonical(value_a) == _canonical(value_b), (
            f"{case_id}::{variant_id}: canonical {field_name} JSON differs between identical runs"
        )

    assert run_a.recommendation.id == run_b.recommendation.id
    assert run_a.recommendation.trace_id == run_b.recommendation.trace_id
    assert run_a.recommendation.created_at == run_b.recommendation.created_at
    assert run_a.trace.trace_id == run_b.trace.trace_id
    assert run_a.trace.rule_set_id == run_b.trace.rule_set_id
    assert run_a.trace.rule_evaluations == run_b.trace.rule_evaluations
    assert run_a.trace.candidates == run_b.trace.candidates
    assert run_a.trace.confirmations == run_b.trace.confirmations
    assert run_a.recommendation.tiers == run_b.recommendation.tiers
    assert run_a.recommendation.risks == run_b.recommendation.risks
    assert run_a.recommendation.excluded_options == run_b.recommendation.excluded_options
    assert run_a.recommendation.required_confirmations == run_b.recommendation.required_confirmations
    assert run_a.recommendation.no_solution == run_b.recommendation.no_solution
    assert run_a.trace.final_status == run_b.trace.final_status
    assert run_a.trace.confidence == run_b.trace.confidence


# -- soft preferences: recorded, not scored ---------------------------------


def test_soft_preferences_are_recorded_but_not_part_of_formal_scoring(executed) -> None:
    recorded: dict[str, dict] = {}
    absent_reasons: dict[str, str] = {}
    for (case_id, variant_id), entry in executed.items():
        key = f"{case_id}::{variant_id}"
        preferences = entry.variant.soft_preferences
        if preferences is None:
            reason = entry.variant.soft_preferences_absent_reason
            assert reason is not None and str(reason).strip(), f"{key}: missing soft_preferences_absent_reason"
            absent_reasons[key] = str(reason)
        else:
            payload = preferences.model_dump(mode="json")
            assert payload["rationale"]
            assert payload["dimension_weights"]
            recorded[key] = payload
    assert len(recorded) == 8
    assert len(absent_reasons) == 3
    assert any("case_02" in key for key in absent_reasons)
    assert sum(1 for key in absent_reasons if "case_10" in key) == 2

    # Phase 3 must not accept the profile soft preferences, and no Phase 6
    # soft-score profile may appear unless the optional cost/scoring snapshot
    # is supplied.  The Phase 6 contract only adds one optional ``soft_scores``
    # field (append-only) to Recommendation / RecommendationTrace.
    for model in (Recommendation, RecommendationTrace):
        soft_fields = {
            name
            for name in model.model_fields
            if any(term in name.lower() for term in ("soft", "preference", "weight"))
        }
        assert soft_fields <= {"soft_scores"}, (
            f"{model.__name__} carries unexpected soft-preference scoring fields: {soft_fields}"
        )
        assert model.model_fields["soft_scores"].default_factory is not None or (
            model.model_fields["soft_scores"].default in ((), [], None)
        ), f"{model.__name__}.soft_scores must be optional"
    parameters = inspect.signature(build_recommendation).parameters
    assert not [
        name
        for name in parameters
        if any(term in name.lower() for term in ("soft", "preference", "weight"))
    ], "build_recommendation must not accept soft preferences"
    forbidden_payload_keys = (
        "soft_preferences",
        "dimension_weights",
        "preferred_tier_order",
        "preferred_architecture_order",
        "preference_score",
    )
    for key, entry in executed.items():
        payload = json.dumps(entry.rec.model_dump(mode="json"), ensure_ascii=False) + json.dumps(
            entry.trace.model_dump(mode="json"), ensure_ascii=False
        )
        for marker in forbidden_payload_keys:
            assert marker not in payload, f"{key}: soft preference marker {marker!r} leaked into the result"
        assert entry.rec.soft_scores == []
        assert entry.trace.soft_scores == ()


# -- negative controls: the hard-assertion checker is not vacuous ------------


def test_hard_assertion_checker_rejects_violations(executed) -> None:
    # case_03 carries both forbidden rule ids and required rule triggers with
    # excluded_options evidence, so all three negative controls apply.
    entry = executed[(CASE_03, "default")]
    hard = entry.hard
    rec = entry.rec
    trace = entry.trace

    # 1. A disallowed status must fail (pick one that case_03 does not allow).
    allowed = {getattr(status, "value", status) for status in hard.allowed_statuses}
    disallowed = next(status for status in RecommendationStatus if status.value not in allowed)
    bad_status = rec.model_copy(update={"status": disallowed})
    with pytest.raises(HardAssertionError, match="allowed_statuses"):
        verify_hard_assertions(hard, bad_status, trace)

    # 2. A forbidden rule firing must fail.
    forbidden_rule_id = hard.forbidden_rule_ids[0]
    bad_evaluations = tuple(
        evaluation.model_copy(update={"triggered": True})
        if evaluation.rule_id == forbidden_rule_id
        else evaluation
        for evaluation in trace.rule_evaluations
    )
    bad_trace = trace.model_copy(update={"rule_evaluations": bad_evaluations})
    with pytest.raises(HardAssertionError, match="forbidden rule"):
        verify_hard_assertions(hard, rec, bad_trace)

    # 3. Removing excluded_options evidence for a required fired rule must fail.
    required_with_evidence = next(
        trigger for trigger in hard.required_rule_triggers if trigger.evidence
    )
    bad_exclusions = [
        option
        for option in rec.excluded_options
        if not (
            option.rule_id == required_with_evidence.rule_id
            and option.rule_version == required_with_evidence.rule_version
        )
    ]
    bad_rec = rec.model_copy(update={"excluded_options": bad_exclusions})
    with pytest.raises(
        HardAssertionError, match=f"required rule {required_with_evidence.rule_id}.*excluded_options evidence"
    ):
        verify_hard_assertions(hard, bad_rec, trace)


def test_cost_placeholder_checker_rejects_definite_amounts(executed) -> None:
    entry = executed[(CASE_01, "default")]
    tier = next(item for item in entry.rec.tiers if item.status.value == "generated")
    assert tier.solution is not None
    estimate = tier.solution.cost_estimate
    assert estimate is not None
    amount = estimate.one_time.amount.model_copy(update={"lower": 1.0, "lower_inclusive": True})
    definite_estimate = estimate.model_copy(
        update={"one_time": estimate.one_time.model_copy(update={"amount": amount})}
    )
    bad_solution = tier.solution.model_copy(update={"cost_estimate": definite_estimate})
    bad_tier = tier.model_copy(update={"solution": bad_solution})
    bad_tiers = [bad_tier if item is tier else item for item in entry.rec.tiers]
    bad_rec = entry.rec.model_copy(update={"tiers": bad_tiers})
    with pytest.raises(HardAssertionError, match="must stay null"):
        verify_cost_placeholders(bad_rec, entry.trace)


def test_cost_placeholder_checker_rejects_money_and_capacity_claims(executed) -> None:
    entry = executed[(CASE_01, "default")]
    bad_rec = entry.rec.model_copy(
        update={"assumptions": list(entry.rec.assumptions) + ["该方案免费，只需 8 张 GPU 卡，显存 80GB。"]}
    )
    with pytest.raises(HardAssertionError, match="money claim"):
        verify_cost_placeholders(bad_rec, entry.trace)
    with pytest.raises(HardAssertionError, match="capacity/performance figure"):
        verify_cost_placeholders(bad_rec, entry.trace)


def test_cost_unknown_required_hard_assertion_is_evaluated(executed) -> None:
    # No checked-in variant sets this flag, so exercise the documented branch
    # directly on case_01's model output (the expected file is unchanged).
    entry = executed[(CASE_01, "default")]
    hard = entry.hard.model_copy(update={"cost_unknown_required": True})
    verify_hard_assertions(hard, entry.rec, entry.trace)

    def mark_estimated(tier):
        if tier.status.value != "generated" or tier.solution is None or tier.solution.cost_estimate is None:
            return tier
        estimate = tier.solution.cost_estimate.model_copy(update={"status": CostStatus.ESTIMATED})
        solution = tier.solution.model_copy(update={"cost_estimate": estimate})
        return tier.model_copy(update={"solution": solution})

    bad_rec = entry.rec.model_copy(update={"tiers": [mark_estimated(tier) for tier in entry.rec.tiers]})
    with pytest.raises(HardAssertionError, match="cost_unknown_required"):
        verify_hard_assertions(hard, bad_rec, entry.trace)
