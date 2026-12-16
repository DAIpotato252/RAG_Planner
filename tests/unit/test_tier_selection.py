"""Unit tests for the deterministic three-tier selector."""

from __future__ import annotations

import pytest

from app.schemas.architectures import ArchitectureId
from app.schemas.recommendation import ExclusionReasonCode, TierGenerationStatus, TierName
from app.schemas.recommendation_trace import CandidateTrace, CandidateViolationTrace
from app.schemas.rules import TierRule
from app.services.catalog_loader import load_rule_catalogs
from app.services.tier_selector import (
    FILL_ORDER,
    TIER_ARCHITECTURE_PREFERENCE,
    TierSelectionError,
    preference_for,
    select_tiers,
)


def _tier_rules() -> tuple[TierRule, ...]:
    catalogs = load_rule_catalogs()
    return tuple(
        rule
        for rule in catalogs.recommendations.rules
        if rule.kind == "tier_definition"
    )


def _candidate(
    template_id: ArchitectureId,
    *,
    feasible: bool = True,
    reason: ExclusionReasonCode = ExclusionReasonCode.GPU_UNAVAILABLE,
) -> CandidateTrace:
    violations = ()
    if not feasible:
        violations = (
            CandidateViolationTrace(
                rule_id="exclude_local_inference_without_gpu",
                rule_version="1.0.0",
                rule_kind="hard_constraint",
                reason_code=reason,
                message="模板之外的条件不满足，无法生成该候选。",
                unlock_conditions=("补齐前置条件后重新评估。",),
            ),
        )
    return CandidateTrace(
        template_id=template_id,
        template_version="1.0.0",
        deployment_form="synthetic",
        feasible=feasible,
        component_ids=(),
        capabilities=(),
        required_capabilities=(),
        violations=violations,
    )


def _all(feasible: set[ArchitectureId] | None = None) -> list[CandidateTrace]:
    if feasible is None:
        feasible = set(ArchitectureId)
    return [
        _candidate(template_id, feasible=template_id in feasible)
        for template_id in (
            ArchitectureId.LIGHTWEIGHT_API,
            ArchitectureId.PRIVATE_SINGLE_NODE,
            ArchitectureId.HYBRID,
            ArchitectureId.DISTRIBUTED,
        )
    ]


def _by_tier(traces):
    return {trace.tier: trace for trace in traces}


def test_fill_order_is_fixed_balanced_high_quality_economic() -> None:
    assert FILL_ORDER == (
        TierName.BALANCED,
        TierName.HIGH_QUALITY,
        TierName.ECONOMIC,
    )


def test_tier_preferences_are_fixed_per_tier() -> None:
    assert preference_for(TierName.BALANCED) == (
        ArchitectureId.LIGHTWEIGHT_API,
        ArchitectureId.HYBRID,
        ArchitectureId.PRIVATE_SINGLE_NODE,
        ArchitectureId.DISTRIBUTED,
    )
    assert preference_for(TierName.ECONOMIC) == preference_for(TierName.BALANCED)
    assert preference_for(TierName.HIGH_QUALITY) == (
        ArchitectureId.PRIVATE_SINGLE_NODE,
        ArchitectureId.DISTRIBUTED,
        ArchitectureId.HYBRID,
        ArchitectureId.LIGHTWEIGHT_API,
    )


def test_all_four_feasible_selects_without_reuse_in_fill_order() -> None:
    traces = select_tiers(_all(), _tier_rules())
    assert [trace.fill_order for trace in traces] == [0, 1, 2]
    assert [trace.tier for trace in traces] == list(FILL_ORDER)
    selected = [trace.selected_template_id for trace in traces]
    assert selected == [
        ArchitectureId.LIGHTWEIGHT_API,
        ArchitectureId.PRIVATE_SINGLE_NODE,
        ArchitectureId.HYBRID,
    ]
    assert len(set(selected)) == 3
    assert all(trace.status is TierGenerationStatus.GENERATED for trace in traces)
    assert all(trace.unlock_conditions == () for trace in traces)


def test_only_one_feasible_distributed_generates_only_balanced() -> None:
    traces = select_tiers(
        _all({ArchitectureId.DISTRIBUTED}), _tier_rules()
    )
    by_tier = _by_tier(traces)
    assert by_tier[TierName.BALANCED].selected_template_id is ArchitectureId.DISTRIBUTED
    assert by_tier[TierName.BALANCED].status is TierGenerationStatus.GENERATED
    for tier in (TierName.HIGH_QUALITY, TierName.ECONOMIC):
        item = by_tier[tier]
        assert item.status is TierGenerationStatus.NOT_GENERATED
        assert item.selected_template_id is None
        assert item.unlock_conditions
        assert item.selection_reason
        # The single feasible candidate is never reused.
        assert ArchitectureId.DISTRIBUTED in item.preference_order
        assert item.selection_reason


def test_two_feasible_use_all_for_third_without_relaxing_constraints() -> None:
    traces = select_tiers(
        _all({ArchitectureId.LIGHTWEIGHT_API, ArchitectureId.PRIVATE_SINGLE_NODE}),
        _tier_rules(),
    )
    by_tier = _by_tier(traces)
    assert by_tier[TierName.BALANCED].selected_template_id is ArchitectureId.LIGHTWEIGHT_API
    assert (
        by_tier[TierName.HIGH_QUALITY].selected_template_id
        is ArchitectureId.PRIVATE_SINGLE_NODE
    )
    economic = by_tier[TierName.ECONOMIC]
    assert economic.status is TierGenerationStatus.NOT_GENERATED
    assert economic.selected_template_id is None
    assert economic.unlock_conditions
    assert "已用于其他档位" in economic.selection_reason
    assert any("补充更多可行架构候选" in text for text in economic.unlock_conditions)


def test_infeasible_candidates_are_never_selected() -> None:
    traces = select_tiers(
        _all({ArchitectureId.HYBRID}), _tier_rules()
    )
    by_tier = _by_tier(traces)
    assert by_tier[TierName.BALANCED].selected_template_id is ArchitectureId.HYBRID
    assert by_tier[TierName.HIGH_QUALITY].status is TierGenerationStatus.NOT_GENERATED
    assert by_tier[TierName.ECONOMIC].status is TierGenerationStatus.NOT_GENERATED
    selected = [
        trace.selected_template_id
        for trace in traces
        if trace.selected_template_id is not None
    ]
    assert set(selected) <= {ArchitectureId.HYBRID}


def test_all_infeasible_yields_no_generated_tier_and_unlock_conditions() -> None:
    traces = select_tiers(_all(set()), _tier_rules())
    for trace in traces:
        assert trace.status is TierGenerationStatus.NOT_GENERATED
        assert trace.selected_template_id is None
        assert trace.unlock_conditions
        assert "不存在满足硬约束" in trace.selection_reason


def test_trace_records_rule_identity_and_effective_rule_fields() -> None:
    rules = {rule.action.tier: rule for rule in _tier_rules()}
    traces = select_tiers(_all(), _tier_rules())
    for trace in traces:
        rule = rules[trace.tier]
        assert trace.rule_id == rule.id
        assert trace.rule_version == rule.version
        assert trace.priority == rule.priority
        assert trace.description == rule.description
        assert trace.reason == rule.reason
        assert trace.is_default == rule.action.is_default
        assert trace.optimize_order == tuple(rule.action.optimize_order)
        assert trace.precedence == tuple(rule.action.precedence)
        assert trace.preference_order == TIER_ARCHITECTURE_PREFERENCE[trace.tier]


def test_skipped_template_ids_capture_infeasible_and_used_candidates() -> None:
    traces = select_tiers(
        _all({ArchitectureId.PRIVATE_SINGLE_NODE}), _tier_rules()
    )
    by_tier = _by_tier(traces)
    balanced = by_tier[TierName.BALANCED]
    assert balanced.selected_template_id is ArchitectureId.PRIVATE_SINGLE_NODE
    assert balanced.skipped_template_ids == (
        ArchitectureId.LIGHTWEIGHT_API,
        ArchitectureId.HYBRID,
    )
    high_quality = by_tier[TierName.HIGH_QUALITY]
    assert high_quality.status is TierGenerationStatus.NOT_GENERATED
    assert high_quality.skipped_template_ids == (
        ArchitectureId.PRIVATE_SINGLE_NODE,
        ArchitectureId.DISTRIBUTED,
        ArchitectureId.HYBRID,
        ArchitectureId.LIGHTWEIGHT_API,
    )


def test_extra_unlock_conditions_are_appended_deterministically() -> None:
    traces = select_tiers(
        _all(set()),
        _tier_rules(),
        extra_unlock_conditions=("人工确认硬冲突后重新评估。", "人工确认硬冲突后重新评估。"),
    )
    assert all(
        any("人工确认硬冲突后重新评估。" in text for text in trace.unlock_conditions)
        for trace in traces
    )
    assert all(len(set(trace.unlock_conditions)) == len(trace.unlock_conditions) for trace in traces)


def test_missing_tier_rule_fails_closed() -> None:
    rules = [rule for rule in _tier_rules() if rule.action.tier != TierName.ECONOMIC]
    with pytest.raises(TierSelectionError):
        select_tiers(_all(), rules)


def test_duplicate_tier_rule_fails_closed() -> None:
    rules = list(_tier_rules())
    duplicate = [rule for rule in rules if rule.action.tier == TierName.BALANCED][0]
    with pytest.raises(TierSelectionError):
        select_tiers(_all(), [*rules, duplicate])


def test_duplicate_candidate_fails_closed() -> None:
    candidates = list(_all())
    candidates.append(candidates[0])
    with pytest.raises(TierSelectionError):
        select_tiers(candidates, _tier_rules())


def test_empty_candidates_fails_closed_without_inventing_a_tier() -> None:
    traces = select_tiers((), _tier_rules())
    assert all(trace.status is TierGenerationStatus.NOT_GENERATED for trace in traces)
    assert all(trace.selected_template_id is None for trace in traces)


# -- Phase 6: deterministic soft-score rankings --------------------------------


def test_rankings_select_by_tier_objective_without_reuse() -> None:
    rankings = {
        TierName.BALANCED: (
            ArchitectureId.HYBRID,
            ArchitectureId.DISTRIBUTED,
            ArchitectureId.LIGHTWEIGHT_API,
            ArchitectureId.PRIVATE_SINGLE_NODE,
        ),
        TierName.HIGH_QUALITY: (
            ArchitectureId.DISTRIBUTED,
            ArchitectureId.PRIVATE_SINGLE_NODE,
            ArchitectureId.HYBRID,
            ArchitectureId.LIGHTWEIGHT_API,
        ),
        TierName.ECONOMIC: (
            ArchitectureId.PRIVATE_SINGLE_NODE,
            ArchitectureId.HYBRID,
            ArchitectureId.DISTRIBUTED,
            ArchitectureId.LIGHTWEIGHT_API,
        ),
    }
    traces = select_tiers(_all(), _tier_rules(), rankings=rankings)
    by_tier = _by_tier(traces)
    # Fill order remains balanced -> high_quality -> economic.
    assert [trace.tier for trace in traces] == list(FILL_ORDER)
    assert by_tier[TierName.BALANCED].selected_template_id is ArchitectureId.HYBRID
    assert by_tier[TierName.HIGH_QUALITY].selected_template_id is ArchitectureId.DISTRIBUTED
    # PRIVATE_SINGLE_NODE was not used before economic, so economic takes it.
    assert by_tier[TierName.ECONOMIC].selected_template_id is ArchitectureId.PRIVATE_SINGLE_NODE
    selected = [trace.selected_template_id for trace in traces]
    assert len(set(selected)) == 3
    for trace in traces:
        assert trace.preference_order == rankings[trace.tier]
        assert "软评分" in trace.selection_reason
        assert "固定架构偏好" not in trace.selection_reason


def test_ranking_does_not_reuse_exhausted_candidate_or_relax_constraints() -> None:
    # Only two feasible candidates; the ranking covers exactly them.
    feasible = {ArchitectureId.PRIVATE_SINGLE_NODE, ArchitectureId.DISTRIBUTED}
    ranking = (ArchitectureId.DISTRIBUTED, ArchitectureId.PRIVATE_SINGLE_NODE)
    rankings = {
        TierName.BALANCED: ranking,
        TierName.HIGH_QUALITY: ranking,
        TierName.ECONOMIC: ranking,
    }
    traces = select_tiers(_all(feasible), _tier_rules(), rankings=rankings)
    by_tier = _by_tier(traces)
    assert by_tier[TierName.BALANCED].selected_template_id is ArchitectureId.DISTRIBUTED
    assert by_tier[TierName.HIGH_QUALITY].selected_template_id is ArchitectureId.PRIVATE_SINGLE_NODE
    economic = by_tier[TierName.ECONOMIC]
    assert economic.status is TierGenerationStatus.NOT_GENERATED
    assert economic.selected_template_id is None
    assert "不重复使用候选" in economic.selection_reason
    assert "不降低硬约束" in economic.selection_reason
    assert economic.unlock_conditions


def test_unknown_or_missing_data_ranking_falls_back_for_that_tier_only() -> None:
    ranking = (
        ArchitectureId.DISTRIBUTED,
        ArchitectureId.PRIVATE_SINGLE_NODE,
    )
    feasible = {ArchitectureId.DISTRIBUTED, ArchitectureId.PRIVATE_SINGLE_NODE}
    traces = select_tiers(
        _all(feasible),
        _tier_rules(),
        rankings={TierName.HIGH_QUALITY: ranking},
    )
    by_tier = _by_tier(traces)
    # Balanced has no ranking -> fixed Phase 3 preference (PRIVATE_SINGLE_NODE
    # before DISTRIBUTED? fixed order puts PRIVATE_SINGLE_NODE before DISTRIBUTED).
    assert by_tier[TierName.BALANCED].preference_order == TIER_ARCHITECTURE_PREFERENCE[TierName.BALANCED]
    assert by_tier[TierName.BALANCED].selected_template_id is ArchitectureId.PRIVATE_SINGLE_NODE
    assert "固定填充顺序" in by_tier[TierName.BALANCED].selection_reason
    # High quality uses the provided ranking: DISTRIBUTED first.
    assert by_tier[TierName.HIGH_QUALITY].preference_order == ranking
    assert by_tier[TierName.HIGH_QUALITY].selected_template_id is ArchitectureId.DISTRIBUTED
    assert "软评分" in by_tier[TierName.HIGH_QUALITY].selection_reason
    assert by_tier[TierName.ECONOMIC].status is TierGenerationStatus.NOT_GENERATED


@pytest.mark.parametrize(
    ("ranking", "message"),
    [
        (
            (ArchitectureId.LIGHTWEIGHT_API, ArchitectureId.LIGHTWEIGHT_API, ArchitectureId.PRIVATE_SINGLE_NODE, ArchitectureId.HYBRID, ArchitectureId.DISTRIBUTED),
            "duplicate template ids",
        ),
        (
            (ArchitectureId.LIGHTWEIGHT_API, ArchitectureId.PRIVATE_SINGLE_NODE, ArchitectureId.HYBRID),
            "must cover exactly",
        ),
        (
            (ArchitectureId.LIGHTWEIGHT_API, ArchitectureId.PRIVATE_SINGLE_NODE, ArchitectureId.HYBRID, ArchitectureId.DISTRIBUTED, ArchitectureId.HYBRID),
            "duplicate template ids",
        ),
    ],
)
def test_invalid_ranking_fails_closed(ranking, message) -> None:
    with pytest.raises(TierSelectionError, match=message):
        select_tiers(
            _all(),
            _tier_rules(),
            rankings={TierName.BALANCED: ranking},
        )


def test_ranking_with_infeasible_or_unknown_candidate_fails_closed() -> None:
    feasible = {ArchitectureId.LIGHTWEIGHT_API, ArchitectureId.HYBRID}
    with pytest.raises(TierSelectionError, match="infeasible candidate"):
        select_tiers(
            _all(feasible),
            _tier_rules(),
            rankings={
                TierName.BALANCED: (
                    ArchitectureId.LIGHTWEIGHT_API,
                    ArchitectureId.HYBRID,
                    ArchitectureId.DISTRIBUTED,
                )
            },
        )
    without_distributed = [
        candidate
        for candidate in _all(feasible)
        if candidate.template_id is not ArchitectureId.DISTRIBUTED
    ]
    with pytest.raises(TierSelectionError, match="unknown template"):
        select_tiers(
            without_distributed,
            _tier_rules(),
            rankings={
                TierName.BALANCED: (
                    ArchitectureId.LIGHTWEIGHT_API,
                    ArchitectureId.HYBRID,
                    ArchitectureId.DISTRIBUTED,
                )
            },
        )


def test_unknown_tier_name_in_ranking_fails_closed() -> None:
    with pytest.raises(TierSelectionError, match="unknown tier"):
        select_tiers(
            _all(),
            _tier_rules(),
            rankings={"bogus_tier": (ArchitectureId.LIGHTWEIGHT_API,)},  # type: ignore[dict-item]
        )
