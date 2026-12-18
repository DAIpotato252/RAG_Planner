"""Stage 6 budget assessment integration in the recommendation flow.

The recommendation engine maps ``CompanyProfile.budget_preferences`` into
``CostBudget`` entries so every cost-aware solution carries deterministic
``CostEstimate.budget_assessments``.  These tests cover hard caps (within /
crosses / exceeds), soft caps, unknown costs, unknown budget amounts, unknown
hard-cap flags and the no-snapshot fallback.  Prices come only from the
test-only fixture catalogs under ``tests/fixtures/stage6/test_only_catalogs``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.schemas.company_profile import CompanyProfile
from app.schemas.recommendation import BudgetStatus, CostStatus, TierName
from app.schemas.common import ValueStatus
from app.schemas.workload_profile import (
    DerivedEstimate,
    ValueRange,
    WorkloadProfileResult,
)
from app.services.case_loader import load_case_bundle
from app.services.catalog_loader import build_catalog_snapshot
from app.services.recommendation_engine import build_recommendation
from app.services.workload_profiling import profile_company_profile

_TEST_ONLY_ROOT = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "stage6"
    / "test_only_catalogs"
)


def _snapshot():
    return build_catalog_snapshot(
        _TEST_ONLY_ROOT,
        snapshot_id="catalog-snapshot-test-only",
        created_at="2026-12-16T00:00:00Z",
        trace_id="trace-test-only",
    )


def _base_profile() -> CompanyProfile:
    return load_case_bundle("case_01_low_risk_low_load_low_budget").variants[0].input


def _known(estimate: DerivedEstimate, lower: float, upper: float) -> DerivedEstimate:
    data = estimate.model_dump()
    data["value_status"] = "known"
    data["value_range"] = ValueRange(lower=lower, upper=upper).model_dump()
    return DerivedEstimate.model_validate(data)


def _known_workload(profile: CompanyProfile) -> WorkloadProfileResult:
    """Profiling result with known request/token volumes (test-only setup).

    Standard cases intentionally leave retrieval / LLM token lines unknown, so
    the budget verdicts are exercised here with explicitly known derived
    quantities rather than by weakening unknown semantics.
    """

    workload = profile_company_profile(profile)
    request_volume = workload.request_volume.model_copy(
        update={
            "monthly_requests": _known(
                workload.request_volume.monthly_requests, 1000, 1000
            )
        }
    )
    tokens = workload.tokens.model_copy(
        update={
            "monthly_input_tokens": _known(
                workload.tokens.monthly_input_tokens, 1_000_000, 1_000_000
            ),
            "monthly_output_tokens": _known(
                workload.tokens.monthly_output_tokens, 100_000, 100_000
            ),
        }
    )
    return WorkloadProfileResult.model_validate(
        workload.model_copy(
            update={"request_volume": request_volume, "tokens": tokens}
        ).model_dump(mode="json")
    )


def _with_budget(profile: CompanyProfile, **updates) -> CompanyProfile:
    prefs = profile.budget_preferences
    one_time = updates.pop("one_time_budget", prefs.one_time_budget)
    monthly = updates.pop("monthly_budget", prefs.monthly_budget)
    if isinstance(one_time, tuple):
        one_time = prefs.one_time_budget.model_copy(
            update={
                "preset": None,
                "lower": one_time[0],
                "upper": one_time[1],
                "lower_inclusive": True,
                "upper_inclusive": True,
            }
        )
    if isinstance(monthly, tuple):
        monthly = prefs.monthly_budget.model_copy(
            update={
                "preset": None,
                "lower": monthly[0],
                "upper": monthly[1],
                "lower_inclusive": True,
                "upper_inclusive": True,
            }
        )
    preferences = prefs.model_copy(
        update={"one_time_budget": one_time, "monthly_budget": monthly, **updates}
    )
    return CompanyProfile.model_validate(
        profile.model_copy(update={"budget_preferences": preferences}).model_dump(
            mode="json"
        )
    )


def _unknown_monthly(profile: CompanyProfile) -> CompanyProfile:
    prefs = profile.budget_preferences
    monthly = prefs.monthly_budget.model_copy(
        update={
            "value_status": ValueStatus.UNKNOWN,
            "preset": None,
            "lower": None,
            "upper": None,
            "lower_inclusive": False,
            "upper_inclusive": False,
        }
    )
    preferences = prefs.model_copy(update={"monthly_budget": monthly})
    return CompanyProfile.model_validate(
        profile.model_copy(update={"budget_preferences": preferences}).model_dump(
            mode="json"
        )
    )


def _solutions(result):
    return [
        tier.solution
        for tier in result.recommendation.tiers
        if tier.solution is not None
    ]


def _assessments(result):
    return {
        str(sol.architecture_template_id): {
            item.name: item for item in sol.cost_estimate.budget_assessments
        }
        for sol in _solutions(result)
    }


def test_hard_budget_within_is_satisfied_for_every_solution() -> None:
    profile = _with_budget(
        _base_profile(), one_time_budget=(100.0, 200.0), monthly_budget=(2000.0, 3000.0)
    )
    result = build_recommendation(
        profile,
        catalog_snapshot=_snapshot(),
        workload=_known_workload(profile),
    )
    assessments = _assessments(result)
    assert assessments, "expected generated solutions with cost estimates"
    for by_name in assessments.values():
        assert set(by_name) == {"one_time_budget", "monthly_budget"}
        for item in by_name.values():
            assert item.is_hard_cap is True
            assert item.status is BudgetStatus.WITHIN
            assert item.satisfied is True
            assert item.overspend_risk is False
        # cost upper bounds are really <= budget lower bounds (not fabricated).
        one = by_name["one_time_budget"]
        assert one.cost.upper is not None and one.budget.lower is not None
        assert one.cost.upper <= one.budget.lower
        monthly = by_name["monthly_budget"]
        assert monthly.cost.upper is not None and monthly.budget.lower is not None
        assert monthly.cost.upper <= monthly.budget.lower
        assert monthly.cost.lower == pytest.approx(502.9)
        assert monthly.cost.upper == pytest.approx(1006.012775)


def test_default_hard_budget_crossing_range_is_not_satisfied() -> None:
    profile = _base_profile()
    result = build_recommendation(
        profile,
        catalog_snapshot=_snapshot(),
        workload=_known_workload(profile),
    )
    assessments = _assessments(result)
    assert assessments
    for by_name in assessments.values():
        monthly = by_name["monthly_budget"]
        # Cost 502.9..1006.012775 partially overlaps budget 0..5000.
        assert monthly.is_hard_cap is True
        assert monthly.status is BudgetStatus.CROSSES
        assert monthly.satisfied is False
        assert monthly.overspend_risk is True


def test_hard_budget_exceeded_is_not_satisfied() -> None:
    profile = _with_budget(
        _base_profile(), one_time_budget=(100.0, 200.0), monthly_budget=(100.0, 200.0)
    )
    result = build_recommendation(
        profile,
        catalog_snapshot=_snapshot(),
        workload=_known_workload(profile),
    )
    assessments = _assessments(result)
    assert assessments
    for by_name in assessments.values():
        monthly = by_name["monthly_budget"]
        assert monthly.cost.lower is not None and monthly.budget.upper is not None
        assert monthly.cost.lower > monthly.budget.upper
        assert monthly.status is BudgetStatus.EXCEEDS
        assert monthly.satisfied is False
        assert monthly.overspend_risk is True
        assert by_name["one_time_budget"].satisfied is True


def test_soft_budget_keeps_candidate_and_flags_overspend_risk() -> None:
    profile = _with_budget(
        _base_profile(),
        budget_is_hard_cap=False,
        one_time_budget=(100.0, 200.0),
        monthly_budget=(100.0, 200.0),
    )
    result = build_recommendation(
        profile,
        catalog_snapshot=_snapshot(),
        workload=_known_workload(profile),
    )
    solutions = _solutions(result)
    assert solutions, "soft budget must never exclude a candidate"
    assessments = _assessments(result)
    for sol in solutions:
        by_name = assessments[str(sol.architecture_template_id)]
        monthly = by_name["monthly_budget"]
        assert monthly.is_hard_cap is False
        assert monthly.status is BudgetStatus.EXCEEDS
        assert monthly.satisfied is False
        assert monthly.overspend_risk is True
        assert "soft" in monthly.message.lower() or "overspend" in monthly.message.lower()
    assert all(
        option.reason_code.value != "budget_exceeded"
        for option in result.recommendation.excluded_options
    )


def test_unknown_cost_is_never_satisfied_even_with_known_budget() -> None:
    profile = load_case_bundle("case_09_unknown_boundary_public_api").variants[0].input
    result = build_recommendation(
        profile,
        catalog_snapshot=_snapshot(),
        workload=profile_company_profile(profile),
    )
    solutions = _solutions(result)
    assert solutions
    for sol in solutions:
        estimate = sol.cost_estimate
        assert estimate.status is CostStatus.UNKNOWN
        assert estimate.one_time.amount.value_status.value == "unknown"
        assert estimate.one_time.amount.lower is None
        assert estimate.monthly.amount.lower is None
        for item in estimate.budget_assessments:
            assert item.status is BudgetStatus.COST_UNKNOWN
            assert item.satisfied is False
            assert item.overspend_risk is True


def test_unknown_budget_amount_is_budget_unknown_not_zero() -> None:
    profile = _unknown_monthly(
        _with_budget(_base_profile(), one_time_budget=(100.0, 200.0))
    )
    result = build_recommendation(
        profile,
        catalog_snapshot=_snapshot(),
        workload=_known_workload(profile),
    )
    assessments = _assessments(result)
    assert assessments
    for by_name in assessments.values():
        one = by_name["one_time_budget"]
        assert one.status is BudgetStatus.WITHIN
        assert one.satisfied is True
        monthly = by_name["monthly_budget"]
        assert monthly.budget.value_status.value == "unknown"
        assert monthly.budget.lower is None and monthly.budget.upper is None
        assert monthly.status is BudgetStatus.BUDGET_UNKNOWN
        assert monthly.satisfied is False
        assert monthly.overspend_risk is True
    codes = {c.code for c in result.recommendation.required_confirmations}
    assert "unknown_budget_boundary_confirmation" in codes


def test_unknown_hard_cap_flag_builds_no_assessment_and_keeps_confirmation() -> None:
    profile = _with_budget(_base_profile(), budget_is_hard_cap="unknown")
    result = build_recommendation(
        profile,
        catalog_snapshot=_snapshot(),
        workload=_known_workload(profile),
    )
    solutions = _solutions(result)
    assert solutions
    for sol in solutions:
        assert sol.cost_estimate.budget_assessments == []
    codes = {c.code for c in result.recommendation.required_confirmations}
    assert "unknown_budget_boundary_confirmation" in codes


def test_phase3_fallback_without_snapshot_has_no_budget_assessment() -> None:
    profile = _with_budget(
        _base_profile(), one_time_budget=(100.0, 200.0), monthly_budget=(2000.0, 3000.0)
    )
    result = build_recommendation(profile)
    solutions = _solutions(result)
    assert solutions
    for sol in solutions:
        assert sol.cost_estimate.budget_assessments == []
        assert sol.cost_estimate.price_snapshot_id == "price_snapshot_phase3_unknown"


def test_budget_assessment_is_deterministic_and_traceable() -> None:
    profile = _with_budget(
        _base_profile(), one_time_budget=(100.0, 200.0), monthly_budget=(2000.0, 3000.0)
    )
    workload = _known_workload(profile)
    snapshot = _snapshot()
    first = build_recommendation(profile, catalog_snapshot=snapshot, workload=workload)
    second = build_recommendation(profile, catalog_snapshot=snapshot, workload=workload)
    assert first.recommendation.model_dump(mode="json") == second.recommendation.model_dump(
        mode="json"
    )
    for sol in _solutions(first):
        for item in sol.cost_estimate.budget_assessments:
            assert item.message.strip()
            assert item.budget.currency.code is not None
            assert item.cost.currency.code is not None
    # Budget assumptions from the mapping are recorded on the trace/estimate.
    assumptions = "\n".join(
        line
        for sol in _solutions(first)
        for line in (sol.assumptions or ())
    )
    assert "预算" in assumptions
