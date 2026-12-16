"""Deterministic Phase 3 recommendation engine.

Pipeline (no LLM, no document analysis, no formal cost data)::

    CompanyProfile
      -> assess_company_profile (existing input assessment / confirmations)
      -> RuleEvaluator.evaluate (hard constraints + strategy policies)
      -> build_architecture_candidates (four templates, capability closure,
         hard-constraint filtering, quality floor, prerequisite checks)
      -> select_tiers (fixed fill order, no candidate reuse, no constraint
         relaxation)
      -> Recommendation + RecommendationTrace (full audit trail)

The engine is a pure function of the profile and the loaded rule/template
catalogs: IDs, snapshot IDs, ordering and messages are all derived
deterministically, so identical inputs yield a byte-identical recommendation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Mapping, Sequence

from app.schemas.architectures import (
    ArchitectureCatalog,
    ArchitectureId,
    CapabilityId,
    ComponentId,
)
from app.schemas.common import (
    FIELD_PATH_PATTERN,
    Confidence,
    CurrencySpec,
    Issue,
    MoneyRange,
    RuleReference,
    ValueStatus,
    canonical_json_digest,
)
from app.schemas.catalogs import CatalogSnapshot, PriceKind, PricingCostType
from app.schemas.company_profile import (
    CompanyProfile,
    DeploymentMode,
    FileFormat,
    PreferenceDimension,
)
from app.schemas.costing import SnapshotOrigin, is_test_only_catalog_item
from app.schemas.input_validation import (
    InputAssessment,
    assess_company_profile,
)
from app.schemas.scoring import SoftScoreProfile
from app.schemas.benchmark_provenance import BenchmarkProvenance
from app.schemas.workload_profile import WorkloadProfileResult
from app.schemas.policy_rules import (
    RuleEvaluationResult,
    RuleHit,
)
from app.schemas.recommendation import (
    CandidateType,
    ComponentType,
    CostCategory,
    CostEstimate,
    CostPeriodEstimate,
    CostStatus,
    ExcludedCandidate,
    ExcludedOption,
    ExclusionReasonCode,
    GeneratedSolution,
    NoSolution,
    NoSolutionReason,
    QualityGateReference,
    QualityGateVerdict,
    Recommendation,
    RecommendationReferences,
    RecommendationStatus,
    ResourceRequirement,
    ResourceType,
    Risk,
    RiskCode,
    SolutionComponent,
    TierGenerationStatus,
    TierName,
    TierResult,
)
from app.schemas.recommendation_trace import (
    CandidateTrace,
    ConfirmationTrace,
    QualityFloorTrace,
    RecommendationTrace,
    RuleEvaluationTrace,
    TierSelectionTrace,
)
from app.schemas.rules import QualityFloorRule, TierRule
from app.services.architecture_candidates import (
    ARCHITECTURE_NAME_BY_ID,
    COMPONENT_NAME_BY_ID,
    COMPONENT_TYPE_BY_ID,
    CandidateBuildResult,
    build_architecture_candidates,
)
from app.services.catalog_loader import (
    RuleCatalogSet,
    load_architectures,
    load_rule_catalogs,
)
from app.services.cost_engine import (
    CostBudget,
    CostLineOrigin,
    CostLineRequest,
    CostQuantity,
    CostRequest,
    calculate_cost,
    cost_quantity_from_derived,
    cost_storage_quantity_from_derived,
)
from app.services.rule_evaluator import RuleEvaluator
from app.services.scoring_engine import (
    DimensionEvidence,
    ScoringError,
    score_and_rank,
)
from app.services.tier_selector import (
    UNLOCK_BY_REASON,
    select_tiers,
)

RECOMMENDATION_ENGINE_VERSION = "1.0.0"

PRICE_SNAPSHOT_ID = "price_snapshot_phase3_unknown"
COST_FORMULA_ID = "cost_unknown_phase3"
COST_FORMULA_VERSION = "1.0.0"

#: Quality-floor rule id assumed by the trace contract.
QUALITY_FLOOR_RULE_ID = "quality_floor_default"

#: Mapping from rule-effect confirmation domain codes to the T2 assessment
#: confirmation codes used by the input-validation contract.
_CONFIRMATION_CODE_BY_DOMAIN: dict[str, str] = {
    "data_boundary_confirmation": "unknown_data_boundary_confirmation",
    "external_service_confirmation": "unknown_external_service_confirmation",
    "acl_requirement_confirmation": "unknown_security_rule_confirmation",
    "high_risk_safeguards_confirmation": "unknown_high_risk_safeguards_confirmation",
    "realtime_integration_confirmation": "unknown_realtime_integration_confirmation",
    "budget_cap_confirmation": "unknown_budget_boundary_confirmation",
}

_CONFIRMATION_SUGGESTION: dict[str, str] = {
    "unknown_data_boundary_public_api_confirmation": (
        "请在重新评估前明确数据出域边界并确认是否允许公共模型 API 承载相关数据；unknown 不视为允许。"
    ),
    "unknown_data_boundary_confirmation": (
        "请在重新评估前明确数据出域边界并完成必要的人工确认；unknown 不视为允许。"
    ),
    "unknown_external_service_confirmation": (
        "请在重新评估前确认外部服务授权范围与允许区域。"
    ),
    "unknown_security_rule_confirmation": (
        "请在重新评估前确认 ACL 前置过滤等安全规则要求。"
    ),
    "unknown_high_risk_safeguards_confirmation": (
        "请在重新评估前确认来源引用、审计与人工复核等高风险管理要求。"
    ),
    "unknown_realtime_integration_confirmation": (
        "请在重新评估前确认实时业务系统需求与外部服务授权。"
    ),
    "unknown_budget_boundary_confirmation": (
        "请在重新评估前确认一次性预算、月度预算及是否为硬上限；未知预算不视为 0 或无限预算。"
    ),
}

_CONFIRMATION_LABEL: dict[str, str] = {
    "data_boundary_confirmation": "数据出域边界",
    "external_service_confirmation": "外部服务授权与区域",
    "acl_requirement_confirmation": "ACL 前置过滤要求",
    "high_risk_safeguards_confirmation": "高风险保障要求",
    "realtime_integration_confirmation": "实时业务系统集成需求与权限",
    "budget_cap_confirmation": "预算硬上限边界",
}

_GENERIC_UNLOCK = "在满足全部硬约束、安全确认与模板前置条件后重新评估。"
_GENERIC_UNLOCK_WHEN_ALL_USED = (
    "若需生成该档位，可在后续阶段调整档位偏好或补充更多可行架构候选后重新评估。"
)


class RecommendationEngineError(ValueError):
    """Raised when the rule/template catalog or evaluation cannot be trusted."""


@dataclass(frozen=True)
class RecommendationResult:
    """A recommendation together with the full deterministic audit trail."""

    recommendation: Recommendation
    trace: RecommendationTrace
    assessment: InputAssessment
    evaluation: RuleEvaluationResult
    candidates: tuple[CandidateTrace, ...]


# ---------------------------------------------------------------------------
# Catalog helpers
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def default_rule_catalogs() -> RuleCatalogSet:
    return load_rule_catalogs()


@lru_cache(maxsize=1)
def default_architectures() -> ArchitectureCatalog:
    return load_architectures()


def _resolve_quality_floor(catalogs: RuleCatalogSet) -> QualityFloorRule:
    rules = [
        rule
        for rule in catalogs.recommendations.rules
        if rule.kind == "quality_floor"
    ]
    if not rules:
        raise RecommendationEngineError(
            "recommendations catalog has no quality_floor rule; refusing to recommend "
            "without a quality gate (fail closed)"
        )
    if len(rules) > 1:
        raise RecommendationEngineError(
            "recommendations catalog has multiple quality_floor rules: "
            + ", ".join(rule.id for rule in rules)
        )
    return rules[0]  # type: ignore[return-value]


def _resolve_tier_rules(catalogs: RuleCatalogSet) -> tuple[TierRule, ...]:
    rules = [
        rule
        for rule in catalogs.recommendations.rules
        if rule.kind == "tier_definition"
    ]
    tiers = [rule.action.tier for rule in rules]
    if len(set(tiers)) != len(tiers):
        raise RecommendationEngineError("duplicate tier_definition rule for the same tier")
    missing = [tier.value for tier in TierName if tier not in tiers]
    if missing:
        raise RecommendationEngineError(
            "recommendations catalog is missing tier_definition rule(s): "
            + ", ".join(sorted(missing))
        )
    return tuple(rules)


# ---------------------------------------------------------------------------
# Validation / text helpers
# ---------------------------------------------------------------------------
def _truncate(text: str, limit: int) -> str:
    cleaned = " ".join(str(text).split())
    if not cleaned:
        return "（无说明）"
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


_FIELD_PATH_RE = re.compile(FIELD_PATH_PATTERN)


def _valid_field_paths(paths: Sequence[str], limit: int = 50) -> tuple[str, ...]:
    out: list[str] = []
    for path in paths:
        if len(out) >= limit:
            break
        if isinstance(path, str) and _FIELD_PATH_RE.fullmatch(path) and path not in out:
            out.append(path)
    return tuple(out)


def _dedupe_refs(refs: Sequence[RuleReference], limit: int = 50) -> tuple[RuleReference, ...]:
    seen: set[tuple[str, str]] = set()
    out: list[RuleReference] = []
    for ref in refs:
        if len(out) >= limit:
            break
        key = (ref.rule_id, ref.rule_version)
        if key in seen:
            continue
        seen.add(key)
        out.append(ref)
    return tuple(out)


def _hit_ref(hit: RuleHit) -> RuleReference:
    return RuleReference(rule_id=hit.rule_id, rule_version=hit.rule_version)


def _hit_fields(hit: RuleHit) -> tuple[str, ...]:
    return _valid_field_paths([m.field for m in hit.matched_inputs if m.field])


def _unique(values: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(values))


# ---------------------------------------------------------------------------
# Confidence
# ---------------------------------------------------------------------------
def _compute_confidence(
    profile: CompanyProfile, assessment: InputAssessment
) -> "Confidence":
    # Imported lazily to keep the enum import list tidy.
    from app.schemas.common import Confidence

    if profile.confidence is Confidence.LOW:
        return Confidence.LOW
    if assessment.unknown_fields or assessment.required_confirmations:
        # Insufficient / unknown input never yields better than low confidence.
        return Confidence.LOW
    if profile.confidence is Confidence.MEDIUM:
        return Confidence.MEDIUM
    return Confidence.HIGH


# ---------------------------------------------------------------------------
# Confirmations
# ---------------------------------------------------------------------------
def _confirmation_code_for_domain(domain: str, profile: CompanyProfile) -> str:
    if domain == "data_boundary_confirmation":
        if profile.deployment.deployment_mode is DeploymentMode.PUBLIC_MODEL_API:
            return "unknown_data_boundary_public_api_confirmation"
        return "unknown_data_boundary_confirmation"
    code = _CONFIRMATION_CODE_BY_DOMAIN.get(domain)
    if code is None:
        raise RecommendationEngineError(
            f"rule effect requires unknown confirmation domain {domain!r}; "
            "mapping it silently is not allowed (fail closed)"
        )
    return code


@dataclass(frozen=True)
class _ConfirmationBundle:
    confirmations: tuple[Issue, ...]
    traces: tuple[ConfirmationTrace, ...]


def _collect_confirmations(
    profile: CompanyProfile,
    assessment: InputAssessment,
    hits: Sequence[RuleHit],
) -> _ConfirmationBundle:
    """Merge T2 assessment confirmations with rule-effect confirmations.

    Assessment issues are kept verbatim (message and field paths); rule-only
    confirmations get a deterministic message derived from the rule.  The trace
    records both domain codes and the rules that requested them.
    """

    issues: dict[str, Issue] = {}
    order: list[str] = []
    assessment_codes: set[str] = set()
    for issue in assessment.required_confirmations:
        if issue.code not in issues:
            issues[issue.code] = issue
            order.append(issue.code)
            assessment_codes.add(issue.code)

    rule_codes: dict[str, list[str]] = {}
    rule_refs: dict[str, list[RuleReference]] = {}
    rule_fields: dict[str, list[str]] = {}
    for hit in hits:
        for domain in hit.effects.require_confirmations:
            code = _confirmation_code_for_domain(domain, profile)
            rule_codes.setdefault(code, [])
            if domain not in rule_codes[code]:
                rule_codes[code].append(domain)
            rule_refs.setdefault(code, []).append(_hit_ref(hit))
            rule_fields.setdefault(code, []).extend(_hit_fields(hit))
            if code not in issues:
                fields = _valid_field_paths(rule_fields[code])
                message = _truncate(
                    f"规则 {hit.rule_id} 要求人工确认{_CONFIRMATION_LABEL.get(domain, domain)}："
                    f"{hit.reason}",
                    480,
                )
                issues[code] = Issue(
                    code=code,
                    message=message,
                    field_paths=list(fields),
                    suggestion=_CONFIRMATION_SUGGESTION.get(code),
                )
                order.append(code)

    traces: list[ConfirmationTrace] = []
    for code in order:
        trace_fields = list(_valid_field_paths(
            [
                *issues[code].field_paths,
                *rule_fields.get(code, []),
            ]
        ))
        in_assessment = code in assessment_codes
        in_rules = bool(rule_codes.get(code))
        if in_assessment and in_rules:
            source = "both"
        elif in_rules:
            source = "rule_effect"
        else:
            source = "input_assessment"
        traces.append(
            ConfirmationTrace(
                confirmation_code=code,
                domain_codes=tuple(rule_codes.get(code, [])),
                source=source,
                rule_refs=_dedupe_refs(rule_refs.get(code, [])),
                field_paths=tuple(trace_fields),
            )
        )
    return _ConfirmationBundle(
        confirmations=tuple(issues[code] for code in order),
        traces=tuple(traces),
    )


# ---------------------------------------------------------------------------
# Risks / missing information
# ---------------------------------------------------------------------------
def _scan_ratio_preset(profile: CompanyProfile) -> str | None:
    return profile.documents.scan_ratio.preset


def _has_image_scan(profile: CompanyProfile) -> bool:
    return FileFormat.IMAGE_SCAN in profile.documents.file_formats


def _budget_unknown(profile: CompanyProfile) -> bool:
    from app.schemas.common import ValueStatus

    budget = profile.budget_preferences
    return (
        budget.one_time_budget.value_status is ValueStatus.UNKNOWN
        or budget.monthly_budget.value_status is ValueStatus.UNKNOWN
        or budget.budget_is_hard_cap == "unknown"
    )


def _build_risks(
    profile: CompanyProfile,
    hits: Sequence[RuleHit],
    missing_information: Sequence[Issue],
    confidence: "Confidence",
) -> list[Risk]:
    risks: list[Risk] = []

    risks.append(
        Risk(
            risk_code=RiskCode.PRICE_UNKNOWN,
            summary="缺少正式成本数据，成本保持 unknown。",
            description=(
                "阶段 3 不依赖正式成本与报价数据，所有生成方案的成本状态均为 unknown，"
                "未计算任何金额，也未用 0 代替未知。"
            ),
            impact="在取得正式成本数据前，无法据此完成预算符合性比较或投资回报测算。",
            severity="low",
            mitigation="阶段 4 接入正式成本数据与公式版本后重新评估；当前将成本仅作为待补信息展示。",
        )
    )

    if _budget_unknown(profile):
        paths: list[str] = []
        if profile.budget_preferences.one_time_budget.value_status.value == "unknown":
            paths.append("budget_preferences.one_time_budget")
        if profile.budget_preferences.monthly_budget.value_status.value == "unknown":
            paths.append("budget_preferences.monthly_budget")
        if profile.budget_preferences.budget_is_hard_cap == "unknown":
            paths.append("budget_preferences.budget_is_hard_cap")
        risks.append(
            Risk(
                risk_code=RiskCode.BUDGET_UNKNOWN,
                summary="预算范围或硬上限标志为 unknown。",
                description=(
                    "一次性预算、月度预算或硬上限标志仍为 unknown；未知预算不被当作 0、"
                    "无限预算或确定可承受。"
                ),
                impact="无法确认方案是否超出预算或是否触发零硬预算排除。",
                severity="medium",
                mitigation="确认一次性预算、月度预算与是否为硬上限后重新评估。",
                field_paths=list(_valid_field_paths(paths)),
            )
        )

    scan_preset = _scan_ratio_preset(profile)
    if (scan_preset in {"some", "many", "most", "all"}) or _has_image_scan(profile):
        risks.append(
            Risk(
                risk_code=RiskCode.OCR_QUALITY,
                summary="文档包含扫描件或扫描比例较高，解析与引用质量存在风险。",
                description=(
                    f"文档格式包含 image_scan={_has_image_scan(profile)}，"
                    f"扫描比例预设为 {scan_preset or 'unknown'}。"
                    "OCR 识别误差可能影响检索、引用与审计准确性。"
                ),
                impact="结构化字段、引用原文或审计记录可能因 OCR 误差而不可靠。",
                severity="medium",
                mitigation="导入样本验证 OCR 识别质量与引用定位；在质量未验证前保留人工复核与审计能力。",
                field_paths=list(
                    _valid_field_paths(
                        ["documents.file_formats", "documents.scan_ratio"]
                    )
                ),
            )
        )

    data_boundary_hits = [
        hit
        for hit in hits
        if hit.rule_id
        in {
            "fail_closed_on_unknown_data_boundary",
            "fail_closed_on_unknown_external_service_permission",
        }
    ]
    if data_boundary_hits:
        risks.append(
            Risk(
                risk_code=RiskCode.DATA_BOUNDARY_UNKNOWN,
                summary="数据出域边界或外部服务授权为 unknown，公共模型方案被 fail-closed 排除。",
                description=(
                    "规则求值结果为 unknown：数据出域边界或外部服务授权尚未确认。"
                    "unknown 不被视为允许，涉及公共模型 API/外部服务的候选已被排除并需要人工确认。"
                ),
                impact="在边界确认前只能考虑数据不出域的本地部署候选；公共模型 API 方案不可用。",
                severity="high",
                mitigation="明确数据出域与外部服务授权边界，并在重新评估前完成人工确认。",
                field_paths=list(
                    _valid_field_paths(
                        [path for hit in data_boundary_hits for path in _hit_fields(hit)]
                    )
                ),
                rule_refs=list(_dedupe_refs([_hit_ref(hit) for hit in data_boundary_hits])),
            )
        )

    human_review_hits = [
        hit
        for hit in hits
        if hit.rule_id
        in {"require_human_review_when_requested", "require_high_risk_safeguards"}
    ]
    if human_review_hits:
        risks.append(
            Risk(
                risk_code=RiskCode.HUMAN_REVIEW_REQUIRED,
                summary="方案要求人工复核能力。",
                description=(
                    "高风险决策支持或显式要求触发人工复核规则；生成方案必须包含人工复核控制台与相应能力，"
                    "且人工复核不能被自动化流程替代。"
                ),
                impact="若人工复核未实际执行，高风险输出可能未经必要审查即被采用。",
                severity="high",
                mitigation="按规则配置人工复核控制台与复核流程，并对复核记录进行审计。",
                field_paths=list(
                    _valid_field_paths(
                        [path for hit in human_review_hits for path in _hit_fields(hit)]
                    )
                ),
                rule_refs=list(
                    _dedupe_refs([_hit_ref(hit) for hit in human_review_hits])
                ),
            )
        )

    audit_hits = [
        hit
        for hit in hits
        if hit.rule_id
        in {"require_audit_when_requested", "require_high_risk_safeguards"}
    ]
    if audit_hits:
        risks.append(
            Risk(
                risk_code=RiskCode.AUDIT_REQUIRED,
                summary="方案要求审计记录能力。",
                description=(
                    "显式要求或高风险决策支持触发审计规则；生成方案必须包含审计日志服务与审计能力，"
                    "审计记录应覆盖检索、生成与人工复核关键操作。"
                ),
                impact="缺少审计会削弱事后追责与合规检查能力。",
                severity="high",
                mitigation="按规则启用审计日志服务并明确审计保留与检查流程。",
                field_paths=list(
                    _valid_field_paths(
                        [path for hit in audit_hits for path in _hit_fields(hit)]
                    )
                ),
                rule_refs=list(_dedupe_refs([_hit_ref(hit) for hit in audit_hits])),
            )
        )

    if confidence.value == "low":
        risks.append(
            Risk(
                risk_code=RiskCode.LOW_CONFIDENCE,
                summary="输入信息不足或置信度为 low，推荐结果置信度低。",
                description=(
                    "公司档案置信度为 low，或存在大量 unknown 输入；推荐仅基于现有确定性规则，"
                    "不能替代对缺失信息的确认。"
                ),
                impact="方案选择可能因关键输入缺失而不稳定，需补齐信息后重新评估。",
                severity="high",
                mitigation="补充缺失的输入信息并重新评估；不要把 unknown 当作已知或允许。",
            )
        )

    if missing_information:
        paths = _valid_field_paths(
            [path for issue in missing_information for path in issue.field_paths]
        )
        risks.append(
            Risk(
                risk_code=RiskCode.MISSING_INFORMATION,
                summary="存在缺失或未确认的输入信息。",
                description=(
                    "输入评估给出了缺失信息/警告项："
                    + "、".join(issue.code for issue in missing_information)
                    + "。阶段 3 不编造缺失字段的默认值。"
                ),
                impact="缺失信息可能导致容量、成本或合规判断不完整。",
                severity="medium",
                mitigation="按缺失信息列表补充输入并重新评估，不将 unknown 视为默认值。",
                field_paths=list(paths),
            )
        )

    return risks


# ---------------------------------------------------------------------------
# Solutions
# ---------------------------------------------------------------------------
def _currency_spec(profile: CompanyProfile):
    from app.schemas.common import CurrencySpec

    budget = profile.budget_preferences
    return CurrencySpec(code=budget.currency, other_text=budget.currency_other)


def _cost_estimate(profile: CompanyProfile, confidence: "Confidence") -> CostEstimate:
    from app.schemas.common import MoneyRange, ValueStatus

    currency = _currency_spec(profile)
    unknown_amount = lambda: MoneyRange(  # noqa: E731
        value_status=ValueStatus.UNKNOWN,
        currency=currency,
        unit="major",
    )
    return CostEstimate(
        status=CostStatus.UNKNOWN,
        currency=currency,
        one_time=CostPeriodEstimate(period="one_time", amount=unknown_amount()),
        monthly=CostPeriodEstimate(period="monthly", amount=unknown_amount()),
        price_snapshot_id=PRICE_SNAPSHOT_ID,
        formula_id=COST_FORMULA_ID,
        formula_version=COST_FORMULA_VERSION,
        region="未指定（阶段 3 无正式成本数据）",
        tax_basis="未指定（阶段 3 无正式成本数据）",
        includes_operations=True,
        includes_monitoring=True,
        includes_manual_review=True,
        included_categories=[
            CostCategory.DOCUMENT_INGESTION,
            CostCategory.VECTOR_INDEX_STORAGE,
            CostCategory.RETRIEVAL_RERANK_COMPUTE,
            CostCategory.GENERATION_INFERENCE,
            CostCategory.SERVER_DEPRECIATION,
            CostCategory.POWER_AND_HOSTING,
            CostCategory.MONITORING_AND_EVALUATION,
            CostCategory.MANUAL_REVIEW,
        ],
        excluded_categories=[
            CostCategory.INCREMENTAL_UPDATE,
            CostCategory.NETWORK,
            CostCategory.OTHER,
        ],
        confidence=confidence,
        assumptions=[
            "阶段 3 不依赖正式成本、报价或账单数据；两期成本均保持 unknown，不编造金额。"
        ],
        notes=[
            "成本状态 unknown 表示尚未取得正式成本数据；未用 0 代替未知。",
            "本方案不使用大模型、文档分析或正式成本数据。",
        ],
    )


# ---------------------------------------------------------------------------
# Phase 6: deterministic cost estimation and soft-scoring integration
# ---------------------------------------------------------------------------
_CLOUD_PRICE_KINDS = (PriceKind.CLOUD_RECURRING, PriceKind.API_USAGE)
_PURCHASE_PRICE_KINDS = (PriceKind.PURCHASE,)


def _catalog_has_known_price(catalog_snapshot: CatalogSnapshot) -> bool:
    """True when the pricing catalog carries at least one known price."""
    return any(
        item.price.status is ValueStatus.KNOWN
        for item in catalog_snapshot.catalogs.pricing.items
    )


def _cost_snapshot_origin(catalog_snapshot: CatalogSnapshot) -> SnapshotOrigin:
    items = (
        *catalog_snapshot.catalogs.pricing.items,
        *catalog_snapshot.catalogs.hardware.items,
    )
    if any(is_test_only_catalog_item(item) for item in items):
        return SnapshotOrigin.TEST_ONLY
    return SnapshotOrigin.PRODUCTION


def _pick_pricing_item(
    catalog_snapshot: CatalogSnapshot,
    cost_type: PricingCostType,
    allowed_kinds: Sequence[PriceKind],
):
    """Deterministically pick the first matching catalog item by id."""
    items = sorted(
        (
            item
            for item in catalog_snapshot.catalogs.pricing.items
            if item.cost_type is cost_type and item.price_kind in allowed_kinds
        ),
        key=lambda item: item.id,
    )
    return items[0] if items else None


def _unknown_quantity(unit: str, basis: str) -> CostQuantity:
    return CostQuantity.unknown(unit=unit, basis=basis)


def _derived_request_quantity(
    workload: WorkloadProfileResult | None, unit: str, basis: str
) -> CostQuantity:
    if workload is None:
        return _unknown_quantity(
            unit, f"{basis}；未提供阶段 4 负载估算，保持 unknown（不按 0 处理）"
        )
    volume = getattr(workload, "request_volume", None)
    estimate = getattr(volume, "monthly_requests", None) if volume is not None else None
    if estimate is None:
        return _unknown_quantity(
            unit, f"{basis}；阶段 4 负载估算缺少 monthly_requests，保持 unknown"
        )
    return cost_quantity_from_derived(
        estimate,
        basis=f"{basis}；来源：阶段 4 负载估算 request_volume.monthly_requests",
        unit=unit,
    )


def _derived_token_quantity(
    workload: WorkloadProfileResult | None,
    attribute: str,
    unit: str,
    basis: str,
) -> CostQuantity:
    if workload is None:
        return _unknown_quantity(
            unit, f"{basis}；未提供阶段 4 负载估算，保持 unknown（不按 0 处理）"
        )
    tokens = getattr(workload, "tokens", None)
    estimate = getattr(tokens, attribute, None) if tokens is not None else None
    if estimate is None:
        return _unknown_quantity(
            unit, f"{basis}；阶段 4 负载估算缺少 tokens.{attribute}，保持 unknown"
        )
    return cost_quantity_from_derived(
        estimate,
        basis=f"{basis}；来源：阶段 4 负载估算 tokens.{attribute}",
        unit=unit,
    )


def _derived_storage_quantity(workload: WorkloadProfileResult | None) -> CostQuantity:
    if workload is None:
        return _unknown_quantity(
            "gb", "存储量；未提供阶段 4 负载估算，保持 unknown（不按 0 处理）"
        )
    documents = getattr(workload, "documents", None)
    metric = (
        getattr(documents, "total_storage_bytes", None)
        if documents is not None
        else None
    )
    if metric is None:
        return _unknown_quantity(
            "gb", "存储量；阶段 4 负载估算缺少 documents.total_storage_bytes，保持 unknown"
        )
    estimate = getattr(metric, "sample_extrapolated", None) or getattr(
        metric, "manual", None
    )
    if estimate is None:
        return _unknown_quantity("gb", "存储量；阶段 4 存储估算缺失，保持 unknown")
    return cost_storage_quantity_from_derived(
        estimate,
        basis=(
            "存储量；来源：阶段 4 负载估算 documents.total_storage_bytes"
            "（样本外推优先，否则手动估算）"
        ),
    )


def _build_cost_request(
    profile: CompanyProfile,
    candidate: CandidateTrace,
    catalog_snapshot: CatalogSnapshot,
    workload: WorkloadProfileResult | None,
) -> CostRequest | None:
    """Build a deterministic cost request for one candidate from its components.

    Only quantities with an explicit source (stage-4 workload estimates or an
    explicit pricing unit such as one month / one project) are known; every
    other quantity stays ``unknown`` and is never treated as 0.  Missing catalog
    items are still listed as required lines so the cost engine reports them as
    missing/incomplete instead of silently dropping the cost.
    """
    component_ids = {component_id.value for component_id in candidate.component_ids}
    origin = _cost_snapshot_origin(catalog_snapshot)
    tid = candidate.template_id.value
    lines: list[CostLineRequest] = []
    included_monitoring = False

    def add_line(
        line_key: str,
        label: str,
        category: CostCategory,
        line_origin: CostLineOrigin,
        cost_type: PricingCostType,
        allowed_kinds: Sequence[PriceKind],
        quantity: CostQuantity,
    ):
        item = _pick_pricing_item(catalog_snapshot, cost_type, allowed_kinds)
        pricing_item_id = (
            item.id if item is not None else f"stage6-unavailable-{cost_type.value}"
        )
        lines.append(
            CostLineRequest(
                line_id=f"{tid}-{line_key}",
                label=label,
                category=category,
                origin=line_origin,
                pricing_item_id=pricing_item_id,
                quantity=quantity,
                required=True,
            )
        )
        return item

    if "local_llm_inference" in component_ids:
        add_line(
            "construction",
            "本地部署实施服务（按一个项目计价）",
            CostCategory.OTHER,
            CostLineOrigin.LOCAL_NEW_PURCHASE,
            PricingCostType.ONE_TIME_CONSTRUCTION,
            _PURCHASE_PRICE_KINDS,
            CostQuantity.known(
                1,
                1,
                unit="project",
                basis="按一个部署项目计（数量是明确计价单位，不代表金额假设）",
            ),
        )
        add_line(
            "hardware",
            "本地推理硬件采购",
            CostCategory.SERVER_DEPRECIATION,
            CostLineOrigin.LOCAL_NEW_PURCHASE,
            PricingCostType.ONE_TIME_HARDWARE,
            _PURCHASE_PRICE_KINDS,
            _unknown_quantity(
                "unit", "硬件数量与规格未由输入提供，保持 unknown（不按 0 处理）"
            ),
        )
    if "vector_store" in component_ids:
        add_line(
            "storage",
            "向量与索引云存储（月）",
            CostCategory.VECTOR_INDEX_STORAGE,
            CostLineOrigin.CLOUD_OR_API,
            PricingCostType.CLOUD_STORAGE,
            _CLOUD_PRICE_KINDS,
            _derived_storage_quantity(workload),
        )
    if "retrieval_service" in component_ids:
        add_line(
            "retrieval",
            "检索/重排请求",
            CostCategory.RETRIEVAL_RERANK_COMPUTE,
            CostLineOrigin.CLOUD_OR_API,
            PricingCostType.RETRIEVAL,
            _CLOUD_PRICE_KINDS,
            _derived_request_quantity(workload, "requests", "检索请求量"),
        )
    if "public_llm_api" in component_ids:
        add_line(
            "llm-input",
            "外部模型 API 输入 token",
            CostCategory.GENERATION_INFERENCE,
            CostLineOrigin.CLOUD_OR_API,
            PricingCostType.MODEL_API_INPUT_TOKENS,
            _CLOUD_PRICE_KINDS,
            _derived_token_quantity(
                workload, "monthly_input_tokens", "tokens", "输入 token 量"
            ),
        )
        add_line(
            "llm-output",
            "外部模型 API 输出 token",
            CostCategory.GENERATION_INFERENCE,
            CostLineOrigin.CLOUD_OR_API,
            PricingCostType.MODEL_API_OUTPUT_TOKENS,
            _CLOUD_PRICE_KINDS,
            _derived_token_quantity(
                workload, "monthly_output_tokens", "tokens", "输出 token 量"
            ),
        )
    if "monitoring" in component_ids:
        monitoring_item = _pick_pricing_item(
            catalog_snapshot, PricingCostType.MONITORING, _CLOUD_PRICE_KINDS
        )
        if monitoring_item is not None:
            add_line(
                "monitoring",
                "监控与评估（月）",
                CostCategory.MONITORING_AND_EVALUATION,
                CostLineOrigin.CLOUD_OR_API,
                PricingCostType.MONITORING,
                _CLOUD_PRICE_KINDS,
                CostQuantity.known(
                    1, 1, unit="month", basis="按 1 个月计价单位（不代表金额假设）"
                ),
            )
            included_monitoring = True
    operations_item = _pick_pricing_item(
        catalog_snapshot, PricingCostType.OPERATIONS, _CLOUD_PRICE_KINDS
    )
    if operations_item is not None:
        add_line(
            "operations",
            "运维服务（月）",
            CostCategory.OTHER,
            CostLineOrigin.CLOUD_OR_API,
            PricingCostType.OPERATIONS,
            _CLOUD_PRICE_KINDS,
            CostQuantity.known(
                1, 1, unit="month", basis="按 1 个月计价单位（不代表金额假设）"
            ),
        )
    if not lines:
        return None

    monthly_requests = None
    if workload is not None:
        monthly_requests = _derived_request_quantity(
            workload, "requests", "月请求量"
        )
    budgets, budget_assumptions = _build_cost_budgets(profile)
    return CostRequest(
        currency=_currency_spec(profile),
        region="未指定（阶段 6 成本快照未声明地区）",
        lines=lines,
        created_at=profile.created_at,
        trace_id=profile.trace_id,
        origin=origin,
        confidence=Confidence.LOW,
        includes_operations=operations_item is not None,
        includes_monitoring=included_monitoring,
        includes_manual_review=False,
        monthly_requests=monthly_requests,
        budgets=budgets,
        assumptions=[
            "阶段 6 成本仅按目录快照中的已知价格与显式计价数量计算；未知价格、数量或汇率保持 unknown，不按 0 处理。",
            "成本数量来自阶段 4 负载估算（若提供）或明确的计价单位（1 个月/1 个项目）；未提供的硬件数量等保持 unknown。",
            *budget_assumptions,
        ],
    )


def _budget_money_range(
    source: Any, currency: CurrencySpec
) -> MoneyRange:
    """Convert a profile budget range into the cost engine's MoneyRange.

    Profile budget ranges may carry a named ``preset``; the cost engine
    MoneyRange contract carries explicit bounds only (or unknown with null
    bounds).  Unknown budgets keep unknown with null bounds and are never
    treated as 0 or as satisfied.
    """
    if source.value_status is ValueStatus.UNKNOWN:
        return MoneyRange(
            value_status=ValueStatus.UNKNOWN,
            currency=currency,
            unit="major",
        )
    return MoneyRange(
        value_status=ValueStatus.KNOWN,
        currency=currency,
        unit="major",
        lower=source.lower,
        upper=source.upper,
        lower_inclusive=source.lower_inclusive if source.lower is not None else False,
        upper_inclusive=source.upper_inclusive if source.upper is not None else False,
    )


def _build_cost_budgets(
    profile: CompanyProfile,
) -> tuple[list[CostBudget], list[str]]:
    """Map ``profile.budget_preferences`` to deterministic CostBudget entries.

    When ``budget_is_hard_cap`` is ``unknown`` no budget assessment is built:
    the hard/soft cap classification is not fabricated and the Phase 3
    confirmation/risk for unknown budgets stays in place.  Budget amounts that
    are unknown are still passed through so the cost engine reports
    ``budget_unknown`` instead of treating them as 0 or satisfied.
    """
    preferences = profile.budget_preferences
    flag = preferences.budget_is_hard_cap
    if flag == "unknown":
        return (
            [],
            [
                "预算硬上限标志为 unknown，未执行成本预算判定，沿用阶段 3 待确认，"
                "unknown 不视为满足/0/无限。",
            ],
        )
    currency = _currency_spec(profile)
    is_hard_cap = bool(flag)
    budgets = [
        CostBudget(
            name="one_time_budget",
            amount=_budget_money_range(preferences.one_time_budget, currency),
            period="one_time",
            is_hard_cap=is_hard_cap,
        ),
        CostBudget(
            name="monthly_budget",
            amount=_budget_money_range(preferences.monthly_budget, currency),
            period="monthly",
            is_hard_cap=is_hard_cap,
        ),
    ]
    assumptions = [
        "预算判定口径：一次性预算对照一次性成本、月度预算对照月度成本；硬上限须成本上限≤预算下界才算 satisfied，unknown 或区间跨界不算满足；软上限保留候选但标记 overspend_risk。"
    ]
    if (
        preferences.one_time_budget.value_status is ValueStatus.UNKNOWN
        or preferences.monthly_budget.value_status is ValueStatus.UNKNOWN
    ):
        assumptions.append(
            "预算金额为 unknown 时原样传入成本引擎，按 budget_unknown 处理，不按 0 处理也不视为满足。"
        )
    return budgets, assumptions


def _build_candidate_costs(
    profile: CompanyProfile,
    candidates: Sequence[CandidateTrace],
    catalog_snapshot: CatalogSnapshot,
    workload: WorkloadProfileResult | None,
    confidence: Confidence,
) -> dict[str, CostEstimate]:
    estimates: dict[str, CostEstimate] = {}
    for candidate in candidates:
        request = _build_cost_request(profile, candidate, catalog_snapshot, workload)
        if request is None:
            estimates[candidate.template_id.value] = _cost_estimate(profile, confidence)
            continue
        result = calculate_cost(request, catalog_snapshot)
        estimates[candidate.template_id.value] = result.estimate
    return estimates


def _usable_tier_rankings(
    candidates: Sequence[CandidateTrace],
    rankings: Sequence[Any],
    profiles: Sequence[SoftScoreProfile],
) -> dict[TierName, tuple[ArchitectureId, ...]]:
    """Return soft rankings whose primary objective is known for a candidate.

    A tier whose primary objective is unknown for every feasible candidate
    falls back to the fixed Phase 3 architecture preference; unknown is never
    treated as best.
    """
    feasible_ids = {
        candidate.template_id for candidate in candidates if candidate.feasible
    }
    if not feasible_ids:
        return {}
    profile_by_id = {
        profile.subject_id: profile
        for profile in profiles
        if profile.subject_type == "candidate"
    }
    usable: dict[TierName, tuple[ArchitectureId, ...]] = {}
    for ranking in rankings:
        tier = ranking.tier
        ids = tuple(ranking.ranked_template_ids)
        if not ids or set(ids) != feasible_ids:
            continue
        any_known = False
        for template_id in ids:
            profile = profile_by_id.get(template_id.value)
            if profile is None:
                continue
            if tier is TierName.BALANCED:
                if (
                    profile.value_status is ValueStatus.KNOWN
                    and profile.weighted_score is not None
                ):
                    any_known = True
            else:
                dimension_name = (
                    PreferenceDimension.COST
                    if tier is TierName.ECONOMIC
                    else PreferenceDimension.QUALITY
                )
                dimension = next(
                    (
                        item
                        for item in profile.dimensions
                        if item.dimension is dimension_name
                    ),
                    None,
                )
                if (
                    dimension is not None
                    and dimension.value_status is ValueStatus.KNOWN
                    and dimension.score is not None
                ):
                    any_known = True
        if any_known:
            usable[tier] = ids
    return usable


def _components(
    candidate: CandidateTrace, template
) -> list[SolutionComponent]:
    by_id = {component.id.value: component for component in template.components}
    components: list[SolutionComponent] = []
    for component_id in candidate.component_ids:
        template_component = by_id.get(component_id.value)
        if template_component is None:
            raise RecommendationEngineError(
                f"candidate {candidate.template_id.value} references component "
                f"{component_id.value} that template does not define"
            )
        placement = template_component.placement
        placement_value = getattr(placement, "value", placement)
        components.append(
            SolutionComponent(
                component_id=component_id.value,
                component_name=COMPONENT_NAME_BY_ID[component_id],
                component_type=ComponentType(COMPONENT_TYPE_BY_ID[component_id]),
                role=template_component.role,
                configuration={
                    "template_id": template.id.value,
                    "template_version": template.version,
                    "requirement": template_component.requirement.value,
                    "placement": placement_value,
                    "source": "architecture_template",
                },
                quantity=None,
            )
        )
    if not components:
        raise RecommendationEngineError(
            f"candidate {candidate.template_id.value} has no components"
        )
    return components


def _resource_requirements(
    candidate: CandidateTrace, template
) -> list[ResourceRequirement]:
    from app.schemas.common import ValueStatus

    tid = template.id.value
    basis = (
        f"架构模板 {tid} 的 minimum_resources.status="
        f"{template.resource_prerequisites.minimum_resources.status}；"
        "阶段 3 不使用文档分析或正式成本数据，不编造容量/显存/卡数数值。"
    )
    requirements = [
        ResourceRequirement(
            resource_type=ResourceType.CPU,
            description="CPU 资源需求（阶段 3 未提供正式容量数据）",
            value_status=ValueStatus.UNKNOWN,
            value=None,
            unit="未提供",
            basis=basis,
        ),
        ResourceRequirement(
            resource_type=ResourceType.MEMORY,
            description="内存资源需求（阶段 3 未提供正式容量数据）",
            value_status=ValueStatus.UNKNOWN,
            value=None,
            unit="未提供",
            basis=basis,
        ),
        ResourceRequirement(
            resource_type=ResourceType.STORAGE,
            description="存储资源需求（阶段 3 未提供正式容量数据）",
            value_status=ValueStatus.UNKNOWN,
            value=None,
            unit="未提供",
            basis=basis,
        ),
    ]
    gpu_requirement = template.resource_prerequisites.gpu_requirement
    gpu_requirement_value = getattr(gpu_requirement, "value", gpu_requirement)
    has_local_inference = ComponentId.LOCAL_LLM_INFERENCE in candidate.component_ids
    if gpu_requirement_value in {"required", "required_for_local_generation"} or has_local_inference:
        requirements.append(
            ResourceRequirement(
                resource_type=ResourceType.GPU,
                description="GPU 资源需求（阶段 3 未提供正式显存/卡数数据）",
                value_status=ValueStatus.UNKNOWN,
                value=None,
                unit="未提供",
                basis=basis,
            )
        )
    return requirements


def _build_solution(
    profile: CompanyProfile,
    tier_trace: TierSelectionTrace,
    candidate: CandidateTrace,
    template,
    quality_floor: QualityFloorRule,
    quality_floor_trace: QualityFloorTrace,
    confidence: "Confidence",
    risks: Sequence[Risk],
    missing_information: Sequence[Issue],
    *,
    cost_estimate: CostEstimate | None = None,
    soft_profile: SoftScoreProfile | None = None,
) -> GeneratedSolution:
    tid = candidate.template_id.value
    name = ARCHITECTURE_NAME_BY_ID.get(tid, tid)
    components = _components(candidate, template)
    assumptions = _unique(
        [
            _truncate(item, 500)
            for item in (*profile.assumptions,)
        ]
    )[:48]
    if cost_estimate is None:
        assumptions.extend(
            [
                "阶段 3 不依赖大模型、文档分析或正式成本数据；成本、资源需求与未知输入保持 unknown。",
                "阶段 3 不编造任何金额、显存、卡数或容量数值。",
            ]
        )
    else:
        assumptions.extend(
            [
                "阶段 6 成本估算来自确定性成本引擎与不可变目录/成本快照；未知价格、数量或汇率保持 unknown，不按 0 处理。",
                "软评分只用于档位内候选排序，不抵消硬约束、安全、权限、审计与人工复核要求；无实测性能数据的维度保持 unknown 或定性低置信度。",
            ]
        )
    assumptions = _unique(assumptions)[:50]

    rationale = [
        _truncate(
            f"架构模板 {tid}（版本 {template.version}）通过全部硬约束、策略规则与质量门槛检查。",
            1000,
        ),
        _truncate(
            f"档位 {tier_trace.tier.value} 按固定填充顺序选择该候选：{tier_trace.selection_reason}",
            1000,
        ),
        _truncate(
            f"质量门槛 {quality_floor_trace.rule_id}（版本 {quality_floor_trace.rule_version}）"
            f"要求能力 {', '.join(cap.value for cap in quality_floor.action.mandatory_capabilities)}，"
            "该候选已满足。",
            1000,
        ),
    ]
    if soft_profile is not None:
        weighted = (
            "unknown"
            if soft_profile.weighted_score is None
            else f"{soft_profile.weighted_score:.4f}"
        )
        rationale.append(
            _truncate(
                f"软评分（{soft_profile.weight_scheme_id}@{soft_profile.weight_scheme_version}，"
                f"评分版本 {soft_profile.scoring_version}）：加权分 {weighted}，"
                f"四维依据与置信度见 trace.soft_scores 中 subject_id={soft_profile.subject_id}。",
                1000,
            )
        )

    if cost_estimate is None:
        summary = _truncate(
            f"{name}（{tid}，模板版本 {template.version}）：部署形态 {candidate.deployment_form}，"
            f"包含 {len(components)} 个组件；成本、资源需求与缺失输入保持 unknown，"
            "未编造任何金额或容量数字。",
            1000,
        )
    else:
        snapshot_note = (
            f"（成本快照 {cost_estimate.cost_snapshot_id}）"
            if cost_estimate.cost_snapshot_id
            else ""
        )
        summary = _truncate(
            f"{name}（{tid}，模板版本 {template.version}）：部署形态 {candidate.deployment_form}，"
            f"包含 {len(components)} 个组件；成本状态 {cost_estimate.status.value}"
            f"{snapshot_note}；未知项保持 unknown，未编造任何金额或容量数字。",
            1000,
        )
    return GeneratedSolution(
        architecture_template_id=tid,
        architecture_template_version=template.version,
        summary=summary,
        components=components,
        resource_requirements=_resource_requirements(candidate, template),
        cost_estimate=(
            cost_estimate
            if cost_estimate is not None
            else _cost_estimate(profile, confidence)
        ),
        rationale=rationale,
        confidence=confidence,
        risks=list(risks)[:100],
        assumptions=assumptions,
        quality_gate=QualityGateReference(
            gate_id=quality_floor.id,
            gate_version=quality_floor.version,
            verdict=QualityGateVerdict.PASSED,
        ),
    )


# ---------------------------------------------------------------------------
# Exclusions / no solution
# ---------------------------------------------------------------------------
def _group_violations(candidate: CandidateTrace) -> list[tuple[ExclusionReasonCode, list]]:
    grouped: dict[ExclusionReasonCode, list] = {}
    order: list[ExclusionReasonCode] = []
    for violation in candidate.violations:
        if violation.reason_code not in grouped:
            grouped[violation.reason_code] = []
            order.append(violation.reason_code)
        grouped[violation.reason_code].append(violation)
    return [(code, grouped[code]) for code in order]


def _build_excluded_options(
    candidates: Sequence[CandidateTrace],
) -> tuple[list[ExcludedOption], list[str | None]]:
    options: list[ExcludedOption] = []
    constraint_ids: list[str | None] = []
    for candidate in candidates:
        if candidate.feasible:
            continue
        tid = candidate.template_id.value
        name = ARCHITECTURE_NAME_BY_ID.get(tid, tid)
        # One excluded option per rule violation so every rule that excluded a
        # candidate stays traceable (two rules with the same reason code must
        # both appear, e.g. unknown data boundary + unknown external service).
        for violation in candidate.violations:
            reason_code = violation.reason_code
            parts = _unique([_truncate(violation.message, 900)])
            message = _truncate(
                f"{name}（{tid}）被排除：" + "；".join(parts),
                950,
            )
            field_paths = _valid_field_paths(
                list(violation.field_paths)
            )
            options.append(
                ExcludedOption(
                    candidate=ExcludedCandidate(
                        candidate_id=tid,
                        candidate_name=_truncate(name, 200),
                        candidate_type=CandidateType.ARCHITECTURE_TEMPLATE,
                    ),
                    reason_code=reason_code,
                    message=message,
                    rule_id=violation.rule_id,
                    rule_version=violation.rule_version,
                    field_paths=list(field_paths),
                    tier_scope=[],
                )
            )
            constraint_ids.append(violation.template_constraint_id)
    return options, constraint_ids


def _build_no_solution(
    status: RecommendationStatus,
    candidates: Sequence[CandidateTrace],
    assessment: InputAssessment,
    missing_information: Sequence[Issue],
) -> NoSolution:
    reasons: list[NoSolutionReason] = []
    unmet: list[str] = []
    unlock: list[str] = []
    for candidate in candidates:
        if candidate.feasible or not candidate.violations:
            continue
        tid = candidate.template_id.value
        name = ARCHITECTURE_NAME_BY_ID.get(tid, tid)
        for violation in candidate.violations:
            reasons.append(
                NoSolutionReason(
                    reason_code=violation.reason_code,
                    message=_truncate(
                        f"{name}（{tid}）不可行：{violation.message}", 1000
                    ),
                    rule=RuleReference(
                        rule_id=violation.rule_id,
                        rule_version=violation.rule_version,
                    ),
                )
            )
            unmet.append(
                _truncate(f"{name}（{tid}）：{violation.message}", 1000)
            )
            for condition in violation.unlock_conditions:
                unlock.append(_truncate(condition, 1000))
            suggestion = UNLOCK_BY_REASON.get(violation.reason_code)
            if suggestion:
                unlock.append(_truncate(suggestion, 1000))
    if status is RecommendationStatus.BLOCKED_BY_HARD_CONFLICT:
        for issue in assessment.hard_conflicts:
            reasons.append(
                NoSolutionReason(
                    reason_code=ExclusionReasonCode.OTHER,
                    message=_truncate(
                        f"输入硬冲突 {issue.code}：{issue.message}", 1000
                    ),
                )
            )
            unmet.append(
                _truncate(f"输入硬冲突 {issue.code}：{issue.message}", 1000)
            )
    if not reasons:
        # Fail closed: a no-solution status must always state a reason.
        reasons.append(
            NoSolutionReason(
                reason_code=ExclusionReasonCode.OTHER,
                message="没有任何可行架构候选，但未记录具体规则违规原因。",
            )
        )
    unmet = _unique(unmet)[:100] or [
        "没有架构候选同时满足硬约束、策略规则、质量门槛与模板前置条件。"
    ]
    unlock = _unique(unlock)[:100] or [_GENERIC_UNLOCK]

    if status is RecommendationStatus.BLOCKED_BY_HARD_CONFLICT:
        for issue in assessment.hard_conflicts:
            unlock.append(
                _truncate(
                    f"解决硬冲突 {issue.code}：{issue.message}"
                    + (f" {issue.suggestion}" if issue.suggestion else ""),
                    1000,
                )
            )
        unlock = _unique(unlock)[:100]
        summary = (
            "输入评估发现硬冲突，推荐被阻塞且不生成任何档位方案；"
            f"硬冲突代码：{', '.join(issue.code for issue in assessment.hard_conflicts)}。"
        )
    else:
        summary = (
            "阶段 3 确定性评估未找到同时满足硬约束、策略规则、质量门槛与模板前置条件的可行架构候选，"
            "因此不生成任何档位方案；不会降低约束或伪造候选。"
        )
    blocking = (
        list(dict.fromkeys(issue.code for issue in assessment.hard_conflicts))
        if status is RecommendationStatus.BLOCKED_BY_HARD_CONFLICT
        else []
    )
    return NoSolution(
        summary=_truncate(summary, 2000),
        reasons=reasons[:100],
        unmet_conditions=unmet,
        unlock_conditions=unlock,
        missing_information=list(missing_information)[:100],
        blocking_conflict_codes=blocking,
    )


# ---------------------------------------------------------------------------
# Trace
# ---------------------------------------------------------------------------
def _build_rule_evaluations(
    evaluation: RuleEvaluationResult,
) -> tuple[RuleEvaluationTrace, ...]:
    effects_by_rule = {hit.rule_id: hit.effects for hit in evaluation.hits}
    traces: list[RuleEvaluationTrace] = []
    for item in evaluation.evaluations:
        traces.append(
            RuleEvaluationTrace(
                rule_id=item.rule_id,
                rule_version=item.rule_version,
                rule_kind=_truncate(item.rule_kind, 128),
                category=_truncate(item.category, 128),
                priority=item.priority,
                truth=item.truth,
                triggered=item.triggered,
                matched_inputs=tuple(item.matched_inputs),
                reason=_truncate(item.reason, 2000),
                source=_truncate(item.source, 500),
                effects=effects_by_rule.get(item.rule_id),
            )
        )
    return tuple(traces)


def _build_quality_trace(quality_floor: QualityFloorRule) -> QualityFloorTrace:
    return QualityFloorTrace(
        rule_id=quality_floor.id,
        rule_version=quality_floor.version,
        priority=quality_floor.priority,
        description=_truncate(quality_floor.description, 500),
        reason=_truncate(quality_floor.reason, 2000),
        mandatory_capabilities=tuple(quality_floor.action.mandatory_capabilities),
        on_violation=quality_floor.action.on_violation,
        precedence=tuple(quality_floor.action.precedence),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def build_recommendation(
    profile: CompanyProfile,
    *,
    catalogs: RuleCatalogSet | None = None,
    templates: ArchitectureCatalog | None = None,
    evaluator: RuleEvaluator | None = None,
    catalog_snapshot: CatalogSnapshot | None = None,
    workload: WorkloadProfileResult | None = None,
    score_evidence: Mapping[
        tuple[ArchitectureId | str, PreferenceDimension | str], DimensionEvidence
    ]
    | None = None,
    provenance: BenchmarkProvenance | None = None,
) -> RecommendationResult:
    """Run the deterministic recommendation pipeline for one company profile.

    The Phase 3 pipeline is the default.  When the caller supplies a catalog
    snapshot with known prices, the deterministic Phase 6 cost engine and soft
    scoring are applied on top of it: each candidate gets a cost estimate with
    its own immutable cost snapshot and one soft-score profile covering the
    four dimensions (quality/cost/latency/ops_simplicity).  If cost or scoring
    inputs are unavailable or fail validation, the engine falls back to the
    Phase 3 unknown-cost estimate and fixed architecture preference; hard
    constraints, the quality floor and excluded candidates are never relaxed
    or restored.
    """
    from app.schemas.common import Confidence

    rule_catalogs = catalogs if catalogs is not None else default_rule_catalogs()
    architecture_catalog = templates if templates is not None else default_architectures()
    rule_evaluator = evaluator if evaluator is not None else RuleEvaluator(rule_catalogs)

    quality_floor = _resolve_quality_floor(rule_catalogs)
    tier_rules = _resolve_tier_rules(rule_catalogs)

    assessment = assess_company_profile(profile)
    evaluation = rule_evaluator.evaluate(profile)
    build: CandidateBuildResult = build_architecture_candidates(
        profile,
        evaluation,
        architecture_catalog,
        quality_floor=quality_floor,
        rule_versions=rule_catalogs.rule_versions,
    )
    candidates = build.candidates
    architecture_versions = dict(build.architecture_versions)
    catalog_versions = dict(rule_catalogs.catalog_versions)
    rule_versions = dict(rule_catalogs.rule_versions)

    if not candidates:
        raise RecommendationEngineError(
            "architecture catalog produced no candidates; refusing to return a "
            "recommendation (fail closed)"
        )

    missing_information = list(assessment.warnings)
    confidence = _compute_confidence(profile, assessment)
    risks = _build_risks(profile, evaluation.hits, missing_information, confidence)
    confirmation_bundle = _collect_confirmations(profile, assessment, evaluation.hits)
    excluded_options, exclusion_constraint_ids = _build_excluded_options(candidates)

    templates_by_id = {template.id.value: template for template in architecture_catalog.templates}
    quality_floor_trace = _build_quality_trace(quality_floor)

    # Phase 6: deterministic cost estimates + soft scoring (optional).  Any
    # failure falls back to Phase 3 unknown-cost behaviour as a whole; excluded
    # or infeasible candidates are never restored and no amount/score is
    # fabricated.
    cost_estimates: dict[str, CostEstimate] = {}
    soft_profiles: tuple[SoftScoreProfile, ...] = ()
    scoring_rankings: tuple[Any, ...] = ()
    phase6_notes: list[str] = []
    if catalog_snapshot is not None:
        if _catalog_has_known_price(catalog_snapshot):
            try:
                cost_estimates = _build_candidate_costs(
                    profile, candidates, catalog_snapshot, workload, confidence
                )
                scoring_result = score_and_rank(
                    candidates,
                    preference_ranking=profile.budget_preferences.preference_ranking,
                    cost_estimates=cost_estimates,
                    evidence=score_evidence,
                )
                if len(scoring_result.profiles) != len(candidates):
                    raise ScoringError(
                        "soft scoring returned an incomplete profile set"
                    )
                soft_profiles = scoring_result.profiles
                scoring_rankings = scoring_result.tier_rankings
            except (ValueError, KeyError) as exc:
                cost_estimates = {}
                soft_profiles = ()
                scoring_rankings = ()
                phase6_notes.append(
                    "成本/评分计算输入不完整或校验失败（"
                    f"{type(exc).__name__}: {_truncate(str(exc), 200)}），已回退阶段 3 "
                    "unknown 成本与固定架构偏好；未伪造任何金额、评分或可行候选。"
                )
            else:
                phase6_notes.append(
                    "阶段 6 成本与软评分：成本仅来自目录快照中的已知价格与显式数量，"
                    "unknown 保持 unknown；软评分权重来自版本化偏好权重方案，"
                    "硬约束、安全、权限、审计与人工复核不参与加权抵消。"
                )
        else:
            phase6_notes.append(
                "成本目录快照中没有已知价格，回退阶段 3 unknown 成本与固定架构偏好；"
                "未伪造任何金额或评分。"
            )

    feasible_count = sum(1 for candidate in candidates if candidate.feasible)
    blocked = assessment.status == "blocked"
    if blocked:
        status = RecommendationStatus.BLOCKED_BY_HARD_CONFLICT
        extra_unlock = tuple(
            _truncate(
                f"解决硬冲突 {issue.code}：{issue.message}"
                + (f" {issue.suggestion}" if issue.suggestion else ""),
                1000,
            )
            for issue in assessment.hard_conflicts
        )
        tier_candidates: Sequence[CandidateTrace] = ()
    elif feasible_count:
        status = (
            RecommendationStatus.RECOMMENDED
            if feasible_count >= len(TierName)
            else RecommendationStatus.PARTIAL
        )
        extra_unlock: tuple[str, ...] = ()
        tier_candidates = candidates
    else:
        status = RecommendationStatus.NO_SUITABLE_SOLUTION
        extra_unlock = ()
        tier_candidates = candidates

    usable_rankings: dict[TierName, tuple[ArchitectureId, ...]] = {}
    if scoring_rankings and tier_candidates and not blocked:
        usable_rankings = _usable_tier_rankings(
            tier_candidates, scoring_rankings, soft_profiles
        )
        for tier in TierName:
            if tier not in usable_rankings:
                phase6_notes.append(
                    f"档位 {tier.value} 的主排序依据存在 unknown（或缺失），该档位回退阶段 3 固定架构偏好；"
                    "unknown 不视为最优。"
                )

    tier_traces = select_tiers(
        tier_candidates,
        tier_rules,
        extra_unlock_conditions=extra_unlock,
        rankings=usable_rankings if usable_rankings else None,
    )
    if blocked:
        blocked_reason = (
            "输入评估发现硬冲突（"
            + ", ".join(issue.code for issue in assessment.hard_conflicts)
            + "），推荐被阻塞且不生成任何档位方案；不会降低硬约束或安全要求。"
        )
        tier_traces = tuple(
            trace.model_copy(update={"selection_reason": blocked_reason})
            for trace in tier_traces
        )
    # A tier that has no feasible candidate anywhere gets a generic unlock
    # condition in addition to the rule-derived ones.
    fixed_tier_traces: list[TierSelectionTrace] = []
    for tier_trace in tier_traces:
        if tier_trace.status is TierGenerationStatus.NOT_GENERATED and not tier_trace.unlock_conditions:
            tier_trace = tier_trace.model_copy(
                update={"unlock_conditions": (_GENERIC_UNLOCK_WHEN_ALL_USED,)}
            )
        fixed_tier_traces.append(tier_trace)
    tier_traces = tuple(fixed_tier_traces)

    candidates_by_template = {c.template_id.value: c for c in candidates}
    profiles_by_id = {
        profile_item.subject_id: profile_item
        for profile_item in soft_profiles
        if profile_item.subject_type == "candidate"
    }
    tiers: list[TierResult] = []
    for tier_trace in tier_traces:
        if tier_trace.status is TierGenerationStatus.GENERATED:
            assert tier_trace.selected_template_id is not None
            tid = tier_trace.selected_template_id.value
            candidate = candidates_by_template.get(tid)
            template = templates_by_id.get(tid)
            if candidate is None or template is None:
                raise RecommendationEngineError(
                    f"tier {tier_trace.tier.value} selected unknown template {tid}"
                )
            if not candidate.feasible:
                raise RecommendationEngineError(
                    f"tier {tier_trace.tier.value} selected infeasible candidate {tid}"
                )
            solution = _build_solution(
                profile,
                tier_trace,
                candidate,
                template,
                quality_floor,
                quality_floor_trace,
                confidence,
                risks,
                missing_information,
                cost_estimate=cost_estimates.get(tid),
                soft_profile=profiles_by_id.get(tid),
            )
            tiers.append(
                TierResult(
                    tier=tier_trace.tier,
                    status=TierGenerationStatus.GENERATED,
                    solution=solution,
                )
            )
        else:
            tiers.append(
                TierResult(
                    tier=tier_trace.tier,
                    status=TierGenerationStatus.NOT_GENERATED,
                    solution=None,
                    not_generated_reason=_truncate(tier_trace.selection_reason, 1000),
                    unlock_conditions=[
                        _truncate(item, 1000)
                        for item in (tier_trace.unlock_conditions or (_GENERIC_UNLOCK,))
                    ][:30],
                )
            )

    generated_count = sum(
        1 for tier in tiers if tier.status is TierGenerationStatus.GENERATED
    )
    if status is RecommendationStatus.RECOMMENDED and generated_count != 3:
        raise RecommendationEngineError(
            "recommended status requires three generated tiers; "
            f"got {generated_count}"
        )
    if status is RecommendationStatus.PARTIAL and generated_count not in (1, 2):
        raise RecommendationEngineError(
            f"partial status requires 1-2 generated tiers; got {generated_count}"
        )
    if status in {
        RecommendationStatus.NO_SUITABLE_SOLUTION,
        RecommendationStatus.BLOCKED_BY_HARD_CONFLICT,
    } and generated_count != 0:
        raise RecommendationEngineError(
            f"{status.value} requires zero generated tiers; got {generated_count}"
        )

    no_solution = None
    if status in {
        RecommendationStatus.NO_SUITABLE_SOLUTION,
        RecommendationStatus.BLOCKED_BY_HARD_CONFLICT,
    }:
        no_solution = _build_no_solution(
            status, candidates, assessment, missing_information
        )

    # Deterministic snapshot / reference identifiers.
    profile_payload = profile.model_dump(mode="json")
    input_snapshot_id = "profile_" + canonical_json_digest(profile_payload).split(":", 1)[1][:32]
    rule_payload = {
        "catalog_versions": catalog_versions,
        "rule_versions": rule_versions,
        "rule_ids": sorted(rule_versions),
    }
    rule_snapshot_id = "rules_" + canonical_json_digest(rule_payload).split(":", 1)[1][:32]
    catalog_payload = {
        "templates": [
            {"id": t.id.value, "version": t.version} for t in architecture_catalog.templates
        ],
        "architecture_versions": architecture_versions,
    }
    catalog_snapshot_id = "catalog_" + canonical_json_digest(catalog_payload).split(":", 1)[1][:32]
    rule_set_id = "ruleset_" + canonical_json_digest(
        {"rule_versions": rule_versions, "catalog_versions": catalog_versions}
    ).split(":", 1)[1][:24]
    unique_versions = list(dict.fromkeys(catalog_versions.values()))
    rule_set_version = unique_versions[0] if len(unique_versions) == 1 else "1.0.0"

    id_payload = {
        "schema_version": "1.0.0",
        "trace_id": profile.trace_id,
        "input_snapshot_id": input_snapshot_id,
        "rule_set_id": rule_set_id,
        "rule_set_version": rule_set_version,
        "rule_versions": rule_versions,
        "catalog_versions": catalog_versions,
        "architecture_versions": architecture_versions,
        "status": status.value,
        "confidence": confidence.value,
        "tiers": [tier.model_dump(mode="json") for tier in tiers],
        "excluded_options": [option.model_dump(mode="json") for option in excluded_options],
        "required_confirmations": [
            issue.model_dump(mode="json") for issue in confirmation_bundle.confirmations
        ],
        "missing_information": [
            issue.model_dump(mode="json") for issue in missing_information
        ],
    }
    if soft_profiles:
        id_payload["soft_scores"] = [
            profile_item.model_dump(mode="json") for profile_item in soft_profiles
        ]
    rec_digest = canonical_json_digest(id_payload).split(":", 1)[1]
    recommendation_id = "rec_" + rec_digest[:32]
    calculation_snapshot_id = "calc_" + rec_digest[:32]

    recommendation = Recommendation(
        id=recommendation_id,
        schema_version="1.0.0",
        created_at=profile.created_at,
        source_versions=profile.source_versions,
        assumptions=_unique(
            [_truncate(item, 500) for item in profile.assumptions]
        )[:50],
        confidence=confidence,
        trace_id=profile.trace_id,
        references=RecommendationReferences(
            input_trace_id=profile.trace_id,
            input_snapshot_id=input_snapshot_id,
            rule_snapshot_id=rule_snapshot_id,
            catalog_snapshot_id=catalog_snapshot_id,
            calculation_snapshot_id=calculation_snapshot_id,
            rule_set_id=rule_set_id,
            rule_set_version=rule_set_version,
        ),
        status=status,
        tiers=tiers,
        excluded_options=excluded_options,
        risks=risks,
        required_confirmations=list(confirmation_bundle.confirmations),
        missing_information=list(missing_information),
        warnings=list(assessment.warnings)[:100],
        no_solution=no_solution,
        soft_scores=list(soft_profiles),
        provenance=provenance,
    )

    trace = RecommendationTrace(
        trace_id=profile.trace_id,
        recommendation_id=recommendation_id,
        input_snapshot_id=input_snapshot_id,
        rule_set_id=rule_set_id,
        rule_set_version=rule_set_version,
        catalog_versions=catalog_versions,
        architecture_versions=architecture_versions,
        rule_versions=rule_versions,
        rule_evaluations=_build_rule_evaluations(evaluation),
        tier_rules=tier_traces,
        quality_floor=quality_floor_trace,
        candidates=tuple(candidates),
        confirmations=confirmation_bundle.traces,
        excluded_options=tuple(excluded_options),
        missing_information=tuple(missing_information),
        final_status=status,
        confidence=confidence,
        soft_scores=tuple(soft_profiles),
        notes=(
            "阶段 3 确定性推荐：不使用大模型、文档分析或正式成本数据。",
            "unknown 不触发 truthy 规则、不视为允许；超出已知域的 unknown 由 fail-closed 规则排除并要求确认。",
            "成本、资源需求与缺失输入保持 unknown，未编造任何金额或容量数字。",
        )
        + tuple(phase6_notes),
    )

    return RecommendationResult(
        recommendation=recommendation,
        trace=trace,
        assessment=assessment,
        evaluation=evaluation,
        candidates=tuple(candidates),
    )


def generate_recommendation(
    profile: CompanyProfile,
    *,
    catalogs: RuleCatalogSet | None = None,
    templates: ArchitectureCatalog | None = None,
    evaluator: RuleEvaluator | None = None,
    catalog_snapshot: CatalogSnapshot | None = None,
    workload: WorkloadProfileResult | None = None,
    score_evidence: Mapping[
        tuple[ArchitectureId | str, PreferenceDimension | str], DimensionEvidence
    ]
    | None = None,
) -> Recommendation:
    """Convenience wrapper returning only the :class:`Recommendation`."""
    return build_recommendation(
        profile,
        catalogs=catalogs,
        templates=templates,
        evaluator=evaluator,
        catalog_snapshot=catalog_snapshot,
        workload=workload,
        score_evidence=score_evidence,
    ).recommendation


# Backwards/forwards friendly alias used by callers that want the full result.
recommend = build_recommendation


__all__ = [
    "PRICE_SNAPSHOT_ID",
    "QUALITY_FLOOR_RULE_ID",
    "RECOMMENDATION_ENGINE_VERSION",
    "RecommendationEngineError",
    "RecommendationResult",
    "build_recommendation",
    "default_architectures",
    "default_rule_catalogs",
    "generate_recommendation",
    "recommend",
]
