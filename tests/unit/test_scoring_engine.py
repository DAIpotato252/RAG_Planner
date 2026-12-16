"""Unit tests for deterministic preference soft scoring and tier ranking (t3).

Test-only synthetic cost data is used throughout ("TEST ONLY" assumptions,
``stage6-test-only-price-snapshot`` id); no real vendor price or measured
performance claim is introduced.
"""

from __future__ import annotations

from typing import Iterable

import pytest

from app.schemas.architectures import ArchitectureId, CapabilityId, ComponentId
from app.schemas.common import Confidence, CurrencyCode, CurrencySpec, MoneyRange, ValueStatus
from app.schemas.company_profile import PreferenceDimension, PreferenceRanking
from app.schemas.recommendation import (
    CostCategory,
    CostEstimate,
    CostPeriodEstimate,
    CostStatus,
    TierName,
)
from app.schemas.recommendation_trace import CandidateTrace, CandidateViolationTrace
from app.schemas.scoring import SoftScoreProfile
from app.services.scoring_engine import (
    DimensionEvidence,
    ScoringError,
    capability_completeness,
    normalize_preference_ranking,
    rank_all_tiers,
    rank_candidates_for_tier,
    resolve_preference,
    score_and_rank,
    score_candidates,
)

API = ArchitectureId.LIGHTWEIGHT_API
HYBRID = ArchitectureId.HYBRID
PRIVATE = ArchitectureId.PRIVATE_SINGLE_NODE
DIST = ArchitectureId.DISTRIBUTED

QUALITY = PreferenceDimension.QUALITY
COST = PreferenceDimension.COST
LATENCY = PreferenceDimension.LATENCY
OPS = PreferenceDimension.OPS_SIMPLICITY

Q_FIRST = [QUALITY, COST, LATENCY, OPS]
C_FIRST = [COST, QUALITY, LATENCY, OPS]
L_FIRST = [LATENCY, QUALITY, COST, OPS]
O_FIRST = [OPS, QUALITY, COST, LATENCY]

TEST_ONLY_LATENCY_SOURCE = "test-only:synthetic-latency-evidence"


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------
def _money(
    bounds: tuple[float, float] | None, *, currency: str = "CNY"
) -> MoneyRange:
    spec = CurrencySpec(code=CurrencyCode(currency))
    if bounds is None:
        return MoneyRange(
            value_status=ValueStatus.UNKNOWN,
            lower=None,
            upper=None,
            unit="major",
            currency=spec,
        )
    lower, upper = bounds
    return MoneyRange(
        value_status=ValueStatus.KNOWN,
        lower=lower,
        upper=upper,
        unit="major",
        currency=spec,
    )


def _cost_estimate(
    *,
    monthly: tuple[float, float] | None = None,
    one_time: tuple[float, float] | None = None,
    currency: str = "CNY",
    confidence: Confidence = Confidence.MEDIUM,
    status: CostStatus | None = None,
) -> CostEstimate:
    """Build a CostEstimate.  Data is TEST ONLY synthetic."""
    if status is None:
        status = (
            CostStatus.UNKNOWN
            if monthly is None and one_time is None
            else CostStatus.ESTIMATED
        )
    return CostEstimate(
        status=status,
        currency=CurrencySpec(code=CurrencyCode(currency)),
        one_time=CostPeriodEstimate(
            period="one_time", amount=_money(one_time, currency=currency)
        ),
        monthly=CostPeriodEstimate(
            period="monthly", amount=_money(monthly, currency=currency)
        ),
        price_snapshot_id="stage6-test-only-price-snapshot",
        formula_id="annual_cost_aggregation",
        formula_version="1.0.0",
        region="test-only",
        tax_basis="TEST ONLY: synthetic tax basis for scoring unit tests",
        includes_operations=False,
        includes_monitoring=False,
        includes_manual_review=False,
        included_categories=[CostCategory.RETRIEVAL_RERANK_COMPUTE],
        excluded_categories=[],
        confidence=confidence,
        assumptions=["TEST ONLY synthetic cost data; not a vendor quote."],
        notes=["TEST ONLY: synthetic cost fixture for scoring unit tests."],
    )


def _default_costs() -> dict[ArchitectureId, CostEstimate]:
    return {
        API: _cost_estimate(monthly=(80, 120)),     # midpoint 100 -> cost score 1.0
        HYBRID: _cost_estimate(monthly=(200, 400)),  # midpoint 300 -> 0.75
        PRIVATE: _cost_estimate(monthly=(400, 600)),  # midpoint 500 -> 0.50
        DIST: _cost_estimate(monthly=(800, 1000)),   # midpoint 900 -> 0.00
    }


def _make_candidate(
    template_id: ArchitectureId,
    *,
    deployment_form: str,
    components: Iterable[ComponentId] = (),
    capabilities: Iterable[CapabilityId] = (),
    required: Iterable[CapabilityId] = (),
    feasible: bool = True,
) -> CandidateTrace:
    base = (
        ComponentId.API_GATEWAY,
        ComponentId.DOCUMENT_PARSER,
        ComponentId.EMBEDDING_MODEL,
        ComponentId.VECTOR_STORE,
        ComponentId.RETRIEVAL_SERVICE,
    )
    violations = ()
    if not feasible:
        violations = (
            CandidateViolationTrace(
                rule_id="require_acl_prefilter",
                rule_version="1.0.0",
                rule_kind="hard_constraint",
                reason_code="acl_prefilter_missing",
                message="测试占位：缺少硬约束要求的 ACL 前置过滤。",
                unlock_conditions=("补齐 ACL 前置过滤后重新评估。",),
            ),
        )
    return CandidateTrace(
        template_id=template_id,
        template_version="1.0.0",
        deployment_form=deployment_form,
        feasible=feasible,
        component_ids=tuple(dict.fromkeys((*base, *components))),
        capabilities=tuple(dict.fromkeys(capabilities)),
        required_capabilities=tuple(dict.fromkeys(required)),
        violations=violations,
    )


def _lightweight(**overrides) -> CandidateTrace:
    params = dict(
        deployment_form="external_api",
        components=(ComponentId.PUBLIC_LLM_API,),
        capabilities=(CapabilityId.EXTERNAL_MODEL_API,),
    )
    params.update(overrides)
    return _make_candidate(API, **params)


def _hybrid(**overrides) -> CandidateTrace:
    params = dict(
        deployment_form="hybrid_split",
        components=(ComponentId.CITATION_SERVICE,),
        capabilities=(
            CapabilityId.EXTERNAL_MODEL_API,
            CapabilityId.LOCAL_GENERATION_INFERENCE,
            CapabilityId.CITATION,
        ),
    )
    params.update(overrides)
    return _make_candidate(HYBRID, **params)


def _private(**overrides) -> CandidateTrace:
    params = dict(
        deployment_form="single_node",
        components=(ComponentId.RERANKER, ComponentId.LOCAL_LLM_INFERENCE),
        capabilities=(
            CapabilityId.LOCAL_DATA_PROCESSING,
            CapabilityId.LOCAL_GENERATION_INFERENCE,
            CapabilityId.CITATION,
            CapabilityId.STRICT_CITATION,
        ),
        required=(CapabilityId.CITATION,),
    )
    params.update(overrides)
    return _make_candidate(PRIVATE, **params)


def _distributed(**overrides) -> CandidateTrace:
    params = dict(
        deployment_form="distributed_cluster",
        components=(
            ComponentId.RERANKER,
            ComponentId.LOCAL_LLM_INFERENCE,
            ComponentId.MONITORING,
        ),
        capabilities=(
            CapabilityId.LOCAL_DATA_PROCESSING,
            CapabilityId.LOCAL_GENERATION_INFERENCE,
            CapabilityId.HORIZONTAL_SCALING,
            CapabilityId.CITATION,
            CapabilityId.STRICT_CITATION,
        ),
    )
    params.update(overrides)
    return _make_candidate(DIST, **params)


def _candidates() -> list[CandidateTrace]:
    return [_lightweight(), _hybrid(), _private(), _distributed()]


def _latency_evidence(
    candidates: Iterable[CandidateTrace], scores: dict[ArchitectureId, float] | None = None
) -> dict[tuple[ArchitectureId, PreferenceDimension], DimensionEvidence]:
    evidence = {}
    for candidate in candidates:
        score = 0.6 if scores is None else scores.get(candidate.template_id, 0.6)
        evidence[(candidate.template_id, LATENCY)] = DimensionEvidence(
            score=score,
            basis="TEST ONLY synthetic latency evidence for unit tests.",
            sources=(TEST_ONLY_LATENCY_SOURCE,),
            confidence=Confidence.LOW,
        )
    return evidence


def _by_template(profiles: Iterable[SoftScoreProfile]) -> dict[str, SoftScoreProfile]:
    return {profile.subject_id: profile for profile in profiles}


def _dimension(profile: SoftScoreProfile, dimension: PreferenceDimension):
    return next(item for item in profile.dimensions if item.dimension is dimension)


def _tier_ranking(rankings, tier: TierName):
    return next(ranking for ranking in rankings if ranking.tier is tier)


# ---------------------------------------------------------------------------
# 1. Weight scheme: four rankings + default balanced (unknown) preference
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "order",
    [Q_FIRST, C_FIRST, L_FIRST, O_FIRST],
)
def test_full_ranking_maps_rank_to_versioned_weights(order) -> None:
    ranking, weights = resolve_preference(order)
    assert ranking.value_status is ValueStatus.KNOWN
    assert ranking.order == order
    for rank, dimension in enumerate(order, start=1):
        expected = {1: 0.4, 2: 0.3, 3: 0.2, 4: 0.1}[rank]
        assert weights[dimension] == pytest.approx(expected)
    assert sum(weights.values()) == pytest.approx(1.0)
    assert set(weights) == set(PreferenceDimension)


def test_each_priority_order_produces_its_own_weights_in_profiles() -> None:
    candidates = _candidates()
    costs = _default_costs()
    evidence = _latency_evidence(candidates)
    for order in (Q_FIRST, C_FIRST, L_FIRST, O_FIRST):
        profiles = score_candidates(
            candidates,
            preference_ranking=order,
            cost_estimates=costs,
            evidence=evidence,
        )
        for profile in profiles:
            assert profile.preference_order == order
            for rank, dimension in enumerate(order):
                expected = (0.4, 0.3, 0.2, 0.1)[rank]
                assert _dimension(profile, dimension).weight == pytest.approx(expected)


def test_unknown_preference_gets_equal_quarter_weights_and_no_order() -> None:
    ranking, weights = resolve_preference(
        PreferenceRanking(value_status=ValueStatus.UNKNOWN, order=None)
    )
    assert ranking.value_status is ValueStatus.UNKNOWN
    assert ranking.order is None
    for dimension in PreferenceDimension:
        assert weights[dimension] == pytest.approx(0.25)

    candidates = _candidates()
    profiles = score_candidates(
        candidates,
        preference_ranking=PreferenceRanking(value_status=ValueStatus.UNKNOWN, order=None),
        cost_estimates=_default_costs(),
        evidence=_latency_evidence(candidates),
    )
    for profile in profiles:
        assert profile.preference_order is None
        assert profile.value_status is ValueStatus.KNOWN
        for item in profile.dimensions:
            assert item.weight == pytest.approx(0.25)
        assert profile.weighted_score == pytest.approx(
            sum(item.score for item in profile.dimensions) / 4.0
        )


def test_unknown_preference_with_equal_weights_ranks_balanced_like_preference() -> None:
    candidates = _candidates()
    result = score_and_rank(
        candidates,
        preference_ranking=PreferenceRanking(value_status=ValueStatus.UNKNOWN, order=None),
        cost_estimates=_default_costs(),
        evidence=_latency_evidence(candidates),
    )
    balanced = _tier_ranking(result.tier_rankings, TierName.BALANCED)
    # equal-weight averages: API .66, PRIVATE .645, HYBRID .5225, DIST .43
    assert balanced.ranked_template_ids == (API, PRIVATE, HYBRID, DIST)


# ---------------------------------------------------------------------------
# 2. Missing / duplicate / incomplete rankings must be rejected explicitly
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad_input",
    [
        None,
        [],
        ["quality", "cost", "latency"],
        ["quality", "cost", "latency", "ops_simplicity", "quality"],
        ["quality", "cost", "latency", "ops_simplicity", "extra"],
        {"value_status": "known", "order": ["quality", "cost", "latency"]},
        {"value_status": "known"},
        {"value_status": "unknown", "order": ["quality", "cost", "latency", "ops_simplicity"]},
        {"order": ["quality", "cost", "latency", "ops_simplicity"]},
        "quality",
        {"value_status": "unknown", "order": None},
    ],
)
def test_missing_or_invalid_ranking_is_rejected_not_defaulted(bad_input) -> None:
    if bad_input == {"value_status": "unknown", "order": None}:
        # Explicit unknown preference is valid and maps to equal weights.
        ranking = normalize_preference_ranking(bad_input)
        assert ranking.value_status is ValueStatus.UNKNOWN
        return
    with pytest.raises(ScoringError):
        normalize_preference_ranking(bad_input)


def test_score_candidates_requires_ranking_argument_shape() -> None:
    candidates = _candidates()
    with pytest.raises(ScoringError):
        score_candidates(candidates, preference_ranking=None)
    with pytest.raises(ScoringError):
        score_candidates(candidates, preference_ranking=["quality", "cost", "latency"])


# ---------------------------------------------------------------------------
# 3. Profile content: weights, basis/sources/confidence, weighted total
# ---------------------------------------------------------------------------
def test_profiles_carry_basis_sources_confidence_and_weighted_sum() -> None:
    candidates = _candidates()
    costs = _default_costs()
    profiles = score_candidates(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=_latency_evidence(candidates),
    )
    profiles_by_id = _by_template(profiles)
    assert set(profiles_by_id) == {c.template_id.value for c in candidates}
    for profile in profiles:
        assert profile.subject_type == "candidate"
        assert profile.preference_order == Q_FIRST
        assert profile.tie_break_key == profile.subject_id
        assert profile.value_status is ValueStatus.KNOWN
        assert len(profile.dimensions) == 4
        assert {item.dimension for item in profile.dimensions} == set(PreferenceDimension)
        for item in profile.dimensions:
            assert item.basis.strip()
            assert item.value_status is ValueStatus.KNOWN
            assert item.sources, f"{item.dimension} must cite sources"
            assert item.assumptions
            assert item.confidence in set(Confidence)
        computed = sum(
            item.score * item.weight for item in profile.dimensions if item.score is not None
        )
        assert profile.weighted_score == pytest.approx(computed)
        # Overall confidence is the lowest dimension confidence (qualitative).
        assert profile.confidence is Confidence.LOW

    cost_dim = _dimension(profiles_by_id[API.value], COST)
    assert cost_dim.score == pytest.approx(1.0)
    assert cost_dim.confidence is Confidence.MEDIUM
    joined = " ".join(cost_dim.sources)
    assert "stage6-test-only-price-snapshot" in joined
    assert "formula:annual_cost_aggregation@1.0.0" in joined
    assert "cost_estimate:lightweight_api" in joined

    quality_private = _dimension(profiles_by_id[PRIVATE.value], QUALITY)
    ops_private = _dimension(profiles_by_id[PRIVATE.value], OPS)
    assert quality_private.score == pytest.approx(0.90)
    assert ops_private.score == pytest.approx(0.58)
    assert quality_private.confidence is Confidence.LOW
    assert ops_private.confidence is Confidence.LOW


def test_security_permission_audit_human_review_do_not_change_quality_score() -> None:
    baseline = _lightweight()
    extended_id = HYBRID
    extended = _make_candidate(
        extended_id,
        deployment_form="external_api",
        components=(ComponentId.PUBLIC_LLM_API,),
        capabilities=(
            CapabilityId.EXTERNAL_MODEL_API,
            CapabilityId.ACL_PREFILTER,
            CapabilityId.AUDIT,
            CapabilityId.HUMAN_REVIEW,
        ),
    )
    # Give both identical cost evidence so only the capability difference varies.
    costs = {
        API: _cost_estimate(monthly=(80, 120)),
        HYBRID: _cost_estimate(monthly=(80, 120)),
    }
    profiles = score_candidates(
        [baseline, extended],
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
    )
    by_id = _by_template(profiles)
    assert _dimension(by_id[API.value], QUALITY).score == pytest.approx(
        _dimension(by_id[HYBRID.value], QUALITY).score
    )
    assert _dimension(by_id[API.value], OPS).score == pytest.approx(
        _dimension(by_id[HYBRID.value], OPS).score
    )
    # The security capabilities are not weighted quality signals, so a candidate
    # cannot gain soft-score compensation for a missing hard constraint.
    assert "acl_prefilter" not in _dimension(by_id[HYBRID.value], QUALITY).basis
    assert "audit" not in _dimension(by_id[HYBRID.value], QUALITY).basis
    assert "human_review" not in _dimension(by_id[HYBRID.value], QUALITY).basis


# ---------------------------------------------------------------------------
# 4. Unknown cost / latency must never be treated as zero or best
# ---------------------------------------------------------------------------
def test_unknown_cost_is_not_zero_and_not_best() -> None:
    candidates = _candidates()
    costs = _default_costs()
    costs[DIST] = _cost_estimate()  # status=unknown, both periods unknown
    result = score_and_rank(
        candidates,
        preference_ranking=C_FIRST,
        cost_estimates=costs,
        evidence=_latency_evidence(candidates),
    )
    by_id = _by_template(result.profiles)
    dist_profile = by_id[DIST.value]
    dist_cost = _dimension(dist_profile, COST)
    assert dist_cost.value_status is ValueStatus.UNKNOWN
    assert dist_cost.score is None
    assert dist_cost.weight == pytest.approx(0.4)
    assert dist_profile.value_status is ValueStatus.UNKNOWN
    assert dist_profile.weighted_score is None

    balanced = _tier_ranking(result.tier_rankings, TierName.BALANCED)
    assert balanced.ranked_template_ids[-1] is DIST
    economic = _tier_ranking(result.tier_rankings, TierName.ECONOMIC)
    assert economic.ranked_template_ids[-1] is DIST
    assert economic.ranked_template_ids[0] is API

    # No cost score is fabricated as zero for the unknown candidate.
    for profile in result.profiles:
        if profile.subject_id == DIST.value:
            continue
        assert _dimension(profile, COST).score is not None


def test_missing_cost_estimate_is_unknown_and_ranks_after_known() -> None:
    candidates = _candidates()
    costs = _default_costs()
    del costs[HYBRID]
    result = score_and_rank(
        candidates,
        preference_ranking=C_FIRST,
        cost_estimates=costs,
        evidence=_latency_evidence(candidates),
    )
    by_id = _by_template(result.profiles)
    hybrid_cost = _dimension(by_id[HYBRID.value], COST)
    assert hybrid_cost.value_status is ValueStatus.UNKNOWN
    assert hybrid_cost.score is None
    assert by_id[HYBRID.value].value_status is ValueStatus.UNKNOWN
    balanced = _tier_ranking(result.tier_rankings, TierName.BALANCED)
    assert balanced.ranked_template_ids[-1] is HYBRID
    economic = _tier_ranking(result.tier_rankings, TierName.ECONOMIC)
    assert economic.ranked_template_ids[-1] is HYBRID


def test_unknown_latency_keeps_profiles_unknown_and_not_numerically_zero() -> None:
    candidates = _candidates()
    result = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=_default_costs(),
    )
    by_id = _by_template(result.profiles)
    for profile in result.profiles:
        latency = _dimension(profile, LATENCY)
        assert latency.value_status is ValueStatus.UNKNOWN
        assert latency.score is None
        assert latency.confidence is Confidence.LOW
        assert "无实测延迟数据" in latency.basis
        assert profile.value_status is ValueStatus.UNKNOWN
        assert profile.weighted_score is None
        assert any("unknown" in note and "不按 0" in note for note in profile.notes)

    # Balanced cannot rank unknown profiles numerically: deterministic
    # template_id ascending tie-break, never invented 0 scores.
    balanced = _tier_ranking(result.tier_rankings, TierName.BALANCED)
    assert balanced.ranked_template_ids == tuple(
        sorted((c.template_id for c in candidates), key=lambda item: item.value)
    )
    # High-quality still uses its known quality dimension first.
    high = _tier_ranking(result.tier_rankings, TierName.HIGH_QUALITY)
    assert high.ranked_template_ids == (DIST, PRIVATE, HYBRID, API)
    # Economic still uses known relative cost first.
    economic = _tier_ranking(result.tier_rankings, TierName.ECONOMIC)
    assert economic.ranked_template_ids == (API, HYBRID, PRIVATE, DIST)


def test_unknown_cost_for_all_candidates_does_not_fabricate_a_cheapest() -> None:
    candidates = _candidates()
    costs = {c.template_id: _cost_estimate() for c in candidates}
    result = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=_latency_evidence(candidates),
    )
    for profile in result.profiles:
        cost = _dimension(profile, COST)
        assert cost.value_status is ValueStatus.UNKNOWN
        assert cost.score is None
        assert profile.weighted_score is None
    balanced = _tier_ranking(result.tier_rankings, TierName.BALANCED)
    assert balanced.ranked_template_ids == tuple(
        sorted((c.template_id for c in candidates), key=lambda item: item.value)
    )
    # Economic falls through the known ops_simplicity key instead of claiming
    # an unknown cost is cheapest.
    economic = _tier_ranking(result.tier_rankings, TierName.ECONOMIC)
    assert economic.ranked_template_ids == (API, PRIVATE, HYBRID, DIST)


# ---------------------------------------------------------------------------
# 5. Tier objectives and deterministic tie-break
# ---------------------------------------------------------------------------
def test_tier_objectives_economic_cost_balanced_preference_high_quality_quality() -> None:
    candidates = _candidates()
    result = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=_default_costs(),
        evidence=_latency_evidence(candidates),
    )
    economic = _tier_ranking(result.tier_rankings, TierName.ECONOMIC)
    balanced = _tier_ranking(result.tier_rankings, TierName.BALANCED)
    high = _tier_ranking(result.tier_rankings, TierName.HIGH_QUALITY)
    assert economic.objective == ("cost", "ops_simplicity")
    assert balanced.objective == ("weighted_score",)
    assert high.objective == ("quality", "capability_completeness")
    # Economic: cheapest first (midpoint 100 < 300 < 500 < 900).
    assert economic.ranked_template_ids == (API, HYBRID, PRIVATE, DIST)
    # High quality: quality 1.0 > 0.90 > 0.35 > 0.15.
    assert high.ranked_template_ids == (DIST, PRIVATE, HYBRID, API)
    # Balanced under quality-first preference: weighted sums computed from
    # 0.4/0.3/0.2/0.1 weights.
    by_id = _by_template(result.profiles)
    assert _dimension(by_id[PRIVATE.value], COST).score == pytest.approx(0.5)
    private_score = (
        0.90 * 0.4
        + 0.50 * 0.3
        + 0.60 * 0.2
        + 0.58 * 0.1
    )
    assert by_id[PRIVATE.value].weighted_score == pytest.approx(private_score)
    assert balanced.ranked_template_ids[0] is PRIVATE


def test_ties_break_by_template_id_and_are_deterministic() -> None:
    a = _make_candidate(
        HYBRID,
        deployment_form="external_api",
        components=(ComponentId.PUBLIC_LLM_API,),
        capabilities=(CapabilityId.EXTERNAL_MODEL_API,),
    )
    b = _make_candidate(
        API,
        deployment_form="external_api",
        components=(ComponentId.PUBLIC_LLM_API,),
        capabilities=(CapabilityId.EXTERNAL_MODEL_API,),
    )
    costs = {
        a.template_id: _cost_estimate(monthly=(100, 100)),
        b.template_id: _cost_estimate(monthly=(100, 100)),
    }
    evidence = _latency_evidence([a, b], {HYBRID: 0.6, API: 0.6})
    profiles = score_candidates(
        [b, a],
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=evidence,
    )
    by_id = _by_template(profiles)
    assert by_id[HYBRID.value].weighted_score == pytest.approx(
        by_id[API.value].weighted_score
    )
    # Unknown spread on equal cost -> neutral 0.5, not "best" 1.0.
    for profile in profiles:
        assert _dimension(profile, COST).score == pytest.approx(0.5)
    first = rank_candidates_for_tier(TierName.BALANCED, [b, a], profiles)
    second = rank_candidates_for_tier(TierName.BALANCED, [a, b], profiles)
    assert first.ranked_template_ids == (HYBRID, API)
    assert first == second
    # Candidate input order does not affect the result.
    assert first.ranked_template_ids == tuple(
        sorted((HYBRID, API), key=lambda item: item.value)
    )


def test_infeasible_candidates_are_excluded_from_every_tier_ranking() -> None:
    candidates = [
        _lightweight(),
        _hybrid(),
        _private(),
        _distributed(feasible=False),
    ]
    result = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=_default_costs(),
        evidence=_latency_evidence(candidates),
    )
    by_id = _by_template(result.profiles)
    # Even the highest soft quality profile cannot offset a hard-constraint
    # violation: an infeasible candidate never appears in any ranked list.
    assert _dimension(by_id[DIST.value], QUALITY).score == pytest.approx(1.0)
    for ranking in result.tier_rankings:
        assert DIST not in ranking.ranked_template_ids
        assert DIST in ranking.excluded_template_ids
    high = _tier_ranking(result.tier_rankings, TierName.HIGH_QUALITY)
    assert high.ranked_template_ids == (PRIVATE, HYBRID, API)
    economic = _tier_ranking(result.tier_rankings, TierName.ECONOMIC)
    assert economic.ranked_template_ids == (API, HYBRID, PRIVATE)


def test_capability_completeness_is_fraction_of_required_capabilities() -> None:
    candidate = _make_candidate(
        API,
        deployment_form="external_api",
        capabilities=(CapabilityId.EXTERNAL_MODEL_API, CapabilityId.CITATION),
        required=(
            CapabilityId.EXTERNAL_MODEL_API,
            CapabilityId.CITATION,
            CapabilityId.ACL_PREFILTER,
            CapabilityId.AUDIT,
        ),
        feasible=False,
    )
    assert capability_completeness(candidate) == pytest.approx(0.5)
    complete = _lightweight(required=(CapabilityId.EXTERNAL_MODEL_API,))
    assert capability_completeness(complete) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# 6. Discrimination: weights, cost evidence, quality basis, latency evidence
# ---------------------------------------------------------------------------
def test_preference_order_change_changes_scores_and_balanced_ranking() -> None:
    candidates = _candidates()
    costs = _default_costs()
    evidence = _latency_evidence(candidates)
    quality_first = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=evidence,
    )
    cost_first = score_and_rank(
        candidates,
        preference_ranking=C_FIRST,
        cost_estimates=costs,
        evidence=evidence,
    )
    q_balanced = _tier_ranking(quality_first.tier_rankings, TierName.BALANCED)
    c_balanced = _tier_ranking(cost_first.tier_rankings, TierName.BALANCED)
    assert q_balanced.ranked_template_ids[0] is PRIVATE
    assert c_balanced.ranked_template_ids[0] is API
    assert q_balanced.ranked_template_ids != c_balanced.ranked_template_ids
    q_by_id = _by_template(quality_first.profiles)
    c_by_id = _by_template(cost_first.profiles)
    assert q_by_id[PRIVATE.value].weighted_score == pytest.approx(
        0.90 * 0.4 + 0.50 * 0.3 + 0.60 * 0.2 + 0.58 * 0.1
    )
    assert c_by_id[PRIVATE.value].weighted_score == pytest.approx(
        0.50 * 0.4 + 0.90 * 0.3 + 0.60 * 0.2 + 0.58 * 0.1
    )
    assert q_by_id[PRIVATE.value].weighted_score != pytest.approx(
        c_by_id[PRIVATE.value].weighted_score
    )
    # Economic objective is independent of enterprise preference ordering.
    assert (
        _tier_ranking(quality_first.tier_rankings, TierName.ECONOMIC).ranked_template_ids
        == _tier_ranking(cost_first.tier_rankings, TierName.ECONOMIC).ranked_template_ids
    )


def test_cost_evidence_change_changes_cost_score_and_economic_ranking() -> None:
    candidates = _candidates()
    costs = _default_costs()
    evidence = _latency_evidence(candidates)
    before = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=evidence,
    )
    assert (
        _tier_ranking(before.tier_rankings, TierName.ECONOMIC).ranked_template_ids[0]
        is API
    )
    # Make the formerly cheapest candidate the most expensive.
    costs[API] = _cost_estimate(monthly=(800, 1000))
    after = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=evidence,
    )
    before_by_id = _by_template(before.profiles)
    after_by_id = _by_template(after.profiles)
    assert _dimension(before_by_id[API.value], COST).score == pytest.approx(1.0)
    assert _dimension(after_by_id[API.value], COST).score == pytest.approx(0.0)
    economic = _tier_ranking(after.tier_rankings, TierName.ECONOMIC)
    assert economic.ranked_template_ids[0] is HYBRID
    # API and DIST tie at cost score 0.0; ops_simplicity tie-break puts API
    # (.89) ahead of DIST (.12), so DIST ends up last.
    assert economic.ranked_template_ids[-1] is DIST
    assert economic.ranked_template_ids.index(API) < economic.ranked_template_ids.index(
        DIST
    )


def test_quality_basis_change_changes_quality_score_and_high_quality_ranking() -> None:
    candidates = _candidates()
    costs = _default_costs()
    evidence = _latency_evidence(candidates)
    before = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=evidence,
    )
    base_quality = _dimension(
        _by_template(before.profiles)[API.value], QUALITY
    ).score
    assert base_quality == pytest.approx(0.15)

    changed = [_lightweight(components=(ComponentId.PUBLIC_LLM_API, ComponentId.RERANKER))]
    changed.extend(c for c in candidates if c.template_id is not API)
    after = score_and_rank(
        changed,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=evidence,
    )
    new_quality = _dimension(_by_template(after.profiles)[API.value], QUALITY).score
    assert new_quality == pytest.approx(0.45)
    assert new_quality != pytest.approx(base_quality)
    high = _tier_ranking(after.tier_rankings, TierName.HIGH_QUALITY)
    # API quality .45 now outranks HYBRID .35.
    assert high.ranked_template_ids == (DIST, PRIVATE, API, HYBRID)


def test_latency_evidence_change_changes_weighted_score_and_unknown_handling() -> None:
    candidates = _candidates()
    costs = _default_costs()
    baseline = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=_latency_evidence(candidates),
    )
    changed = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=_latency_evidence(candidates, {API: 0.0}),
    )
    base_profile = _by_template(baseline.profiles)[API.value]
    changed_profile = _by_template(changed.profiles)[API.value]
    assert _dimension(changed_profile, LATENCY).score == pytest.approx(0.0)
    assert base_profile.weighted_score is not None
    assert changed_profile.weighted_score is not None
    assert base_profile.weighted_score - changed_profile.weighted_score == pytest.approx(
        (0.6 - 0.0) * 0.2
    )

    # Evidence with score=None is unknown, never zero.
    missing_latency = {
        (c.template_id, LATENCY): DimensionEvidence(
            score=None,
            basis="TEST ONLY: no measured latency available.",
            confidence=Confidence.LOW,
        )
        for c in candidates
    }
    unknown_result = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=missing_latency,
    )
    for profile in unknown_result.profiles:
        assert _dimension(profile, LATENCY).score is None
        assert profile.weighted_score is None
        assert profile.value_status is ValueStatus.UNKNOWN


# ---------------------------------------------------------------------------
# 7. Comparability guards and input validation
# ---------------------------------------------------------------------------
def test_cost_currency_mismatch_marks_cost_unknown() -> None:
    candidates = _candidates()
    costs = _default_costs()
    costs[DIST] = _cost_estimate(monthly=(800, 1000), currency="USD")
    result = score_and_rank(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=_latency_evidence(candidates),
    )
    for profile in result.profiles:
        cost = _dimension(profile, COST)
        assert cost.value_status is ValueStatus.UNKNOWN
        assert cost.score is None
        assert profile.value_status is ValueStatus.UNKNOWN
        assert profile.weighted_score is None
    balanced = _tier_ranking(result.tier_rankings, TierName.BALANCED)
    assert balanced.ranked_template_ids == tuple(
        sorted((c.template_id for c in candidates), key=lambda item: item.value)
    )


def test_cost_period_must_be_comparable_across_candidates() -> None:
    candidates = _candidates()
    costs = _default_costs()
    # HYBRID only has a one-time estimate; others have monthly estimates, so the
    # monthly basis is used and HYBRID's cost stays unknown instead of being
    # compared across periods.
    costs[HYBRID] = _cost_estimate(one_time=(1000, 1000))
    profiles = score_candidates(
        candidates,
        preference_ranking=Q_FIRST,
        cost_estimates=costs,
        evidence=_latency_evidence(candidates),
    )
    by_id = _by_template(profiles)
    assert _dimension(by_id[HYBRID.value], COST).value_status is ValueStatus.UNKNOWN
    assert _dimension(by_id[HYBRID.value], COST).score is None
    assert _dimension(by_id[API.value], COST).score == pytest.approx(1.0)
    assert _dimension(by_id[PRIVATE.value], COST).score == pytest.approx(0.5)
    # Same-period comparison still valid among the monthly candidates.
    assert _dimension(by_id[DIST.value], COST).score == pytest.approx(0.0)


def test_single_known_cost_is_neutral_not_declared_best() -> None:
    api = _lightweight()
    hybrid = _hybrid()
    costs = {API: _cost_estimate(monthly=(80, 120))}
    profiles = score_candidates(
        [api, hybrid],
        preference_ranking=C_FIRST,
        cost_estimates=costs,
    )
    by_id = _by_template(profiles)
    # Only one known cost -> no peer spread -> neutral 0.5, not 1.0 "best".
    assert _dimension(by_id[API.value], COST).score == pytest.approx(0.5)
    assert _dimension(by_id[HYBRID.value], COST).value_status is ValueStatus.UNKNOWN


def test_duplicate_candidates_and_missing_profiles_fail_closed() -> None:
    with pytest.raises(ScoringError):
        score_candidates(
            [_lightweight(), _lightweight()],
            preference_ranking=Q_FIRST,
        )
    candidates = _candidates()
    profiles = score_candidates(
        [candidates[0]],
        preference_ranking=Q_FIRST,
    )
    with pytest.raises(ScoringError):
        rank_candidates_for_tier(TierName.BALANCED, candidates, profiles)
    with pytest.raises(ScoringError):
        rank_all_tiers([_lightweight(), _lightweight()], profiles)


def test_dimension_evidence_validation() -> None:
    with pytest.raises(ScoringError):
        DimensionEvidence(score=None, basis=" ")
    with pytest.raises(ScoringError):
        DimensionEvidence(score=0.5, basis="x")  # known score without sources
    with pytest.raises(ScoringError):
        DimensionEvidence(
            score=1.5, basis="x", sources=("test-only:evidence",)
        )
    with pytest.raises(ScoringError):
        DimensionEvidence(
            score=True, basis="x", sources=("test-only:evidence",)  # bool rejected
        )
    unknown = DimensionEvidence(score=None, basis="TEST ONLY: unknown evidence")
    assert unknown.score is None
    assert unknown.confidence is Confidence.LOW


def test_unknown_deployment_form_yields_unknown_ops_not_invented_score() -> None:
    candidate = _lightweight(deployment_form="synthetic")
    profiles = score_candidates(
        [candidate],
        preference_ranking=Q_FIRST,
    )
    ops = _dimension(profiles[0], OPS)
    assert ops.value_status is ValueStatus.UNKNOWN
    assert ops.score is None
    assert profiles[0].value_status is ValueStatus.UNKNOWN
    assert profiles[0].weighted_score is None
