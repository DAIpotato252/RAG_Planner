"""Deterministic preference soft scoring and three-tier ranking (Phase 6).

This module is the *ordering/presentation* layer over the Phase 3–5 hard
pipeline.  It never changes hard-constraint exclusions, the quality floor or
the three-tier feasibility result: infeasible candidates are always excluded
from every ranking, and safety / permission / audit / human-review
capabilities are never part of a weighted score that could offset a missing
hard constraint.

Design principles
-----------------
* **Versioned weight scheme** — weights come from
  :func:`app.schemas.scoring.preference_weights` (rank 1..4 ->
  0.4/0.3/0.2/0.1, unknown preference -> 0.25 each).  Missing, incomplete or
  duplicate rankings fail closed with :class:`ScoringError`; no default
  ranking is ever invented.
* **Traceable dimensions** — every dimension carries ``basis``,
  ``assumptions``, ``sources``, ``confidence`` and ``value_status``.
* **No fabricated performance claims** — quality is a qualitative capability
  coverage rubric derived from the architecture template / candidate trace;
  ops simplicity is a qualitative deployment-form heuristic; latency has no
  catalog source and stays ``unknown`` unless sourced external evidence is
  supplied.  Model names, parameter counts and GPU models are never used to
  claim quality or speed.
* **Unknown is never zero and never best** — a dimension without a source is
  ``value_status=unknown`` with ``score=null``; a profile with any unknown
  dimension has ``weighted_score=null``.  Unknown profiles sort after known
  profiles, never ahead of them, and are not assigned a numeric zero.
* **Deterministic tie-break** — ties are broken by the stable
  ``tie_break_key`` (the architecture ``template_id`` value) in ascending
  order.

Tier objectives (``TIER_OBJECTIVES``)
-------------------------------------
* ``economic``: cost first, then ops simplicity.
* ``balanced``: the enterprise preference ``weighted_score``.
* ``high_quality``: quality first, then required-capability completeness.

For every objective, a higher score sorts first, unknown sorts after known,
and the final tie-break is ``template_id`` ascending.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from app.schemas.architectures import (
    ArchitectureId,
    CapabilityId,
    ComponentId,
    DeploymentForm,
)
from app.schemas.common import Confidence, ValueStatus
from app.schemas.company_profile import PreferenceDimension, PreferenceRanking
from app.schemas.recommendation import CostEstimate, CostStatus, TierName
from app.schemas.recommendation_trace import CandidateTrace
from app.schemas.scoring import (
    SoftScoreDimension,
    SoftScoreProfile,
    preference_weights,
)

SCORING_ENGINE_VERSION = "1.0.0"

#: Tier objectives in ranking priority order.  Scores are descending, unknown
#: last, final tie-break is ``template_id`` ascending.
TIER_OBJECTIVES: dict[TierName, tuple[str, ...]] = {
    TierName.ECONOMIC: ("cost", "ops_simplicity"),
    TierName.BALANCED: ("weighted_score",),
    TierName.HIGH_QUALITY: ("quality", "capability_completeness"),
}

#: Stable tier ordering used by :func:`rank_all_tiers`.
TIER_ORDER: tuple[TierName, ...] = (
    TierName.ECONOMIC,
    TierName.BALANCED,
    TierName.HIGH_QUALITY,
)

#: Qualitative quality rubric: weights are fixed and versioned with the engine.
#: Security / permission / audit / human review are deliberately NOT signals:
#: they are hard constraints and must never be traded against a soft score.
QUALITY_RUBRIC_VERSION = "1.0.0"
QUALITY_SIGNAL_WEIGHTS: dict[str, float] = {
    "retrieval_stack": 0.15,
    "reranker_component": 0.30,
    "citation_capability": 0.20,
    "strict_citation_capability": 0.25,
    "monitoring_component": 0.10,
}

#: Qualitative ops-simplicity rubric: deployment form base score minus
#: documented penalties.  Versioned with the engine.
OPS_RUBRIC_VERSION = "1.0.0"
OPS_DEPLOYMENT_BASE: dict[DeploymentForm, float] = {
    DeploymentForm.EXTERNAL_API: 0.90,
    DeploymentForm.SINGLE_NODE: 0.70,
    DeploymentForm.HYBRID_SPLIT: 0.50,
    DeploymentForm.DISTRIBUTED_CLUSTER: 0.30,
}
OPS_PENALTY_LOCAL_GENERATION = 0.10
OPS_PENALTY_HORIZONTAL_SCALING = 0.05
OPS_PENALTY_EXTRA_REQUIRED_COMPONENT = 0.01
OPS_REQUIRED_COMPONENT_BASELINE = 5

#: Cost rubric: relative within the compared candidate set, same currency and
#: same billing period.  Midpoints are used only for relative ordering and are
#: never presented as a quoted price or a total.
COST_RUBRIC_VERSION = "1.0.0"
COST_NEUTRAL_SCORE = 0.5
COST_SPREAD_EPSILON = 1e-12

_CONFIDENCE_RANK: dict[Confidence, int] = {
    Confidence.LOW: 0,
    Confidence.MEDIUM: 1,
    Confidence.HIGH: 2,
}


class ScoringError(ValueError):
    """Raised when scoring inputs are incomplete, ambiguous or inconsistent."""


@dataclass(frozen=True)
class DimensionEvidence:
    """Sourced evidence for one soft dimension.

    ``score=None`` means the value is unknown (and requires no sources); a
    known score must be in ``0..1`` and carry at least one source.
    """

    score: float | None
    basis: str
    sources: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    confidence: Confidence = Confidence.LOW

    def __post_init__(self) -> None:
        if not isinstance(self.basis, str) or not self.basis.strip():
            raise ScoringError("evidence basis must be a non-empty string")
        if self.sources is None:
            object.__setattr__(self, "sources", ())
        if self.assumptions is None:
            object.__setattr__(self, "assumptions", ())
        if isinstance(self.confidence, str):
            object.__setattr__(self, "confidence", Confidence(self.confidence))
        if not isinstance(self.confidence, Confidence):
            raise ScoringError("evidence confidence must be low/medium/high")
        if self.score is not None:
            if isinstance(self.score, bool) or not isinstance(self.score, (int, float)):
                raise ScoringError("evidence score must be a number in 0..1 or null")
            if self.score < 0.0 or self.score > 1.0:
                raise ScoringError("evidence score must be in 0..1")
            if not self.sources:
                raise ScoringError("known evidence requires at least one source")


@dataclass(frozen=True)
class TierRanking:
    """Deterministic ranking of candidates for one tier."""

    tier: TierName
    objective: tuple[str, ...]
    ranked_template_ids: tuple[ArchitectureId, ...]
    excluded_template_ids: tuple[ArchitectureId, ...]


@dataclass(frozen=True)
class ScoringResult:
    """Soft score profiles plus the per-tier deterministic rankings."""

    profiles: tuple[SoftScoreProfile, ...]
    tier_rankings: tuple[TierRanking, ...]


# ---------------------------------------------------------------------------
# Preference ranking normalization
# ---------------------------------------------------------------------------
def normalize_preference_ranking(
    value: PreferenceRanking
    | Mapping[str, Any]
    | Sequence[PreferenceDimension | str]
    | None,
) -> PreferenceRanking:
    """Validate and normalize a preference ranking.

    Accepted inputs: a :class:`PreferenceRanking`, a mapping with
    ``value_status`` / ``order``, or a full sequence of the four dimensions
    (treated as ``value_status=known``).  ``None``, a missing ranking, an
    incomplete/duplicate ranking or an unknown preference carrying an order
    are all rejected with :class:`ScoringError`; no default ranking is filled
    in on the caller's behalf.
    """
    if value is None:
        raise ScoringError(
            "preference ranking is missing; refusing to invent a default ranking"
        )
    if isinstance(value, PreferenceRanking):
        return value
    if isinstance(value, Mapping):
        if "value_status" not in value:
            raise ScoringError("preference ranking mapping requires value_status")
        payload = dict(value)
        payload.setdefault("order", None)
        try:
            return PreferenceRanking.model_validate(payload)
        except Exception as exc:  # pydantic ValidationError and enum errors
            raise ScoringError(f"invalid preference ranking: {exc}") from exc
    if isinstance(value, (str, bytes)):
        raise ScoringError("preference ranking must be a sequence of the four dimensions")
    if isinstance(value, Sequence):
        order: list[PreferenceDimension] = []
        for item in value:
            try:
                order.append(item if isinstance(item, PreferenceDimension) else PreferenceDimension(item))
            except ValueError as exc:
                raise ScoringError(
                    f"unknown preference dimension: {item!r}"
                ) from exc
        if len(order) != len(PreferenceDimension) or len(set(order)) != len(order):
            raise ScoringError(
                "known preference requires each of quality/cost/latency/ops_simplicity "
                "exactly once"
            )
        try:
            return PreferenceRanking(value_status=ValueStatus.KNOWN, order=order)
        except Exception as exc:
            raise ScoringError(f"invalid preference ranking: {exc}") from exc
    raise ScoringError(f"unsupported preference ranking type: {type(value).__name__}")


def resolve_preference(
    ranking: PreferenceRanking
    | Mapping[str, Any]
    | Sequence[PreferenceDimension | str]
    | None,
) -> tuple[PreferenceRanking, dict[PreferenceDimension, float]]:
    """Return the validated ranking and its versioned dimension weights."""
    normalized = normalize_preference_ranking(ranking)
    order = (
        tuple(normalized.order)
        if normalized.value_status is ValueStatus.KNOWN and normalized.order is not None
        else None
    )
    try:
        weights = preference_weights(order, normalized.value_status)
    except ValueError as exc:
        raise ScoringError(str(exc)) from exc
    if abs(sum(weights.values()) - 1.0) > 1e-9:
        raise ScoringError("resolved preference weights must sum to 1.0")
    return normalized, weights


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------
def _normalize_template_id(key: ArchitectureId | str) -> ArchitectureId:
    if isinstance(key, ArchitectureId):
        return key
    try:
        return ArchitectureId(key)
    except ValueError as exc:
        raise ScoringError(f"unknown architecture template id: {key!r}") from exc


def _ensure_unique_candidates(candidates: Sequence[CandidateTrace]) -> None:
    seen: set[ArchitectureId] = set()
    for candidate in candidates:
        if candidate.template_id in seen:
            raise ScoringError(
                f"duplicate architecture candidate: {candidate.template_id.value}"
            )
        seen.add(candidate.template_id)


def _normalize_costs(
    cost_estimates: Mapping[ArchitectureId | str, CostEstimate] | None,
) -> dict[ArchitectureId, CostEstimate]:
    result: dict[ArchitectureId, CostEstimate] = {}
    for raw_key, estimate in (cost_estimates or {}).items():
        key = _normalize_template_id(raw_key)
        if key in result:
            raise ScoringError(f"duplicate cost estimate for {key.value}")
        if not isinstance(estimate, CostEstimate):
            raise ScoringError(
                f"cost estimate for {key.value} must be a CostEstimate"
            )
        result[key] = estimate
    return result


def _normalize_evidence(
    evidence: Mapping[tuple[ArchitectureId | str, PreferenceDimension | str], DimensionEvidence]
    | None,
) -> dict[tuple[ArchitectureId, PreferenceDimension], DimensionEvidence]:
    result: dict[tuple[ArchitectureId, PreferenceDimension], DimensionEvidence] = {}
    for (raw_template, raw_dimension), item in (evidence or {}).items():
        template_id = _normalize_template_id(raw_template)
        try:
            dimension = (
                raw_dimension
                if isinstance(raw_dimension, PreferenceDimension)
                else PreferenceDimension(raw_dimension)
            )
        except ValueError as exc:
            raise ScoringError(f"unknown preference dimension: {raw_dimension!r}") from exc
        if not isinstance(item, DimensionEvidence):
            raise ScoringError("evidence values must be DimensionEvidence")
        key = (template_id, dimension)
        if key in result:
            raise ScoringError(
                f"duplicate evidence for {template_id.value}/{dimension.value}"
            )
        result[key] = item
    return result


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _make_dimension(
    dimension: PreferenceDimension,
    weight: float,
    *,
    score: float | None,
    basis: str,
    assumptions: Sequence[str],
    sources: Sequence[str],
    confidence: Confidence,
) -> SoftScoreDimension:
    normalized_assumptions = list(dict.fromkeys(a for a in assumptions if a.strip()))
    if not normalized_assumptions:
        normalized_assumptions = [
            "该维度为定性/相对启发式评分，不代表实测性能、价格或厂商承诺。"
        ]
    return SoftScoreDimension(
        dimension=dimension,
        value_status=ValueStatus.UNKNOWN if score is None else ValueStatus.KNOWN,
        score=None if score is None else round(float(score), 12),
        weight=weight,
        basis=basis,
        assumptions=normalized_assumptions,
        sources=list(dict.fromkeys(sources)),
        confidence=confidence,
    )


# ---------------------------------------------------------------------------
# Dimension rubrics
# ---------------------------------------------------------------------------
def _quality_evidence(candidate: CandidateTrace) -> DimensionEvidence:
    components = set(candidate.component_ids)
    capabilities = set(candidate.capabilities)
    if not components:
        return DimensionEvidence(
            score=None,
            basis=(
                "候选未提供组件信息，质量能力覆盖未知；未知质量不按 0 分或最优处理。"
            ),
            sources=("candidate_trace:components", "scoring_engine:quality_unknown"),
            assumptions=(
                "质量维度为定性能力覆盖分，缺少架构模板/候选组件数据时保持 unknown。",
            ),
            confidence=Confidence.LOW,
        )
    hits: list[str] = []
    misses: list[str] = []
    score = 0.0
    retrieval_stack = {
        ComponentId.EMBEDDING_MODEL,
        ComponentId.VECTOR_STORE,
        ComponentId.RETRIEVAL_SERVICE,
    }

    def _apply(name: str, present: bool, label: str) -> None:
        nonlocal score
        if present:
            score += QUALITY_SIGNAL_WEIGHTS[name]
            hits.append(f"{name}(+{QUALITY_SIGNAL_WEIGHTS[name]:.2f}, {label})")
        else:
            misses.append(f"{name}({label})")

    _apply("retrieval_stack", retrieval_stack <= components, "embedding/vector/retrieval 基础检索栈")
    _apply(
        "reranker_component",
        ComponentId.RERANKER in components,
        "具备 reranker 组件",
    )
    _apply(
        "citation_capability",
        CapabilityId.CITATION in capabilities,
        "具备 citation 能力",
    )
    _apply(
        "strict_citation_capability",
        CapabilityId.STRICT_CITATION in capabilities,
        "具备 strict_citation 能力",
    )
    _apply(
        "monitoring_component",
        ComponentId.MONITORING in components,
        "具备 monitoring 组件",
    )
    score = _clamp(score)
    basis = (
        f"质量维度为定性能力覆盖分（rubric quality_capability_coverage@{QUALITY_RUBRIC_VERSION}，"
        f"无实测基准）：命中 {', '.join(hits) if hits else '无'}；"
        f"未命中 {', '.join(misses) if misses else '无'}；合计 {score:.2f}。"
        "评分仅反映架构模板/候选追踪中声明的组件与能力，不代表实际检索或回答质量，"
        "也不依据模型名、参数量或 GPU 型号推断性能。"
    )
    sources = (
        f"architecture:{candidate.template_id.value}@{candidate.template_version}",
        "candidate_trace:components",
        "candidate_trace:capabilities",
        f"rubric:quality_capability_coverage@{QUALITY_RUBRIC_VERSION}",
    )
    return DimensionEvidence(
        score=score,
        basis=basis,
        sources=sources,
        assumptions=(
            "无实测质量/准确率数据；质量评分为低置信度定性能力覆盖分。",
            "安全、权限、审计、人工复核能力不进入质量加权信号，不能抵消硬约束。",
        ),
        confidence=Confidence.LOW,
    )


def _ops_evidence(candidate: CandidateTrace) -> DimensionEvidence:
    try:
        deployment_form = DeploymentForm(candidate.deployment_form)
    except ValueError:
        return DimensionEvidence(
            score=None,
            basis=(
                f"候选部署形态 {candidate.deployment_form!r} 无法映射到稳定部署形态枚举，"
                "运维简洁度未知；不以 0 分或最优代替。"
            ),
            sources=(
                f"architecture:{candidate.template_id.value}@{candidate.template_version}",
                "candidate_trace:deployment_form",
                "scoring_engine:ops_unknown",
            ),
            assumptions=("运维简洁度为定性启发式，缺少部署形态时保持 unknown。",),
            confidence=Confidence.LOW,
        )
    base = OPS_DEPLOYMENT_BASE[deployment_form]
    score = base
    capabilities = set(candidate.capabilities)
    component_count = len(candidate.component_ids)
    penalties: list[str] = []
    if CapabilityId.LOCAL_GENERATION_INFERENCE in capabilities:
        score -= OPS_PENALTY_LOCAL_GENERATION
        penalties.append(
            f"本地生成推理 (-{OPS_PENALTY_LOCAL_GENERATION:.2f})"
        )
    if CapabilityId.HORIZONTAL_SCALING in capabilities:
        score -= OPS_PENALTY_HORIZONTAL_SCALING
        penalties.append(
            f"横向扩展 (-{OPS_PENALTY_HORIZONTAL_SCALING:.2f})"
        )
    extra_components = max(0, component_count - OPS_REQUIRED_COMPONENT_BASELINE)
    if extra_components:
        penalty = extra_components * OPS_PENALTY_EXTRA_REQUIRED_COMPONENT
        score -= penalty
        penalties.append(
            f"超出基线 {OPS_REQUIRED_COMPONENT_BASELINE} 个的必选组件 {extra_components} 个 "
            f"(-{penalty:.2f})"
        )
    score = _clamp(score, 0.05, 1.0)
    basis = (
        f"运维简洁度为定性启发式（rubric ops_simplicity@{OPS_RUBRIC_VERSION}）："
        f"部署形态 {deployment_form.value} 基础分 {base:.2f}；"
        f"扣分项 {', '.join(penalties) if penalties else '无'}；"
        f"必选组件 {component_count} 个；合计 {score:.2f}。"
        "不代表实测运维工时、可用性或容量承诺。"
    )
    sources = (
        f"architecture:{candidate.template_id.value}@{candidate.template_version}",
        "candidate_trace:deployment_form",
        "candidate_trace:components",
        "candidate_trace:capabilities",
        f"rubric:ops_simplicity@{OPS_RUBRIC_VERSION}",
    )
    return DimensionEvidence(
        score=score,
        basis=basis,
        sources=sources,
        assumptions=(
            "运维简洁度为低置信度定性判断，不含实测运维工时或故障率。",
            "部署形态与能力清单来自架构模板和候选追踪，不依据模型名或硬件型号推断。",
        ),
        confidence=Confidence.LOW,
    )


def _latency_unknown_evidence() -> DimensionEvidence:
    return DimensionEvidence(
        score=None,
        basis=(
            "无实测延迟数据：架构模板与目录不包含延迟参数，负载估算提供的是工作负载"
            "目标/派生区间而非候选实测延迟；延迟未知不按 0 分处理，也不默认最优。"
        ),
        sources=(
            "architecture_catalog:no_latency_parameter",
            "load_estimate:workload_target_not_candidate_latency",
            "scoring_engine:latency_unknown",
        ),
        assumptions=(
            "除非调用方提供带来源的实测/估算延迟证据，延迟维度保持 unknown。",
        ),
        confidence=Confidence.LOW,
    )


def _cost_evidence(
    candidates: Sequence[CandidateTrace],
    costs: Mapping[ArchitectureId, CostEstimate],
) -> dict[ArchitectureId, DimensionEvidence]:
    """Derive a relative cost dimension for every candidate (same period/currency)."""

    period: str | None = None
    for candidate in candidates:
        estimate = costs.get(candidate.template_id)
        if estimate is None or estimate.status is CostStatus.UNKNOWN:
            continue
        if estimate.monthly.amount.value_status is ValueStatus.KNOWN:
            period = "monthly"
            break
    if period is None:
        for candidate in candidates:
            estimate = costs.get(candidate.template_id)
            if estimate is None or estimate.status is CostStatus.UNKNOWN:
                continue
            if estimate.one_time.amount.value_status is ValueStatus.KNOWN:
                period = "one_time"
                break

    result: dict[ArchitectureId, DimensionEvidence] = {}

    def _unknown(template_id: ArchitectureId, basis: str) -> None:
        result[template_id] = DimensionEvidence(
            score=None,
            basis=basis,
            sources=("scoring_engine:cost_unknown",),
            assumptions=(
                "成本未知不参与数值评分，不视为 0 或最优。",
                "成本区间与来源以 CostEstimate 原始记录为准，软评分不修改或复制金额。",
            ),
            confidence=Confidence.LOW,
        )

    if period is None:
        for candidate in candidates:
            template_id = candidate.template_id
            estimate = costs.get(template_id)
            if estimate is None:
                _unknown(
                    template_id,
                    "未提供成本估算；未知成本不参与数值评分，不视为 0 或最优。",
                )
            else:
                _unknown(
                    template_id,
                    "成本估算 status=unknown 且无可比周期金额；未知成本不参与数值评分，"
                    "不视为 0 或最优。",
                )
        return result

    known_entries: list[tuple[ArchitectureId, CostEstimate, float]] = []
    for candidate in candidates:
        template_id = candidate.template_id
        estimate = costs.get(template_id)
        if estimate is None:
            _unknown(
                template_id,
                "未提供成本估算；未知成本不参与数值评分，不视为 0 或最优。",
            )
            continue
        if estimate.status is CostStatus.UNKNOWN:
            _unknown(
                template_id,
                "成本估算 status=unknown；未知成本不参与数值评分，不视为 0 或最优。",
            )
            continue
        amount = estimate.monthly.amount if period == "monthly" else estimate.one_time.amount
        if amount.value_status is not ValueStatus.KNOWN:
            period_label = "月度" if period == "monthly" else "一次性"
            _unknown(
                template_id,
                f"成本估算未提供可比的{period_label}周期已知金额；按未知处理，"
                "不以 0 分或最优代替。",
            )
            continue
        if amount.lower is None or amount.upper is None:
            _unknown(
                template_id,
                "成本估算的已知周期区间缺少边界；按未知处理，不编造金额。",
            )
            continue
        midpoint = (float(amount.lower) + float(amount.upper)) / 2.0
        known_entries.append((template_id, estimate, midpoint))

    if not known_entries:
        return result

    currencies = {entry[1].currency.code for entry in known_entries}
    if len(currencies) > 1:
        currency_list = ", ".join(sorted(code.value for code in currencies))
        for template_id, _, _ in known_entries:
            _unknown(
                template_id,
                f"可比候选的成本币种不一致（{currency_list}），未做汇率换算前成本不可比；"
                "成本维度按未知处理，不默认最优。",
            )
        return result

    midpoints = [entry[2] for entry in known_entries]
    lo = min(midpoints)
    hi = max(midpoints)
    period_label = "月度" if period == "monthly" else "一次性"
    currency = next(iter(currencies)).value
    spread = hi - lo
    compared = len(known_entries)
    for template_id, estimate, midpoint in known_entries:
        if spread <= COST_SPREAD_EPSILON:
            score = COST_NEUTRAL_SCORE
            spread_note = "可比候选中点无差异或不足两个样本，取中性分 0.50。"
        else:
            score = _clamp((hi - midpoint) / spread)
            spread_note = (
                f"得分 = (最高中点 {hi:g} - 本候选中点 {midpoint:g}) / "
                f"(最高中点 {hi:g} - 最低中点 {lo:g})。"
            )
        amount = estimate.monthly.amount if period == "monthly" else estimate.one_time.amount
        basis = (
            f"成本维度按同时期相对位置评分（rubric cost_relative@{COST_RUBRIC_VERSION}）："
            f"采用{period_label}成本区间 [{amount.lower}, {amount.upper}] {currency} 的中点 "
            f"{midpoint:g}；可比候选 {compared} 个，最低中点 {lo:g}、最高中点 {hi:g}；"
            f"{spread_note}该分数仅用于同一候选集合内的相对排序，"
            "不表示绝对成本节省、合计金额或可承诺价格。"
        )
        sources = [
            f"cost_estimate:{template_id.value}",
            f"price_snapshot:{estimate.price_snapshot_id}",
            f"formula:{estimate.formula_id}@{estimate.formula_version}",
        ]
        if estimate.cost_snapshot_id:
            sources.append(f"cost_snapshot:{estimate.cost_snapshot_id}")
        for item in estimate.cost_items or []:
            if item.catalog_item_id:
                sources.append(f"catalog_item:{item.catalog_item_id}")
        assumptions = [
            "相对成本评分只在同一候选集合、同一币种、同一周期内可比；不等于可承诺报价。",
            "区间中点仅用于相对比较，成本以 CostEstimate 的原始区间与快照为准。",
        ]
        result[template_id] = DimensionEvidence(
            score=score,
            basis=basis,
            sources=tuple(dict.fromkeys(sources)),
            assumptions=tuple(assumptions),
            confidence=estimate.confidence,
        )
    return result


# ---------------------------------------------------------------------------
# Public scoring API
# ---------------------------------------------------------------------------
def score_candidates(
    candidates: Sequence[CandidateTrace],
    *,
    preference_ranking: PreferenceRanking
    | Mapping[str, Any]
    | Sequence[PreferenceDimension | str]
    | None,
    cost_estimates: Mapping[ArchitectureId | str, CostEstimate] | None = None,
    evidence: Mapping[
        tuple[ArchitectureId | str, PreferenceDimension | str], DimensionEvidence
    ]
    | None = None,
) -> tuple[SoftScoreProfile, ...]:
    """Build one deterministic :class:`SoftScoreProfile` per candidate.

    ``preference_ranking`` is required; missing or invalid rankings raise
    :class:`ScoringError`.  ``cost_estimates`` maps a template id to the cost
    estimate produced by the cost engine (Phase 6 t2); absent/unknown cost
    yields an ``unknown`` cost dimension.  ``evidence`` may supply sourced
    dimension evidence (for example measured latency or quality) that
    overrides the default rubric for that candidate/dimension.
    """
    candidate_list = list(candidates)
    _ensure_unique_candidates(candidate_list)
    ranking, weights = resolve_preference(preference_ranking)
    costs = _normalize_costs(cost_estimates)
    evidence_map = _normalize_evidence(evidence)

    cost_evidence = _cost_evidence(candidate_list, costs)

    profiles: list[SoftScoreProfile] = []
    preference_order = (
        list(ranking.order)
        if ranking.value_status is ValueStatus.KNOWN and ranking.order is not None
        else None
    )

    for candidate in candidate_list:
        template_id = candidate.template_id
        dimension_evidence: dict[PreferenceDimension, DimensionEvidence] = {
            PreferenceDimension.QUALITY: evidence_map.get(
                (template_id, PreferenceDimension.QUALITY), _quality_evidence(candidate)
            ),
            PreferenceDimension.COST: evidence_map.get(
                (template_id, PreferenceDimension.COST),
                cost_evidence.get(template_id)
                or DimensionEvidence(
                    score=None,
                    basis=(
                        "未提供成本估算；未知成本不参与数值评分，不视为 0 或最优。"
                    ),
                    sources=("scoring_engine:cost_unknown",),
                    assumptions=("成本未知不参与数值评分，不视为 0 或最优。",),
                    confidence=Confidence.LOW,
                ),
            ),
            PreferenceDimension.LATENCY: evidence_map.get(
                (template_id, PreferenceDimension.LATENCY),
                _latency_unknown_evidence(),
            ),
            PreferenceDimension.OPS_SIMPLICITY: evidence_map.get(
                (template_id, PreferenceDimension.OPS_SIMPLICITY),
                _ops_evidence(candidate),
            ),
        }

        dimensions = [
            _make_dimension(
                dimension,
                weights[dimension],
                score=dimension_evidence[dimension].score,
                basis=dimension_evidence[dimension].basis,
                assumptions=dimension_evidence[dimension].assumptions,
                sources=dimension_evidence[dimension].sources,
                confidence=dimension_evidence[dimension].confidence,
            )
            for dimension in (
                PreferenceDimension.QUALITY,
                PreferenceDimension.COST,
                PreferenceDimension.LATENCY,
                PreferenceDimension.OPS_SIMPLICITY,
            )
        ]
        all_known = all(item.value_status is ValueStatus.KNOWN for item in dimensions)
        weighted_score = (
            sum(item.score * item.weight for item in dimensions)  # type: ignore[operator]
            if all_known
            else None
        )
        overall_confidence = min(
            (item.confidence for item in dimensions),
            key=lambda item: _CONFIDENCE_RANK[item],
        )
        profile_assumptions: list[str] = [
            "软评分仅用于排序与展示，不改变硬约束、质量门槛与三档可行性结论。",
        ]
        for item in dimensions:
            profile_assumptions.extend(item.assumptions)
        profile_assumptions = list(dict.fromkeys(profile_assumptions))
        notes = [
            "硬约束、安全、权限、审计、人工复核不参与加权抵消；不可行候选不会因软评分高而被提升。",
        ]
        if not all_known:
            unknown_names = ", ".join(
                item.dimension.value
                for item in dimensions
                if item.value_status is ValueStatus.UNKNOWN
            )
            notes.append(
                f"存在未知维度（{unknown_names}），加权总分为 unknown/null，未知不按 0 处理。"
            )
        profiles.append(
            SoftScoreProfile(
                subject_id=template_id.value,
                subject_type="candidate",
                preference_order=preference_order,
                dimensions=dimensions,
                weighted_score=weighted_score,
                value_status=ValueStatus.KNOWN if all_known else ValueStatus.UNKNOWN,
                confidence=overall_confidence,
                assumptions=profile_assumptions,
                notes=notes,
                tie_break_key=template_id.value,
            )
        )
    return tuple(profiles)


def capability_completeness(candidate: CandidateTrace) -> float:
    """Fraction of required capabilities present in the candidate trace.

    Feasible candidates normally have completeness 1.0; an infeasible
    candidate is never ranked regardless of this value.
    """
    required = set(candidate.required_capabilities)
    if not required:
        return 1.0
    present = set(candidate.capabilities)
    return len(required & present) / len(required)


def _profile_map(
    candidates: Sequence[CandidateTrace], profiles: Sequence[SoftScoreProfile]
) -> dict[ArchitectureId, SoftScoreProfile]:
    by_subject: dict[str, SoftScoreProfile] = {}
    for profile in profiles:
        if profile.subject_type != "candidate":
            raise ScoringError(
                f"candidate ranking requires subject_type=candidate, got {profile.subject_type!r}"
            )
        if profile.subject_id in by_subject:
            raise ScoringError(f"duplicate soft score profile for {profile.subject_id}")
        by_subject[profile.subject_id] = profile
    result: dict[ArchitectureId, SoftScoreProfile] = {}
    for candidate in candidates:
        profile = by_subject.get(candidate.template_id.value)
        if profile is None:
            raise ScoringError(
                f"missing soft score profile for candidate {candidate.template_id.value}"
            )
        result[candidate.template_id] = profile
    return result


def _rank_sort_key(
    candidate: CandidateTrace, profile: SoftScoreProfile, tier: TierName
) -> tuple[Any, ...]:
    by_dimension = {item.dimension: item for item in profile.dimensions}
    key: list[Any] = []
    for objective in TIER_OBJECTIVES[tier]:
        if objective == "capability_completeness":
            value: float | None = capability_completeness(candidate)
        elif objective == "weighted_score":
            value = (
                profile.weighted_score
                if profile.value_status is ValueStatus.KNOWN
                and profile.weighted_score is not None
                else None
            )
        else:
            try:
                dimension = PreferenceDimension(objective)
            except ValueError as exc:
                raise ScoringError(f"unknown tier objective: {objective!r}") from exc
            item = by_dimension.get(dimension)
            if item is None:
                raise ScoringError(
                    f"profile for {profile.subject_id} is missing dimension {objective}"
                )
            value = (
                item.score
                if item.value_status is ValueStatus.KNOWN and item.score is not None
                else None
            )
        # Higher is better; unknown sorts after known values.
        key.append((0, -float(value)) if value is not None else (1, 0.0))
    # Stable deterministic tie-break: template_id ascending.
    key.append(candidate.template_id.value)
    return tuple(key)


def rank_candidates_for_tier(
    tier: TierName,
    candidates: Sequence[CandidateTrace],
    profiles: Sequence[SoftScoreProfile],
) -> TierRanking:
    """Rank feasible candidates for one tier; infeasible ones stay excluded."""
    if not isinstance(tier, TierName):
        tier = TierName(tier)
    candidate_list = list(candidates)
    _ensure_unique_candidates(candidate_list)
    profile_map = _profile_map(candidate_list, profiles)
    feasible = [c for c in candidate_list if c.feasible]
    infeasible = [c for c in candidate_list if not c.feasible]
    feasible.sort(
        key=lambda c: _rank_sort_key(c, profile_map[c.template_id], tier)
    )
    return TierRanking(
        tier=tier,
        objective=TIER_OBJECTIVES[tier],
        ranked_template_ids=tuple(c.template_id for c in feasible),
        excluded_template_ids=tuple(c.template_id for c in infeasible),
    )


def rank_all_tiers(
    candidates: Sequence[CandidateTrace],
    profiles: Sequence[SoftScoreProfile],
) -> tuple[TierRanking, ...]:
    """Return deterministic rankings for all three tiers."""
    return tuple(
        rank_candidates_for_tier(tier, candidates, profiles) for tier in TIER_ORDER
    )


def score_and_rank(
    candidates: Sequence[CandidateTrace],
    *,
    preference_ranking: PreferenceRanking
    | Mapping[str, Any]
    | Sequence[PreferenceDimension | str]
    | None,
    cost_estimates: Mapping[ArchitectureId | str, CostEstimate] | None = None,
    evidence: Mapping[
        tuple[ArchitectureId | str, PreferenceDimension | str], DimensionEvidence
    ]
    | None = None,
) -> ScoringResult:
    """Convenience: score every candidate and rank each tier deterministically."""
    profiles = score_candidates(
        candidates,
        preference_ranking=preference_ranking,
        cost_estimates=cost_estimates,
        evidence=evidence,
    )
    return ScoringResult(
        profiles=profiles,
        tier_rankings=rank_all_tiers(candidates, profiles),
    )


__all__ = [
    "COST_NEUTRAL_SCORE",
    "COST_RUBRIC_VERSION",
    "DimensionEvidence",
    "OPS_RUBRIC_VERSION",
    "QUALITY_RUBRIC_VERSION",
    "QUALITY_SIGNAL_WEIGHTS",
    "SCORING_ENGINE_VERSION",
    "ScoringError",
    "ScoringResult",
    "TIER_OBJECTIVES",
    "TIER_ORDER",
    "TierRanking",
    "capability_completeness",
    "normalize_preference_ranking",
    "rank_all_tiers",
    "rank_candidates_for_tier",
    "resolve_preference",
    "score_and_rank",
    "score_candidates",
]
