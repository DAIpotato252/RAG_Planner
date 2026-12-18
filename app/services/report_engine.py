"""Deterministic report construction from a recommendation result.

The report is a pure, traceable projection of the saved recommendation and the
pinned snapshots (input, rules, catalogs, calculation).  It never invents
numbers: unknown cost/resource values stay ``unknown`` and are never rendered
as zero.  The same deterministic inputs always produce the same report
(``created_at`` is the only caller-controlled timestamp).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from app.schemas.architectures import ArchitectureCatalog
from app.schemas.catalogs import CatalogBundle, CatalogSnapshot
from app.schemas.common import (
    FIELD_PATH_PATTERN,
    FormulaReference,
    ValueStatus,
    canonical_json_digest,
    ensure_finite_json_value,
)
from app.schemas.company_profile import CompanyProfile
from app.schemas.policy_rules import RuleCatalogSet
from app.schemas.recommendation import (
    CostEstimate,
    GeneratedSolution,
    Recommendation,
    RecommendationStatus,
    TierGenerationStatus,
    TierName,
)
from app.schemas.recommendation_trace import RecommendationTrace
from app.schemas.report import (
    COMPANY_PROFILE_SCHEMA_ID,
    RECOMMENDATION_SCHEMA_ID,
    REPORT_SCHEMA_ID,
    SECTION_DEFAULT_TITLES,
    SECTION_DISPLAY_ORDER,
    SECTION_ORDER,
    CalculationSnapshot,
    CatalogSnapshot as ReportCatalogSnapshot,
    ConfirmationItem,
    ConfirmationStatus,
    DerivedParameter,
    InputSnapshot,
    OutputContractVersion,
    PocStep,
    RecalculationInfo,
    Report,
    ReportDisplay,
    ReportSection,
    ReportStatus,
    ReportTraceability,
    ReportUnknown,
    ReportVersionStamp,
    RuleSnapshot,
)
from app.schemas.scoring import (
    SCORING_FORMULA_VERSION,
    WEIGHT_SCHEME_VERSION,
    SoftScoreProfile,
)
from app.schemas.benchmark_provenance import BenchmarkProvenance
from app.schemas.workload_profile import DerivedEstimate, WorkloadProfileResult
from app.services.report_engine_helpers import (  # type: ignore[attr-defined]
    build_derived_parameters,
    build_sections,
    collect_unknowns,
    cost_result_value,
)
from app.services.recommendation_engine import RecommendationResult
from app.services.scoring_engine import DimensionEvidence

__all__ = [
    "ReportBuildError",
    "build_report",
    "serialize_score_evidence",
    "deserialize_score_evidence",
    "is_test_only_catalog_content",
    "REPORT_TITLE_SUFFIX",
]

REPORT_TITLE_SUFFIX = "RAG 方案评估报告"
_TEST_ONLY_MARKER = "test-only"


class ReportBuildError(ValueError):
    """Raised when a report cannot be derived without inventing data."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _truncate(text: str, limit: int) -> str:
    value = str(text).strip()
    if not value:
        value = "unknown"
    return value[:limit]


def _single_line(text: str, limit: int) -> str:
    """Join multi-line markdown into one line (report sections are single-line)."""
    parts = [part.strip() for part in str(text).splitlines() if part.strip()]
    value = "；".join(parts) if parts else "unknown"
    value = " ".join(value.split())
    return value[:limit] if value.strip() else "unknown"


def _score_evidence_to_dict(
    evidence: Mapping[tuple[Any, Any], DimensionEvidence] | None,
) -> list[dict[str, Any]] | None:
    if evidence is None:
        return None
    items: list[dict[str, Any]] = []
    for key in sorted(
        evidence, key=lambda item: (str(_enum_value(item[0])), str(_enum_value(item[1])))
    ):
        value = evidence[key]
        if not isinstance(value, DimensionEvidence):
            raise ReportBuildError("score evidence must be DimensionEvidence values")
        items.append(
            {
                "architecture_id": _enum_value(key[0]),
                "dimension": _enum_value(key[1]),
                "score": value.score,
                "basis": value.basis,
                "sources": list(value.sources),
                "assumptions": list(value.assumptions),
                "confidence": _enum_value(value.confidence),
            }
        )
    return items


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))


def serialize_score_evidence(
    evidence: Mapping[tuple[Any, Any], DimensionEvidence] | None,
) -> list[dict[str, Any]] | None:
    """Serialize ``score_evidence`` into a deterministic JSON list."""
    return _score_evidence_to_dict(evidence)


def deserialize_score_evidence(
    payload: Any,
) -> dict[tuple[str, str], DimensionEvidence] | None:
    """Rebuild the engine's ``score_evidence`` mapping from the snapshot."""
    if payload is None:
        return None
    if not isinstance(payload, list):
        raise ReportBuildError("score_evidence snapshot must be a list or null")
    from app.schemas.scoring import PreferenceDimension

    result: dict[tuple[str, str], DimensionEvidence] = {}
    for entry in payload:
        if not isinstance(entry, Mapping):
            raise ReportBuildError("score_evidence entry must be an object")
        try:
            architecture_id = str(entry["architecture_id"])
            dimension = PreferenceDimension(str(entry["dimension"]))
            evidence = DimensionEvidence(
                score=entry.get("score"),
                basis=entry.get("basis"),
                sources=tuple(entry.get("sources") or ()),
                assumptions=tuple(entry.get("assumptions") or ()),
                confidence=entry.get("confidence", "low"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ReportBuildError("score_evidence snapshot entry is invalid") from exc
        result[(architecture_id, dimension)] = evidence
    return result


def _bundle_from_any(value: Any) -> CatalogBundle:
    if isinstance(value, CatalogBundle):
        return value
    return CatalogBundle.model_validate(value)


def is_test_only_bundle(bundle: CatalogBundle | None) -> bool:
    """Return True when any catalog item is explicitly marked test-only."""
    if bundle is None:
        return False
    for catalog in (bundle.models, bundle.hardware, bundle.pricing):
        for item in catalog.items:
            if _TEST_ONLY_MARKER in str(getattr(item, "source_url", "")).lower():
                return True
    return False


def is_test_only_catalog_content(content: Mapping[str, Any] | None) -> bool:
    """Detect the test-only marker in a serialized catalog snapshot content."""
    if not isinstance(content, Mapping):
        return False
    candidates = [content.get("catalogs")]
    engine_snapshot = content.get("engine_catalog_snapshot")
    if isinstance(engine_snapshot, Mapping):
        candidates.append(engine_snapshot.get("catalogs"))
    for candidate in candidates:
        if candidate is None:
            continue
        try:
            if is_test_only_bundle(_bundle_from_any(candidate)):
                return True
        except Exception:
            continue
    return False


def _report_id_for(
    recommendation_id: str, rule_digest: str, catalog_digest: str
) -> str:
    digest = canonical_json_digest(
        {
            "recommendation_id": recommendation_id,
            "rule_snapshot_digest": rule_digest,
            "catalog_snapshot_digest": catalog_digest,
        }
    )
    return "report_" + digest.split(":", 1)[1][:32]


def _recommendation_status_to_report(
    recommendation: Recommendation,
    generated_count: int,
) -> ReportStatus:
    if generated_count == 3:
        return ReportStatus.COMPLETE
    if generated_count in (1, 2):
        return ReportStatus.PARTIAL_WITH_RATIONALE
    if recommendation.status is RecommendationStatus.BLOCKED_BY_HARD_CONFLICT:
        return ReportStatus.BLOCKED_BY_HARD_CONFLICT
    return ReportStatus.NO_SOLUTION


def _unique_formula_refs(refs: Iterable[FormulaReference]) -> list[FormulaReference]:
    seen: set[tuple[str, str]] = set()
    items: list[FormulaReference] = []
    for ref in refs:
        key = (ref.formula_id, ref.formula_version)
        if key in seen:
            continue
        seen.add(key)
        items.append(ref)
        if len(items) >= 50:
            break
    return items


def _cost_parameters(cost: CostEstimate | None) -> dict[str, Any]:
    if cost is None:
        return {"status": "unknown", "reason": "no generated plan"}
    payload: dict[str, Any] = {
        "status": cost.status.value,
        "currency": cost.currency.model_dump(mode="json"),
        "one_time": cost.one_time.model_dump(mode="json"),
        "monthly": cost.monthly.model_dump(mode="json"),
        "price_snapshot_id": cost.price_snapshot_id,
        "formula_id": cost.formula_id,
        "formula_version": cost.formula_version,
        "region": cost.region,
        "tax_basis": cost.tax_basis,
        "includes_operations": cost.includes_operations,
        "includes_monitoring": cost.includes_monitoring,
        "includes_manual_review": cost.includes_manual_review,
        "included_categories": [item.value for item in cost.included_categories],
        "excluded_categories": [item.value for item in cost.excluded_categories],
        "confidence": cost.confidence.value,
    }
    if cost.annual is not None:
        payload["annual"] = cost.annual.model_dump(mode="json")
    if cost.unit_task is not None:
        payload["unit_task"] = cost.unit_task.model_dump(mode="json")
        payload["unit_task_basis"] = (
            cost.unit_task_basis.value if cost.unit_task_basis is not None else None
        )
    if cost.cost_snapshot_id is not None:
        payload["cost_snapshot_id"] = cost.cost_snapshot_id
    if cost.exchange_rate is not None:
        payload["exchange_rate"] = cost.exchange_rate.model_dump(mode="json")
    if cost.cost_items is not None:
        payload["cost_items"] = [item.model_dump(mode="json") for item in cost.cost_items]
    return ensure_finite_json_value(payload)


def _recalculation(cost: CostEstimate, tier: TierName) -> RecalculationInfo:
    if cost.cost_snapshot_id:
        regime = (
            f"estimate/{cost.region}; currency={cost.currency.code}; "
            f"tax_basis={cost.tax_basis}"
        )
    else:
        regime = (
            f"phase3_unknown_cost_baseline; currency={cost.currency.code}; "
            f"formula={cost.formula_id}"
        )
    steps = [
        "1. 从保存的输入快照、规则快照、目录快照与计算快照重建同一组确定性输入。",
        f"2. 按 {cost.formula_id}@{cost.formula_version} 复算最小可行档（{tier.value}）的成本区间与币种。",
        "3. unknown 值保持 unknown，不按 0 处理；价格只来自保存的价格快照。",
        "4. 将复算结果与报告的 cost_summary 逐字段比较，任何差异都显式列为差异，不静默使用最新目录。",
    ]
    return RecalculationInfo(
        cost_status=cost.status,
        formula_id=cost.formula_id,
        formula_version=cost.formula_version,
        price_snapshot_id=cost.price_snapshot_id,
        regime=_truncate(regime, 300),
        formula_parameters=_cost_parameters(cost),
        steps=[_truncate(step, 500) for step in steps],
        deterministic=True,
    )


def _calculation_snapshot(
    *,
    snapshot_id: str,
    cost: CostEstimate | None,
    input_snapshot_id: str,
    rule_snapshot_id: str,
    catalog_snapshot_id: str,
    rule_digest: str,
    catalog_digest: str,
) -> CalculationSnapshot:
    if cost is None:
        if snapshot_id:
            # No generated plan: still persist a well-formed snapshot that
            # records why there is no calculation result.
            return CalculationSnapshot(
                snapshot_id=snapshot_id,
                schema_version="1.0.0",
                source="no generated plan; no cost calculation was produced",
                formula_id="cost_not_calculated",
                formula_version="1.0.0",
                input_references=[
                    f"input_snapshot:{input_snapshot_id}"[:200],
                    f"rule_snapshot:{rule_snapshot_id}"[:200],
                    f"catalog_snapshot:{catalog_snapshot_id}"[:200],
                ],
                parameters={
                    "status": "unknown",
                    "reason": "no generated plan",
                    "rule_digest": rule_digest,
                    "catalog_digest": catalog_digest,
                },
                unit="currency_amount",
                result_status=ValueStatus.UNKNOWN,
                result=None,
                price_snapshot_id=None,
            )
        raise ReportBuildError("calculation snapshot id is required")

    result_value = cost_result_value(cost)
    if cost.status.value == "unknown":
        result_status = ValueStatus.UNKNOWN
        result: float | None = None
    else:
        if result_value is None:
            raise ReportBuildError(
                "a known cost estimate must carry at least one known amount bound"
            )
        result_status = ValueStatus.KNOWN
        result = result_value
    references = [
        f"input_snapshot:{input_snapshot_id}",
        f"rule_snapshot:{rule_snapshot_id}",
        f"catalog_snapshot:{catalog_snapshot_id}",
        f"price_snapshot:{cost.price_snapshot_id}",
        f"formula:{cost.formula_id}@{cost.formula_version}",
    ]
    refs: list[str] = []
    for item in references:
        clipped = item[:200]
        if clipped not in refs:
            refs.append(clipped)
    return CalculationSnapshot(
        snapshot_id=snapshot_id,
        schema_version="1.0.0",
        source="cost estimate of the minimum viable tier derived from the pinned catalog snapshot",
        formula_id=cost.formula_id,
        formula_version=cost.formula_version,
        input_references=refs,
        parameters=_cost_parameters(cost),
        unit="currency_amount",
        result_status=result_status,
        result=result,
        price_snapshot_id=cost.price_snapshot_id,
    )


def _versions_stamp(
    recommendation: Recommendation,
    minimum_plan: GeneratedSolution | None,
) -> ReportVersionStamp:
    formulas: list[FormulaReference] = []
    if minimum_plan is not None:
        cost = minimum_plan.cost_estimate
        formulas.append(
            FormulaReference(
                formula_id=cost.formula_id, formula_version=cost.formula_version
            )
        )
        for item in cost.cost_items or ():
            if item.formula_ref is not None:
                formulas.append(item.formula_ref)
    return ReportVersionStamp(
        contracts=[
            OutputContractVersion(
                contract="company_profile",
                schema_version="1.0.0",
                schema_id=COMPANY_PROFILE_SCHEMA_ID,
            ),
            OutputContractVersion(
                contract="recommendation",
                schema_version="1.0.0",
                schema_id=RECOMMENDATION_SCHEMA_ID,
            ),
            OutputContractVersion(
                contract="report",
                schema_version="1.0.0",
                schema_id=REPORT_SCHEMA_ID,
            ),
        ],
        rule_set_id=recommendation.references.rule_set_id,
        rule_set_version=recommendation.references.rule_set_version,
        catalog_snapshot_id=recommendation.references.catalog_snapshot_id,
        quality_gate_id=(
            minimum_plan.quality_gate.gate_id
            if minimum_plan is not None
            else "quality_gate_not_applicable"
        ),
        quality_gate_version=(
            minimum_plan.quality_gate.gate_version
            if minimum_plan is not None
            else "0.0.0"
        ),
        formula_versions=_unique_formula_refs(formulas),
    )


def _poc_steps(
    profile: CompanyProfile,
    recommendation: Recommendation,
    minimum_plan: GeneratedSolution | None,
) -> list[PocStep]:
    if minimum_plan is None:
        return []
    project_name = _truncate(profile.project.project_name, 100)
    return [
        PocStep(
            step_no=1,
            title="确认输入快照与待确认项",
            goal="确认报告引用的输入与 still-unknown 字段，避免按假设上线。",
            method=(
                "逐项核对输入快照中的 unknown 字段与待确认事项，记录确认结果；"
                "若确认结果与当前假设不一致，应重新生成推荐与报告。"
            ),
            pass_criteria="所有影响硬约束与成本的 unknown 字段均已确认或明确接受为假设。",
            data_needed=["输入快照", "待确认事项清单"],
        ),
        PocStep(
            step_no=2,
            title="复核价格、汇率与预算口径",
            goal="确认最小可行档成本估算所依赖的价格快照、币种、税费与用量口径。",
            method=(
                f"使用保存的价格快照 {minimum_plan.cost_estimate.price_snapshot_id} "
                "核对目录价格、汇率、计量单位与预算上限；不得替换为最新目录后直接沿用旧结论。"
            ),
            pass_criteria=(
                "成本区间可复算且与报告一致；若超出预算或价格缺失，明确记录并给出解除条件。"
            ),
            data_needed=["价格目录快照", "预算上限", "实际用量预估"],
        ),
        PocStep(
            step_no=3,
            title="用代表样本执行 PoC 验证",
            goal="用真实样本验证文档解析、检索质量、延迟与并发是否达到目标。",
            method=(
                f"针对「{project_name}」准备代表性文档样本与问题集，搭建最小可行档"
                f"（{minimum_plan.architecture_template_id}）并记录实测延迟、吞吐、召回与存储。"
            ),
            pass_criteria="代表性样本上的实测结果达到目标；未达到时记录差距并回到推荐闭环重算。",
            data_needed=["代表性文档样本", "代表性问题集", "目标延迟与并发"],
        ),
        PocStep(
            step_no=4,
            title="校验权限、审计与安全边界",
            goal="验证报告声明的硬约束在真实部署中生效。",
            method="按输入中的安全与合规要求执行权限隔离、审计留存、人工复核与数据不出域检查。",
            pass_criteria="硬约束全部通过验证；任何失败项不得通过软偏好或成本优势抵消。",
            data_needed=["安全要求清单", "权限矩阵", "审计日志样例"],
        ),
        PocStep(
            step_no=5,
            title="记录实测结果并重新生成报告",
            goal="把 PoC 实测结果回填到新的输入中，重新生成可追溯的推荐与报告。",
            method="将实测值、偏差与确认事项写入新的输入快照，重新生成推荐/成本/报告并保留旧报告用于追溯。",
            pass_criteria="新报告与旧报告的差异可复算、可追溯，且旧报告被标记为过期而非冒充最新。",
            data_needed=["PoC 实测记录", "偏差说明", "更新后的输入"],
        ),
    ]


def _confirmation_items(recommendation: Recommendation) -> list[ConfirmationItem]:
    items: list[ConfirmationItem] = []
    seen: set[str] = set()
    for issue in recommendation.required_confirmations:
        if issue.code in seen:
            continue
        seen.add(issue.code)
        items.append(
            ConfirmationItem(
                code=issue.code,
                message=_truncate(issue.message, 1000),
                field_paths=list(issue.field_paths)[:50],
                status=ConfirmationStatus.PENDING,
                suggestion=(
                    _truncate(issue.suggestion, 1000)
                    if issue.suggestion is not None
                    else None
                ),
            )
        )
        if len(items) >= 100:
            break
    return items


def _input_snapshot(profile: CompanyProfile, recommendation: Recommendation) -> InputSnapshot:
    payload = profile.model_dump(mode="json")
    return InputSnapshot(
        snapshot_id=recommendation.references.input_snapshot_id,
        trace_id=profile.trace_id,
        schema_version="1.0.0",
        captured_at=profile.created_at,
        canonical_sha256=canonical_json_digest(payload),
        profile=payload,
    )


def _rule_snapshot(
    recommendation: Recommendation,
    rule_catalogs: RuleCatalogSet,
) -> RuleSnapshot:
    content: dict[str, Any] = {
        "rule_catalogs": rule_catalogs.model_dump(mode="json"),
        "rule_set_id": recommendation.references.rule_set_id,
        "rule_set_version": recommendation.references.rule_set_version,
    }
    return RuleSnapshot(
        snapshot_id=recommendation.references.rule_snapshot_id,
        schema_version="1.0.0",
        source="pinned rule catalogs (constraints, recommendations, policies)",
        content_sha256=canonical_json_digest(content),
        content=ensure_finite_json_value(content),
        rule_set_id=recommendation.references.rule_set_id,
        rule_set_version=recommendation.references.rule_set_version,
    )


def _catalog_snapshot(
    recommendation: Recommendation,
    architectures: ArchitectureCatalog,
    catalogs: CatalogBundle,
    engine_catalog_snapshot: CatalogSnapshot | None,
    workload: WorkloadProfileResult | None,
    score_evidence: Mapping[tuple[Any, Any], DimensionEvidence] | None,
) -> ReportCatalogSnapshot:
    content: dict[str, Any] = {
        "architectures": architectures.model_dump(mode="json"),
        "catalogs": catalogs.model_dump(mode="json"),
        "engine_catalog_snapshot": (
            engine_catalog_snapshot.model_dump(mode="json")
            if engine_catalog_snapshot is not None
            else None
        ),
        "workload": workload.model_dump(mode="json") if workload is not None else None,
        "score_evidence": _score_evidence_to_dict(score_evidence),
    }
    digest = canonical_json_digest(content)
    return ReportCatalogSnapshot(
        snapshot_id=recommendation.references.catalog_snapshot_id,
        schema_version="1.0.0",
        source="pinned architecture, model, hardware, price, workload and scoring evidence snapshot",
        content_sha256=digest,
        content=ensure_finite_json_value(content),
        catalog_version=("catalog_" + digest.split(":", 1)[1][:24])[:128],
    )


def build_report(
    profile: CompanyProfile | Mapping[str, Any],
    result: RecommendationResult,
    *,
    rule_catalogs: RuleCatalogSet,
    architectures: ArchitectureCatalog,
    catalogs: CatalogBundle,
    engine_catalog_snapshot: CatalogSnapshot | None = None,
    workload: WorkloadProfileResult | None = None,
    score_evidence: Mapping[tuple[Any, Any], DimensionEvidence] | None = None,
    created_at: datetime | None = None,
    report_id: str | None = None,
    provenance: BenchmarkProvenance | None = None,
) -> Report:
    """Build a schema-valid, deterministic :class:`Report`."""
    try:
        parsed_profile = (
            profile
            if isinstance(profile, CompanyProfile)
            else CompanyProfile.model_validate(profile)
        )
        recommendation = result.recommendation
        trace = result.trace
    except Exception as exc:  # pragma: no cover - defensive boundary
        raise ReportBuildError("invalid profile or recommendation result") from exc

    if not isinstance(recommendation, Recommendation):
        raise ReportBuildError("recommendation result must carry a Recommendation")
    if not isinstance(trace, RecommendationTrace):
        raise ReportBuildError("recommendation result must carry a trace")
    if report_id is not None and not str(report_id).strip():
        raise ReportBuildError("report_id must be non-empty")
    if provenance is None:
        provenance = recommendation.provenance
    elif recommendation.provenance is None:
        provenance = provenance
    elif recommendation.provenance != provenance:
        raise ReportBuildError("provenance must match the recommendation provenance")

    input_snapshot = _input_snapshot(parsed_profile, recommendation)
    rule_snapshot = _rule_snapshot(recommendation, rule_catalogs)
    catalog_snapshot = _catalog_snapshot(
        recommendation,
        architectures,
        catalogs,
        engine_catalog_snapshot,
        workload,
        score_evidence,
    )

    _tier_order = {
        TierName.ECONOMIC: 0,
        TierName.BALANCED: 1,
        TierName.HIGH_QUALITY: 2,
    }
    tiers = sorted(
        recommendation.tiers,
        key=lambda item: _tier_order.get(item.tier, 99),
    )
    generated = [
        tier for tier in tiers if tier.status is TierGenerationStatus.GENERATED
    ]
    first_generated = generated[0] if generated else None
    minimum_viable_tier = first_generated.tier if first_generated is not None else None
    minimum_plan = first_generated.solution if first_generated is not None else None
    if minimum_plan is not None and first_generated is None:  # pragma: no cover
        raise ReportBuildError("minimum plan requires a generated tier")
    cost_summary = minimum_plan.cost_estimate if minimum_plan is not None else None
    status = _recommendation_status_to_report(recommendation, len(generated))
    if status in (
        ReportStatus.NO_SOLUTION,
        ReportStatus.BLOCKED_BY_HARD_CONFLICT,
    ) and recommendation.no_solution is None:
        raise ReportBuildError("a no-solution recommendation requires no_solution details")

    recalculation = (
        _recalculation(minimum_plan.cost_estimate, minimum_viable_tier)
        if minimum_plan is not None and minimum_viable_tier is not None
        else None
    )
    calculation_snapshot = _calculation_snapshot(
        snapshot_id=recommendation.references.calculation_snapshot_id,
        cost=cost_summary,
        input_snapshot_id=input_snapshot.snapshot_id,
        rule_snapshot_id=rule_snapshot.snapshot_id,
        catalog_snapshot_id=catalog_snapshot.snapshot_id,
        rule_digest=rule_snapshot.content_sha256,
        catalog_digest=catalog_snapshot.content_sha256,
    )

    version_stamp = _versions_stamp(recommendation, minimum_plan)
    traceability = ReportTraceability(
        profile_snapshot_id=input_snapshot.snapshot_id,
        recommendation_id=recommendation.id,
        recommendation_references=recommendation.references,
        rule_digest=rule_snapshot.content_sha256,
        catalog_digest=catalog_snapshot.content_sha256,
    )

    display = ReportDisplay(
        amount_decimals=2,
        percent_decimals=1,
        thousands_separator=",",
        currency_display="code",
        missing_value_text="unknown（未知，待确认）",
        date_format="YYYY-MM-DD",
        html_escape_required=True,
    )

    derived_parameters = build_derived_parameters(
        parsed_profile, recommendation, minimum_plan, workload
    )
    poc_steps = _poc_steps(parsed_profile, recommendation, minimum_plan)
    confirmations = _confirmation_items(recommendation)
    unknowns = collect_unknowns(parsed_profile, recommendation)
    soft_scores: list[SoftScoreProfile] = list(recommendation.soft_scores)[:100]

    title = _truncate(
        f"{parsed_profile.project.project_name} {REPORT_TITLE_SUFFIX}", 300
    )
    effective_created_at = created_at if created_at is not None else _utc_now()
    if effective_created_at.tzinfo is None:
        raise ReportBuildError("created_at must be timezone-aware")
    effective_report_id = report_id or _report_id_for(
        recommendation.id, rule_snapshot.content_sha256, catalog_snapshot.content_sha256
    )

    section_bodies = build_sections(
        profile=parsed_profile,
        recommendation=recommendation,
        trace=trace,
        input_snapshot=input_snapshot,
        rule_snapshot=rule_snapshot,
        catalog_snapshot=catalog_snapshot,
        calculation_snapshot=calculation_snapshot,
        version_stamp=version_stamp,
        derived_parameters=derived_parameters,
        poc_steps=poc_steps,
        confirmations=confirmations,
        unknowns=unknowns,
        minimum_plan=minimum_plan,
        status=status,
        test_only=is_test_only_bundle(catalogs),
    )
    sections = [
        ReportSection(
            section_code=code,
            title=SECTION_DEFAULT_TITLES[code],
            display_order=SECTION_DISPLAY_ORDER[code],
            content_markdown=_single_line(section_bodies[code][0], 20000),
            key_points=[_single_line(point, 1000) for point in section_bodies[code][1]][:10],
        )
        for code in SECTION_ORDER
    ]

    return Report(
        id=effective_report_id,
        schema_version="1.0.0",
        created_at=effective_created_at,
        source_versions=parsed_profile.source_versions,
        assumptions=list(recommendation.assumptions)[:50],
        confidence=recommendation.confidence,
        trace_id=recommendation.trace_id,
        recommendation_id=recommendation.id,
        status=status,
        title=title,
        tiers=tiers,
        minimum_viable_tier=minimum_viable_tier,
        minimum_plan=minimum_plan,
        cost_summary=cost_summary,
        recalculation=recalculation,
        sections=sections,
        derived_parameters=derived_parameters[:100],
        poc_validation_steps=poc_steps[:50],
        input_snapshot=input_snapshot,
        rule_snapshot=rule_snapshot,
        catalog_snapshot=catalog_snapshot,
        calculation_snapshot=calculation_snapshot,
        confirmations=confirmations,
        unknowns=unknowns[:200],
        excluded_options=list(recommendation.excluded_options)[:200],
        risks=list(recommendation.risks)[:200],
        missing_information=list(recommendation.missing_information)[:100],
        no_solution=recommendation.no_solution,
        traceability=traceability,
        version_stamp=version_stamp,
        display=display,
        soft_scores=soft_scores,
        provenance=provenance,
    )
