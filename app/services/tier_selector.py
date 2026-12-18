"""Deterministic three-tier selection for Phase 3 recommendations.

The tier rules in ``rules/recommendations.yaml`` define *objectives* and a
precedence order, not a concrete ranking formula.  Phase 3 deliberately uses a
small, auditable, fixed mapping from tier to architecture preference and a
fixed fill order; it never reuses one candidate across tiers and never relaxes
hard constraints or the quality floor to fill a tier.

Fill order: ``balanced -> high_quality -> economic``.
"""

from __future__ import annotations

from typing import Mapping, Sequence

from app.schemas.architectures import ArchitectureId
from app.schemas.recommendation import ExclusionReasonCode, TierGenerationStatus, TierName
from app.schemas.recommendation_trace import CandidateTrace, TierSelectionTrace
from app.schemas.rules import TierRule

FILL_ORDER: tuple[TierName, ...] = (
    TierName.BALANCED,
    TierName.HIGH_QUALITY,
    TierName.ECONOMIC,
)

#: Fixed, documented preference order per tier.  Cost/ops-oriented tiers prefer
#: the lightest deployment forms; the quality tier prefers full local control.
TIER_ARCHITECTURE_PREFERENCE: dict[TierName, tuple[ArchitectureId, ...]] = {
    TierName.ECONOMIC: (
        ArchitectureId.LIGHTWEIGHT_API,
        ArchitectureId.HYBRID,
        ArchitectureId.PRIVATE_SINGLE_NODE,
        ArchitectureId.DISTRIBUTED,
    ),
    TierName.BALANCED: (
        ArchitectureId.LIGHTWEIGHT_API,
        ArchitectureId.HYBRID,
        ArchitectureId.PRIVATE_SINGLE_NODE,
        ArchitectureId.DISTRIBUTED,
    ),
    TierName.HIGH_QUALITY: (
        ArchitectureId.PRIVATE_SINGLE_NODE,
        ArchitectureId.DISTRIBUTED,
        ArchitectureId.HYBRID,
        ArchitectureId.LIGHTWEIGHT_API,
    ),
}

UNLOCK_BY_REASON: dict[ExclusionReasonCode, str] = {
    ExclusionReasonCode.FORBIDDEN_EGRESS: (
        "确认数据出域要求并完成必要的安全确认，或在数据不出域的前提下保留本地部署候选后重新评估。"
    ),
    ExclusionReasonCode.EXTERNAL_SERVICE_NOT_ALLOWED: (
        "确认外部服务授权范围（授权允许后重新评估），或补齐本地基础设施与 GPU 前提。"
    ),
    ExclusionReasonCode.GPU_UNAVAILABLE: (
        "补充既有服务器的 GPU 配置（catalog 或 custom 模式）或采购 GPU 资源后重新评估本地推理方案。"
    ),
    ExclusionReasonCode.BUDGET_EXCEEDED: (
        "在满足安全与合规要求的前提下调整硬预算上限或复用既有设备后重新评估。"
    ),
    ExclusionReasonCode.DATA_BOUNDARY_UNKNOWN: (
        "明确并确认数据出域边界（unknown 不视为允许）后重新评估。"
    ),
    ExclusionReasonCode.ACL_PREFILTER_MISSING: "补齐 ACL 前置过滤组件或能力后重新评估。",
    ExclusionReasonCode.REALTIME_TOOL_MISSING: (
        "补齐业务系统工具并确认实时业务系统权限后重新评估。"
    ),
    ExclusionReasonCode.HIGH_RISK_SAFEGUARD_MISSING: (
        "补齐引用、审计与人工复核等高风险管理能力后重新评估。"
    ),
    ExclusionReasonCode.INSUFFICIENT_INFORMATION: "补充缺失的输入信息（不编造默认值）后重新评估。",
    ExclusionReasonCode.QUALITY_GATE_NOT_MET: "补齐质量门槛必需能力后重新评估。",
    ExclusionReasonCode.OTHER: "按违规规则要求补齐条件后重新评估。",
}

UNLOCK_WHEN_ALL_USED = "若需生成该档位，可在后续阶段调整档位偏好或补充更多可行架构候选后重新评估。"


class TierSelectionError(ValueError):
    """Raised when tier rules are incomplete or inconsistent."""


def select_tiers(
    candidates: Sequence[CandidateTrace],
    tier_rules: Sequence[TierRule],
    *,
    extra_unlock_conditions: Sequence[str] = (),
    rankings: Mapping[TierName, Sequence[ArchitectureId]] | None = None,
) -> tuple[TierSelectionTrace, ...]:
    """Select at most one unused feasible candidate for each tier.

    ``tier_rules`` must contain exactly one rule per tier.  Missing or duplicate
    tier rules fail closed instead of silently producing a default tier.

    ``rankings`` optionally supplies a deterministic soft-scoring order per
    tier (as produced by :mod:`app.services.scoring_engine`).  Tiers without a
    ranking keep the fixed Phase 3 architecture preference.  A supplied
    ranking must cover exactly the feasible candidates, without duplicates and
    without infeasible or unknown candidates; anything else fails closed.
    Rankings only change the order in which feasible, unused candidates are
    tried: hard constraints, the quality floor and candidate uniqueness are
    never relaxed.
    """
    by_template: dict[ArchitectureId, CandidateTrace] = {}
    for candidate in candidates:
        if candidate.template_id in by_template:
            raise TierSelectionError(
                f"duplicate architecture candidate: {candidate.template_id.value}"
            )
        by_template[candidate.template_id] = candidate

    rules_by_tier: dict[TierName, TierRule] = {}
    for rule in tier_rules:
        tier = rule.action.tier
        if tier in rules_by_tier:
            raise TierSelectionError(f"duplicate tier rule for tier {tier.value}")
        rules_by_tier[tier] = rule
    missing = [tier.value for tier in FILL_ORDER if tier not in rules_by_tier]
    if missing:
        raise TierSelectionError(
            f"missing tier rule(s) in recommendations catalog: {', '.join(missing)}"
        )

    ranking_map: dict[TierName, tuple[ArchitectureId, ...]] = {}
    feasible_ids = {
        candidate.template_id for candidate in candidates if candidate.feasible
    }
    if rankings is not None:
        for raw_tier, raw_ids in rankings.items():
            if isinstance(raw_tier, TierName):
                tier = raw_tier
            else:
                try:
                    tier = TierName(raw_tier)
                except ValueError as exc:
                    raise TierSelectionError(
                        f"unknown tier in ranking: {raw_tier!r}"
                    ) from exc
            if tier in ranking_map:
                raise TierSelectionError(f"duplicate ranking for tier {tier.value}")
            ids = tuple(raw_ids)
            if len(set(ids)) != len(ids):
                raise TierSelectionError(
                    f"ranking for tier {tier.value} contains duplicate template ids"
                )
            for template_id in ids:
                if not isinstance(template_id, ArchitectureId):
                    raise TierSelectionError(
                        f"ranking for tier {tier.value} contains non-architecture id "
                        f"{template_id!r}"
                    )
                candidate = by_template.get(template_id)
                if candidate is None:
                    raise TierSelectionError(
                        f"ranking for tier {tier.value} references unknown template "
                        f"{template_id.value}"
                    )
                if not candidate.feasible:
                    raise TierSelectionError(
                        f"ranking for tier {tier.value} includes infeasible candidate "
                        f"{template_id.value}"
                    )
            if set(ids) != feasible_ids:
                raise TierSelectionError(
                    f"ranking for tier {tier.value} must cover exactly the feasible "
                    "candidates"
                )
            ranking_map[tier] = ids

    used: set[ArchitectureId] = set()
    traces: list[TierSelectionTrace] = []
    extra_unlock = tuple(dict.fromkeys(extra_unlock_conditions))

    for fill_index, tier in enumerate(FILL_ORDER):
        rule = rules_by_tier[tier]
        if tier in ranking_map:
            preference = ranking_map[tier]
            ranked = True
        else:
            preference = TIER_ARCHITECTURE_PREFERENCE[tier]
            ranked = False
        chosen: CandidateTrace | None = None
        skipped: list[ArchitectureId] = []
        for template_id in preference:
            candidate = by_template.get(template_id)
            if candidate is None:
                skipped.append(template_id)
                continue
            if not candidate.feasible:
                skipped.append(template_id)
                continue
            if template_id in used:
                skipped.append(template_id)
                continue
            chosen = candidate
            break

        if chosen is not None:
            used.add(chosen.template_id)
            if ranked:
                selection_reason = (
                    f"按软评分排序选择 {chosen.template_id.value}：档位 {tier.value} 的候选顺序"
                    "来自确定性软评分（权重、依据与置信度见 trace.soft_scores），同分按模板标识"
                    "稳定序处理；该候选可行且尚未用于其他档位。"
                )
            else:
                selection_reason = (
                    f"按固定填充顺序第 {fill_index + 1} 位（{tier.value}）与固定架构偏好顺序选择 "
                    f"{chosen.template_id.value}：该候选可行且尚未用于其他档位。"
                )
            traces.append(
                TierSelectionTrace(
                    tier=tier,
                    rule_id=rule.id,
                    rule_version=rule.version,
                    priority=rule.priority,
                    description=rule.description,
                    reason=rule.reason,
                    optimize_order=tuple(rule.action.optimize_order),
                    precedence=tuple(rule.action.precedence),
                    is_default=rule.action.is_default,
                    fill_order=fill_index,
                    preference_order=preference,
                    selected_template_id=chosen.template_id,
                    status=TierGenerationStatus.GENERATED,
                    selection_reason=selection_reason,
                    skipped_template_ids=tuple(skipped),
                    unlock_conditions=(),
                )
            )
            continue

        feasible_templates = [
            template_id
            for template_id in preference
            if template_id in by_template and by_template[template_id].feasible
        ]
        any_feasible = any(candidate.feasible for candidate in candidates)
        if any_feasible and feasible_templates:
            if ranked:
                reason = (
                    f"档位 {tier.value} 的软评分排序中所有可行候选均已用于其他档位；"
                    "按软评分排序不重复使用候选，也不降低硬约束或质量门槛。"
                )
            else:
                reason = (
                    f"档位 {tier.value} 的候选偏好顺序中所有可行候选均已用于其他档位；"
                    "阶段 3 按固定偏好不重复使用候选，也不降低硬约束或质量门槛。"
                )
            unlock = [UNLOCK_WHEN_ALL_USED]
        else:
            reason = (
                f"不存在满足硬约束、质量门槛与策略前置条件的可行候选，"
                f"档位 {tier.value} 无法生成方案；不会伪造候选或降低约束。"
            )
            unlock = []
        # Collect actionable unlock conditions from every blocked candidate,
        # in deterministic candidate order.
        for candidate in candidates:
            if candidate.feasible:
                continue
            for violation in candidate.violations:
                unlock.extend(violation.unlock_conditions)
                suggestion = UNLOCK_BY_REASON.get(violation.reason_code)
                if suggestion is not None:
                    unlock.append(suggestion)
        unlock.extend(extra_unlock)
        unlock = list(dict.fromkeys(unlock))
        if not unlock:
            unlock = [UNLOCK_WHEN_ALL_USED]
        traces.append(
            TierSelectionTrace(
                tier=tier,
                rule_id=rule.id,
                rule_version=rule.version,
                priority=rule.priority,
                description=rule.description,
                reason=rule.reason,
                optimize_order=tuple(rule.action.optimize_order),
                precedence=tuple(rule.action.precedence),
                is_default=rule.action.is_default,
                fill_order=fill_index,
                preference_order=preference,
                selected_template_id=None,
                status=TierGenerationStatus.NOT_GENERATED,
                selection_reason=reason,
                skipped_template_ids=tuple(skipped),
                unlock_conditions=tuple(unlock),
            )
        )
    return tuple(traces)


def preference_for(tier: TierName) -> tuple[ArchitectureId, ...]:
    """Return the fixed architecture preference for *tier*."""
    return TIER_ARCHITECTURE_PREFERENCE[tier]


__all__ = [
    "FILL_ORDER",
    "TIER_ARCHITECTURE_PREFERENCE",
    "UNLOCK_BY_REASON",
    "UNLOCK_WHEN_ALL_USED",
    "TierSelectionError",
    "preference_for",
    "select_tiers",
]
