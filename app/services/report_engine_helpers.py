"""Formatting and derivation helpers for the phase-6 report engine.

Everything in this module is deterministic and pure: no clock, no filesystem,
no network.  Unknown values are always rendered as an explicit ``unknown``
marker (see :data:`MISSING_VALUE_TEXT`) and never as zero.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping, Sequence

from app.schemas.common import (
    FIELD_PATH_PATTERN,
    FormulaReference,
    MoneyRange,
    ValueStatus,
)
from app.schemas.company_profile import CompanyProfile
from app.schemas.costing import BudgetStatus, CostQuantity
from app.schemas.recommendation import (
    CostEstimate,
    CostUnitTaskBasis,
    GeneratedSolution,
    Recommendation,
    TierGenerationStatus,
    TierName,
)
from app.schemas.recommendation_trace import RecommendationTrace
from app.schemas.report import (
    CalculationSnapshot,
    CatalogSnapshot,
    ConfirmationItem,
    DerivedParameter,
    PocStep,
    ReportStatus,
    ReportUnknown,
    ReportVersionStamp,
    RuleSnapshot,
    SectionCode,
)
from app.schemas.scoring import SCORE_TOLERANCE, SoftScoreProfile
from app.schemas.workload_profile import (
    DerivedEstimate,
    DocumentMetric,
    WorkloadProfileResult,
)

__all__ = [
    "MISSING_VALUE_TEXT",
    "build_derived_parameters",
    "build_sections",
    "collect_unknowns",
    "cost_result_value",
    "format_budget_assessments",
    "format_cost_brief",
    "format_cost_summary",
    "money_text",
]

MISSING_VALUE_TEXT = "unknown（未知，待确认）"
_UNKNOWN_TEXT = "unknown"
_MAX_TEXT = 500
_UNKNOWN_BOUND_TEXT = "unknown（未估算/未知）"
_MISSING_UNIT_REQUEST_TEXT = "未估算/未知（缺少每月请求量输入，不按 0 计算）"
_MISSING_UNIT_TASK_TEXT = "未估算/未知（未提供每月成功任务量输入，不按 0 计算）"
_UNKNOWN_SCORE_TEXT = "unknown（未知，不按 0 计算）"


def _enum(value: Any) -> str:
    return str(getattr(value, "value", value))


def _truncate(text: Any, limit: int = _MAX_TEXT) -> str:
    value = str(text).strip()
    if not value:
        value = "未提供"
    return value[:limit]


def fmt(value: Any) -> str:
    """Render a JSON value for human-readable report text."""
    if value is None:
        return "未提供"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, str):
        if value == _UNKNOWN_TEXT:
            return "unknown（未知）"
        return value if value else "未提供"
    if isinstance(value, (list, tuple)):
        if not value:
            return "未选择"
        return "、".join(fmt(item) for item in value)
    if isinstance(value, Mapping):
        return json.dumps(
            {str(k): value[k] for k in sorted(value, key=str)},
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
    return str(value)


def _display_dict(data: Mapping[str, Any], keys: Sequence[str]) -> list[str]:
    lines: list[str] = []
    for key in keys:
        if key in data:
            lines.append(f"- {key}: {fmt(data[key])}")
    return lines


def _sub(profile: CompanyProfile, name: str, keys: Sequence[str]) -> list[str]:
    section = getattr(profile, name, None)
    if section is None:
        return [f"- {name}: 未提供"]
    payload = section.model_dump(mode="json")
    return _display_dict(payload, keys)


def _fmt_number(value: float | None) -> str:
    if value is None:
        return _UNKNOWN_TEXT
    return f"{float(value):.2f}"


def money_text(amount: MoneyRange | None) -> str:
    """Render a money range without ever turning unknown into zero."""
    if amount is None:
        return MISSING_VALUE_TEXT
    if amount.value_status is ValueStatus.UNKNOWN or (
        amount.lower is None and amount.upper is None
    ):
        return MISSING_VALUE_TEXT
    currency = amount.currency.code
    lower = amount.lower
    upper = amount.upper
    if lower is not None and upper is not None:
        if lower == upper:
            return f"{currency} {_fmt_number(lower)}"
        return f"{currency} {_fmt_number(lower)} ~ {_fmt_number(upper)}"
    if upper is not None:
        return f"{currency} ≤ {_fmt_number(upper)}"
    return f"{currency} ≥ {_fmt_number(lower)}"


def cost_result_value(cost: CostEstimate) -> float | None:
    """Return one deterministic representative amount (range upper bound).

    Preference order: monthly, one_time, annual, unit_task.  ``None`` is
    returned when no bound is known; callers must not substitute zero.
    """
    candidates: list[MoneyRange | None] = [
        cost.monthly.amount,
        cost.one_time.amount,
        cost.annual,
        cost.unit_task,
    ]
    for amount in candidates:
        if amount is None:
            continue
        if amount.value_status is ValueStatus.UNKNOWN:
            continue
        bound = amount.upper if amount.upper is not None else amount.lower
        if bound is not None:
            return float(bound)
    return None


def _cost_status_text(cost: CostEstimate | None) -> str:
    if cost is None:
        return "未知（无生成方案）"
    status = _enum(cost.status)
    if status == "unknown":
        return "unknown（未知，不按 0 计）"
    if status == "measured":
        return "measured（数据来源标记为实测；不代表本阶段已完成 PoC 实测）"
    return "estimate（估算）"


_BUDGET_PERIOD_TEXT = {
    "one_time": "一次性",
    "monthly": "月度",
    "annual": "年度",
}
_BUDGET_STATUS_TEXT = {
    BudgetStatus.WITHIN: "成本上限不超过预算下界（已满足）",
    BudgetStatus.EXCEEDS: "成本下限超过预算上界（超预算）",
    BudgetStatus.CROSSES: "成本区间与预算区间跨界（未证明满足）",
    BudgetStatus.COST_UNKNOWN: "成本未知（未证明满足，不按 0 处理）",
    BudgetStatus.BUDGET_UNKNOWN: "预算未知（未证明满足，不按 0 处理）",
}


def _budget_range_text(amount: MoneyRange | None) -> str:
    """Render a budget/cost range; unknown is never rendered as zero."""
    if amount is None:
        return _UNKNOWN_BOUND_TEXT
    if amount.value_status is ValueStatus.UNKNOWN or (
        amount.lower is None and amount.upper is None
    ):
        return _UNKNOWN_BOUND_TEXT
    return money_text(amount)


def _quantity_basis_text(basis: CostQuantity | None) -> str:
    if basis is None:
        return "未提供"
    if (
        basis.value_status is ValueStatus.UNKNOWN
        or basis.lower is None
        or basis.upper is None
    ):
        bounds = _UNKNOWN_BOUND_TEXT
    elif basis.lower == basis.upper:
        bounds = _fmt_number(basis.lower)
    else:
        bounds = f"{_fmt_number(basis.lower)} ~ {_fmt_number(basis.upper)}"
    suffix = f"；依据：{basis.basis}" if basis.basis else ""
    return (
        f"每月请求量={bounds} {basis.unit}；状态={_enum(basis.value_status)}{suffix}"
    )


def _unit_task_basis_text(basis: CostUnitTaskBasis | None) -> str:
    if basis is None:
        return "未提供"
    quantity = basis.successful_tasks_per_month
    if quantity.value_status is ValueStatus.UNKNOWN or quantity.value is None:
        amount = "unknown（未知，不按 0 计算）"
    else:
        amount = _fmt_number(quantity.value)
    text = (
        f"每月成功任务量={amount} {quantity.unit}；"
        f"状态={_enum(quantity.value_status)}；定义：{basis.definition}"
    )
    if basis.sources:
        text += f"；来源：{fmt(basis.sources)}"
    if basis.assumptions:
        text += f"；口径假设：{fmt(basis.assumptions)}"
    return text


def _unit_request_status_text(cost: CostEstimate) -> str:
    request = cost.unit_request
    if request is None:
        return _MISSING_UNIT_REQUEST_TEXT
    if request.value_status is ValueStatus.UNKNOWN:
        return _MISSING_UNIT_REQUEST_TEXT
    return money_text(request)


def _unit_task_status_text(cost: CostEstimate) -> str:
    task = cost.unit_task
    if task is None:
        return _MISSING_UNIT_TASK_TEXT
    if task.value_status is ValueStatus.UNKNOWN:
        return f"{money_text(task)}（不按 0 计算）"
    return money_text(task)


def format_budget_assessments(cost: CostEstimate | None) -> list[str]:
    """Render every budget verdict on one cost estimate.

    Every text fragment is plain text (the HTML exporter escapes it); unknown
    budget/cost ranges are rendered as an explicit unknown marker, never 0.
    """
    if cost is None:
        return ["- 预算判定：无（没有成本估算，不视为满足预算，也不按 0 计算）。"]
    if not cost.budget_assessments:
        return [
            "- 预算判定：无评估记录（未执行预算判定，或预算/硬上限标志为 unknown；"
            "unknown 不视为满足，也不按 0 计算）。"
        ]
    lines = ["- 预算判定："]
    for assessment in cost.budget_assessments:
        kind = "硬上限（hard cap）" if assessment.is_hard_cap else "软上限（soft target）"
        period_label = _BUDGET_PERIOD_TEXT.get(assessment.period, assessment.period)
        satisfied = "已满足" if assessment.satisfied else "未证明满足"
        risk = "是" if assessment.overspend_risk else "否"
        status_label = _BUDGET_STATUS_TEXT.get(assessment.status, _enum(assessment.status))
        lines.append(
            "  - {name}：周期={period}（{period_label}）；类型={kind}；"
            "预算区间：{budget}；成本区间：{cost}；状态={status}（{status_label}）；"
            "满足判定={satisfied}；超支风险={risk}；说明：{message}".format(
                name=assessment.name,
                period=assessment.period,
                period_label=period_label,
                kind=kind,
                budget=_budget_range_text(assessment.budget),
                cost=_budget_range_text(assessment.cost),
                status=_enum(assessment.status),
                status_label=status_label,
                satisfied=satisfied,
                risk=risk,
                message=assessment.message,
            )
        )
    return lines


def _budget_brief(cost: CostEstimate) -> str:
    if not cost.budget_assessments:
        return "无评估记录（未执行或输入未知；不视为满足，不按 0 计算）"
    items: list[str] = []
    for assessment in cost.budget_assessments:
        kind = "硬上限" if assessment.is_hard_cap else "软上限"
        satisfied = "已满足" if assessment.satisfied else "未证明满足"
        risk = "是" if assessment.overspend_risk else "否"
        items.append(
            f"[{assessment.name} 周期={assessment.period} {kind}："
            f"预算区间 {_budget_range_text(assessment.budget)}；"
            f"成本区间 {_budget_range_text(assessment.cost)}；"
            f"状态 {_enum(assessment.status)}；{satisfied}；超支风险 {risk}]"
        )
    return "；".join(items)


def format_cost_brief(cost: CostEstimate | None) -> str:
    """One-paragraph cost summary used by tier lines and brief listings."""
    if cost is None:
        return "未提供（没有生成方案）"
    return (
        f"状态 {_cost_status_text(cost)}；一次性 {money_text(cost.one_time.amount)}；"
        f"月度 {money_text(cost.monthly.amount)}；年度 {money_text(cost.annual)}；"
        f"单位请求成本 {_unit_request_status_text(cost)}"
        + (
            f"（口径：{_quantity_basis_text(cost.unit_request_basis)}）"
            if cost.unit_request_basis is not None
            else ""
        )
        + f"；单位任务成本 {_unit_task_status_text(cost)}"
        + (
            f"（口径：{_unit_task_basis_text(cost.unit_task_basis)}）"
            if cost.unit_task_basis is not None
            else ""
        )
        + f"；预算判定 {_budget_brief(cost)}；币种 {cost.currency.code}"
    )


def format_cost_summary(cost: CostEstimate | None) -> list[str]:
    """Render detailed cost lines (basis, formula, currency, items)."""
    if cost is None:
        return ["- 成本：无生成方案，不存在可列出的成本估算（不以 0 代替）。"]
    lines = [
        f"- 成本状态：{_cost_status_text(cost)}",
        f"- 币种：{cost.currency.code}",
        f"- 一次性成本：{money_text(cost.one_time.amount)}",
        f"- 月度成本：{money_text(cost.monthly.amount)}",
        f"- 年度成本：{money_text(cost.annual)}",
        f"- 单位请求成本：{_unit_request_status_text(cost)}"
        + (
            f"（口径：{_quantity_basis_text(cost.unit_request_basis)}）"
            if cost.unit_request_basis is not None
            else ""
        ),
        f"- 单位任务成本：{_unit_task_status_text(cost)}"
        + (
            f"（口径：{_unit_task_basis_text(cost.unit_task_basis)}）"
            if cost.unit_task_basis is not None
            else ""
        ),
        f"- 区域：{fmt(cost.region)}；税费口径：{fmt(cost.tax_basis)}",
        f"- 价格快照：{fmt(cost.price_snapshot_id)}；成本快照：{fmt(cost.cost_snapshot_id)}",
        f"- 成本公式：{cost.formula_id}@{cost.formula_version}",
        f"- 包含类别：{fmt([_enum(item) for item in cost.included_categories])}",
        f"- 不包含类别：{fmt([_enum(item) for item in cost.excluded_categories])}",
        "- 运维成本：{}；监控成本：{}；人工复核成本：{}".format(
            "包含" if cost.includes_operations else "不包含",
            "包含" if cost.includes_monitoring else "不包含",
            "包含" if cost.includes_manual_review else "不包含",
        ),
        f"- 置信度：{_enum(cost.confidence)}",
    ]
    if cost.tax_inclusion is not None:
        lines.append(f"- 税费包含情况：{fmt(_enum(cost.tax_inclusion))}")
    if cost.cost_items is not None:
        lines.append("- 成本明细：")
        if not cost.cost_items:
            lines.append("  - 无明细项（未命中价格时保持 unknown，不补零）")
        for item in cost.cost_items:
            formula = (
                f"{item.formula_ref.formula_id}@{item.formula_ref.formula_version}"
                if item.formula_ref is not None
                else "未提供"
            )
            lines.append(
                "  - {label}（{category}）：{amount}；依据：{basis}；来源：{sources}；"
                "目录项：{catalog}；公式：{formula}".format(
                    label=item.label,
                    category=_enum(item.category),
                    amount=money_text(item.amount),
                    basis=item.basis,
                    sources=fmt(item.sources),
                    catalog=fmt(item.catalog_item_id),
                    formula=formula,
                )
            )
    else:
        lines.append("- 成本明细：未提供分项明细（详见保存的成本快照/公式）。")
    if cost.exchange_rate is not None:
        rate = cost.exchange_rate
        lines.append(
            "- 汇率：{} -> {}，rate={}；生效日期：{}；来源：{}".format(
                rate.base_currency.code,
                rate.quote_currency.code,
                rate.rate.value if getattr(rate.rate, "value", None) is not None else fmt(rate.rate),
                fmt(rate.effective_date),
                fmt(rate.source),
            )
        )
    lines.extend(format_budget_assessments(cost))
    if cost.assumptions:
        lines.append("- 成本假设：")
        lines.extend(f"  - {item}" for item in cost.assumptions)
    if cost.notes:
        lines.append("- 成本备注：")
        lines.extend(f"  - {item}" for item in cost.notes)
    return lines


# ---------------------------------------------------------------------------
# Derived parameters
# ---------------------------------------------------------------------------
def _valid_field_path(path: Any) -> bool:
    return (
        isinstance(path, str)
        and bool(path)
        and bool(re.fullmatch(FIELD_PATH_PATTERN, path))
    )


def _estimate_params(
    label: str,
    estimate: DerivedEstimate | None,
    *,
    unit_fallback: str = "unknown",
    limit: int,
) -> list[DerivedParameter]:
    if estimate is None:
        return []
    basis = (
        f"{estimate.formula_id}@{estimate.formula_version}；来源：{_enum(estimate.source)}；"
        f"置信度：{_enum(estimate.confidence)}"
    )
    if estimate.value_range is not None:
        basis += "；区间边界与单位见工作量估算快照"
    formula = f"{estimate.formula_id}@{estimate.formula_version}"[:200]
    unit = _truncate(estimate.unit or unit_fallback, 32)
    assumptions = [_truncate(item, 300) for item in list(estimate.assumptions)[:20]]
    source_paths: list[str] = []
    for ref in estimate.input_fields:
        path = getattr(ref, "field_path", None)
        if _valid_field_path(path) and path not in source_paths:
            source_paths.append(path)
    source_paths = source_paths[:50]

    status = estimate.value_status
    value_range = estimate.value_range
    known_range = (
        status is ValueStatus.KNOWN
        and value_range is not None
        and (value_range.lower is not None or value_range.upper is not None)
    )
    if not known_range:
        return [
            DerivedParameter(
                name=_truncate(label, 100),
                value_status=ValueStatus.UNKNOWN,
                value=None,
                unit=unit,
                basis=_truncate(basis + "；输入不足，保持 unknown，不按 0 计", 500),
                formula=formula,
                assumptions=assumptions,
                source_field_paths=source_paths,
            )
        ][:limit]

    lower = value_range.lower
    upper = value_range.upper
    if lower is not None and upper is not None and lower == upper:
        return [
            DerivedParameter(
                name=_truncate(label, 100),
                value_status=ValueStatus.KNOWN,
                value=float(lower),
                unit=unit,
                basis=_truncate(basis, 500),
                formula=formula,
                assumptions=assumptions,
                source_field_paths=source_paths,
            )
        ][:limit]
    items: list[DerivedParameter] = []
    if lower is not None:
        items.append(
            DerivedParameter(
                name=_truncate(f"{label}（下限）", 100),
                value_status=ValueStatus.KNOWN,
                value=float(lower),
                unit=unit,
                basis=_truncate(basis + "；区间下界", 500),
                formula=formula,
                assumptions=assumptions,
                source_field_paths=source_paths,
            )
        )
    if upper is not None:
        items.append(
            DerivedParameter(
                name=_truncate(f"{label}（上限）", 100),
                value_status=ValueStatus.KNOWN,
                value=float(upper),
                unit=unit,
                basis=_truncate(basis + "；区间上界", 500),
                formula=formula,
                assumptions=assumptions,
                source_field_paths=source_paths,
            )
        )
    return items[:limit]


def build_derived_parameters(
    profile: CompanyProfile,
    recommendation: Recommendation,
    minimum_plan: GeneratedSolution | None,
    workload: WorkloadProfileResult | None,
) -> list[DerivedParameter]:
    """Collect system-derived technical parameters (workload + resources)."""
    del profile, recommendation  # reserved for future deterministic derivations
    result: list[DerivedParameter] = []
    budget = 100

    def push(items: Iterable[DerivedParameter]) -> None:
        nonlocal budget
        for item in items:
            if budget <= 0:
                return
            result.append(item)
            budget -= 1

    if workload is not None:
        rv = workload.request_volume
        for label, est in [
            ("日请求量", rv.daily_requests),
            ("月请求量", rv.monthly_requests),
            ("每日活跃秒数", rv.active_seconds_per_day),
            ("平均 QPS", rv.average_qps),
            ("峰值系数", rv.peak_factor),
            ("人工指定峰值 QPS", rv.manual_peak_qps),
            ("峰值 QPS", rv.peak_qps),
        ]:
            push(_estimate_params(label, est, limit=budget))
        for label, est in [
            ("可接受等待目标", workload.latency.acceptable_wait_target),
            ("首 token P95", workload.latency.first_token_p95),
            ("完整响应 P95", workload.latency.full_response_p95),
            ("生成耗时", workload.latency.generation_duration),
            ("排队等待 P95", workload.latency.queue_wait_p95),
            ("请求驻留 P95", workload.latency.request_residency_p95),
        ]:
            push(_estimate_params(label, est, limit=budget))
        push(
            _estimate_params(
                "峰值并发", workload.concurrency.peak_concurrency, limit=budget
            )
        )
        tokens = workload.tokens
        for label, est in [
            ("单次请求输入 token", tokens.input_tokens_per_request),
            ("单次请求输出 token", tokens.output_tokens_per_request),
            ("单次请求总 token", tokens.total_tokens_per_request),
            ("日输入 token", tokens.daily_input_tokens),
            ("日输出 token", tokens.daily_output_tokens),
            ("月输入 token", tokens.monthly_input_tokens),
            ("月输出 token", tokens.monthly_output_tokens),
        ]:
            push(_estimate_params(label, est, limit=budget))
        documents = workload.documents
        if documents is not None:
            document_metrics: list[tuple[str, DocumentMetric]] = [
                ("文档总大小", documents.total_size_gb),
                ("文件数量", documents.file_count),
                ("页数", documents.page_count),
                ("文本字符数", documents.text_characters),
                ("chunk 数量", documents.chunk_count),
                ("文档 token 数", documents.token_count),
                ("文本存储字节", documents.text_storage_bytes),
                ("向量原始存储字节", documents.vector_raw_storage_bytes),
                ("元数据存储字节", documents.metadata_storage_bytes),
                ("索引存储字节", documents.index_storage_bytes),
                ("存储总字节", documents.total_storage_bytes),
                ("单次更新增量 chunk", documents.incremental_chunks_per_update),
                ("月度增量 chunk", documents.monthly_incremental_chunks),
                ("月度增量 token", documents.monthly_incremental_tokens),
                ("月度增量存储字节", documents.monthly_incremental_storage_bytes),
            ]
            for label, metric in document_metrics:
                if metric is None:
                    continue
                if metric.sample_extrapolated is not None:
                    push(
                        _estimate_params(
                            f"{label}（样本外推）",
                            metric.sample_extrapolated,
                            limit=budget,
                        )
                    )
                else:
                    push(
                        _estimate_params(
                            f"{label}（人工估算）", metric.manual, limit=budget
                        )
                    )
        analysis = workload.document_analysis
        if analysis is not None:
            for label, est in [
                ("文档分析 chunk 数", analysis.chunk_count),
                ("文档分析 token 数", analysis.token_count),
                ("文档分析文本字符数", analysis.text_characters),
                ("文档分析向量存储字节", analysis.vector_raw_storage_bytes),
                ("文档分析元数据存储字节", analysis.metadata_storage_bytes),
                ("文档分析索引存储字节", analysis.index_storage_bytes),
                ("文档分析存储总字节", analysis.total_storage_bytes),
            ]:
                push(_estimate_params(f"{label}（分析快照）", est, limit=budget))

    if minimum_plan is not None:
        for resource in minimum_plan.resource_requirements:
            if budget <= 0:
                break
            description = resource.description or _enum(resource.resource_type)
            result.append(
                DerivedParameter(
                    name=_truncate(f"资源需求：{description}", 100),
                    value_status=resource.value_status,
                    value=resource.value if resource.value_status is ValueStatus.KNOWN else None,
                    unit=_truncate(resource.unit or "unknown", 32),
                    basis=_truncate(resource.basis, 500),
                    formula=None,
                    assumptions=[],
                    source_field_paths=[],
                )
            )
            budget -= 1
    return result


def collect_unknowns(
    profile: CompanyProfile, recommendation: Recommendation
) -> list[ReportUnknown]:
    """Collect profile field paths whose input value is explicitly unknown."""
    payload = profile.model_dump(mode="json")
    found: list[tuple[str, Any]] = []

    def walk(value: Any, path: str) -> None:
        if len(found) >= 200:
            return
        if isinstance(value, Mapping):
            for key in value:
                child = f"{path}.{key}" if path else str(key)
                walk(value[key], child)
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")
        elif isinstance(value, str) and value == _UNKNOWN_TEXT:
            if _valid_field_path(path):
                found.append((path, value))

    walk(payload, "")
    items: list[ReportUnknown] = []
    seen: set[str] = set()
    for path, _value in found:
        if path in seen:
            continue
        seen.add(path)
        items.append(
            ReportUnknown(
                field_path=path,
                value="unknown",
                message=_truncate(f"输入字段 {path} 为 unknown（未知）。", 500),
                impact=(
                    "该字段未被按 0/false 处理；在确认前相关成本、容量、权限或合规判断保持 unknown，"
                    "需在 PoC 前确认。"
                ),
                requires_confirmation=True,
            )
        )
    return items


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------
def _profile_summary(profile: CompanyProfile) -> list[str]:
    lines: list[str] = ["### 项目信息"]
    lines += _sub(
        profile,
        "project",
        [
            "project_name",
            "organization_alias",
            "industry",
            "industry_other",
            "main_scenarios",
            "main_scenarios_other",
            "query_types",
            "user_groups",
            "launch_goal",
            "existing_rag_system",
        ],
    )
    lines.append("### 文档画像")
    lines += _sub(
        profile,
        "documents",
        [
            "scale_basis",
            "document_total_size",
            "file_count_range",
            "page_count_range",
            "file_formats",
            "file_formats_other",
            "languages",
            "languages_other",
            "scan_ratio",
            "table_ratio",
            "update_frequency",
            "update_frequency_details",
            "update_scale",
            "retention_period",
            "retention_custom_years",
        ],
    )
    lines.append("### 负载与体验期望")
    lines += _sub(
        profile,
        "workload",
        [
            "daily_active_users",
            "questions_per_user_per_day",
            "working_days",
            "working_days_custom",
            "main_usage_periods",
            "fixed_periods",
            "peak_hours",
            "request_concentration",
            "acceptable_wait_time",
            "latency_metric",
            "answer_length",
            "custom_answer_length_chars",
            "has_access_logs",
        ],
    )
    lines.append("### 安全、权限与合规要求")
    lines += _sub(
        profile,
        "security",
        [
            "data_sensitivity",
            "raw_documents_egress_allowed",
            "retrieval_chunks_egress_allowed",
            "user_query_egress_allowed",
            "model_output_egress_allowed",
            "external_service_permission",
            "external_service_regions",
            "external_service_regions_details",
            "explicit_requirements",
            "explicit_requirements_other",
            "personal_data_involved",
            "acl_granularity",
            "must_acl_prefilter",
            "must_provide_citation",
            "must_retain_audit",
            "must_human_review",
            "acceptable_error_risk",
            "needs_realtime_business_systems",
            "business_system_types",
            "business_system_types_other",
        ],
    )
    lines.append("### 部署与预算偏好")
    lines += _sub(profile, "deployment", ["deployment_mode", "device_path", "servers", "cloud_platform_region"])
    lines += _sub(
        profile,
        "budget_preferences",
        [
            "currency",
            "currency_other",
            "one_time_budget",
            "monthly_budget",
            "budget_is_hard_cap",
            "ops_staff",
            "ops_capabilities",
            "preference_ranking",
            "acceptable_complexity",
        ],
    )
    return lines


def _workload_section(workload: WorkloadProfileResult | None) -> list[str]:
    if workload is None:
        return [
            "未保存工作量估算快照：本报告不对请求量、token、存储或并发做额外推导；"
            "相关数值以输入中的原始字段为准，缺失/未知保持 unknown。"
        ]
    lines = [
        f"- 工作量估算快照：{workload.snapshot_id}",
        f"- 公式注册表版本：{workload.formula_registry_version}",
        f"- 请求量口径：",
    ]
    rv = workload.request_volume
    lines.append(f"  - 日请求量：{_estimate_text(rv.daily_requests)}")
    lines.append(f"  - 月请求量：{_estimate_text(rv.monthly_requests)}")
    lines.append(f"  - 峰值 QPS：{_estimate_text(rv.peak_qps)}（来源：{_enum(rv.peak_qps_source)}）")
    lines.append(f"  - 峰值并发：{_estimate_text(workload.concurrency.peak_concurrency)}")
    lines.append("- 延迟目标：")
    lines.append(f"  - 可接受等待目标：{_estimate_text(workload.latency.acceptable_wait_target)}")
    lines.append(f"  - 首 token P95：{_estimate_text(workload.latency.first_token_p95)}")
    lines.append(f"  - 完整响应 P95：{_estimate_text(workload.latency.full_response_p95)}")
    lines.append(f"  - 请求驻留 P95：{_estimate_text(workload.latency.request_residency_p95)}")
    tokens = workload.tokens
    lines.append("- Token 估算：")
    lines.append(f"  - 单次输入：{_estimate_text(tokens.input_tokens_per_request)}")
    lines.append(f"  - 单次输出：{_estimate_text(tokens.output_tokens_per_request)}")
    lines.append(f"  - 月输入：{_estimate_text(tokens.monthly_input_tokens)}")
    lines.append(f"  - 月输出：{_estimate_text(tokens.monthly_output_tokens)}")
    if workload.documents is not None:
        docs = workload.documents
        lines.append("- 文档画像估算：")
        for label, metric in [
            ("文档总大小", docs.total_size_gb),
            ("文件数量", docs.file_count),
            ("页数", docs.page_count),
            ("chunk 数", docs.chunk_count),
            ("存储总字节", docs.total_storage_bytes),
        ]:
            if metric is None:
                continue
            manual = _estimate_text(metric.manual)
            sample = (
                _estimate_text(metric.sample_extrapolated)
                if metric.sample_extrapolated is not None
                else "未提供"
            )
            lines.append(f"  - {label}：人工估算={manual}；样本外推={sample}")
    if workload.document_analysis is not None:
        analysis = workload.document_analysis
        lines.append(
            "- 文档分析估算：分析 {} / 覆盖比例 {} / 状态 {} / 置信度 {}".format(
                analysis.analysis_id,
                analysis.coverage_ratio,
                analysis.completion_status,
                _enum(analysis.confidence),
            )
        )
        lines.append(
            "  - chunk 数：{}；token 数：{}；存储总字节：{}".format(
                _estimate_text(analysis.chunk_count),
                _estimate_text(analysis.token_count),
                _estimate_text(analysis.total_storage_bytes),
            )
        )
    if workload.warnings:
        lines.append("- 工作量估算告警：")
        for warning in workload.warnings:
            lines.append(f"  - {_issue_text(warning)}")
    return lines


def _estimate_text(estimate: DerivedEstimate | None) -> str:
    if estimate is None:
        return MISSING_VALUE_TEXT
    if estimate.value_status is ValueStatus.UNKNOWN:
        return f"{MISSING_VALUE_TEXT}（公式 {estimate.formula_id}@{estimate.formula_version}）"
    value_range = estimate.value_range
    if value_range is None:
        return f"{MISSING_VALUE_TEXT}（公式 {estimate.formula_id}@{estimate.formula_version}）"
    lower = value_range.lower
    upper = value_range.upper
    unit = estimate.unit
    if lower is not None and upper is not None and lower == upper:
        return f"{lower:g} {unit}"
    if lower is not None and upper is not None:
        return f"{lower:g} ~ {upper:g} {unit}"
    if upper is not None:
        return f"≤ {upper:g} {unit}"
    if lower is not None:
        return f"≥ {lower:g} {unit}"
    return MISSING_VALUE_TEXT


def _issue_text(issue: Any) -> str:
    code = getattr(issue, "code", "")
    message = getattr(issue, "message", "")
    paths = getattr(issue, "field_paths", ()) or ()
    suffix = f"（字段：{', '.join(paths[:10])}）" if paths else ""
    return f"[{code}] {message}{suffix}"


def _tier_lines(recommendation: Recommendation, trace: RecommendationTrace) -> list[str]:
    by_tier = {rule.tier: rule for rule in trace.tier_rules}
    lines: list[str] = []
    for tier_result in recommendation.tiers:
        tier = tier_result.tier
        rule = by_tier.get(tier)
        lines.append(f"### {_enum(tier)}")
        if rule is not None:
            lines.append(
                f"- 排序依据：{rule.reason}；选中策略：{rule.selection_reason}"
            )
            lines.append(
                "- 优化顺序：{}；选择规则：{}@{}".format(
                    fmt([_enum(item) for item in rule.optimize_order]),
                    rule.rule_id,
                    rule.rule_version,
                )
            )
        if tier_result.status is TierGenerationStatus.GENERATED and tier_result.solution is not None:
            solution = tier_result.solution
            lines.append(f"- 状态：已生成（generated）")
            lines.append(
                f"- 架构模板：{solution.architecture_template_id}@{solution.architecture_template_version}"
            )
            lines.append(f"- 摘要：{solution.summary}")
            lines.append(f"- 置信度：{_enum(solution.confidence)}")
            lines.append(f"- 成本摘要：{_cost_brief(solution.cost_estimate)}")
            if solution.rationale:
                lines.append("- 理由：")
                lines.extend(f"  - {item}" for item in solution.rationale)
            if solution.quality_gate.gate_id:
                lines.append(
                    f"- 质量门槛：{solution.quality_gate.gate_id}@{solution.quality_gate.gate_version}"
                    f"（{_enum(solution.quality_gate.verdict)}）"
                )
        else:
            lines.append("- 状态：未生成（not_generated）")
            lines.append(f"- 未生成原因：{fmt(tier_result.not_generated_reason)}")
            if tier_result.unlock_conditions:
                lines.append("- 解除条件：")
                lines.extend(f"  - {item}" for item in tier_result.unlock_conditions)
    return lines


def _cost_brief(cost: CostEstimate) -> str:
    return format_cost_brief(cost)


def _soft_score_lines(recommendation: Recommendation) -> list[str]:
    if not recommendation.soft_scores:
        return ["软评分为空（可能处于阶段 3 回退或评分证据不足）；硬约束结果不受影响。"]
    first_order = recommendation.soft_scores[0].preference_order or []
    lines = [
        "偏好排序（权重 0.4/0.3/0.2/0.1 按排序名次映射；未提供排名时四维各 0.25）："
        f"{fmt([_enum(item) for item in first_order])}"
    ]
    for score in recommendation.soft_scores:
        if score.subject_type != "candidate":
            continue
        weighted_text = (
            f"{float(score.weighted_score):.4f}"
            if score.weighted_score is not None
            else MISSING_VALUE_TEXT
        )
        lines.append(
            f"- 候选 {score.subject_id}：加权分={weighted_text}；"
            f"价值状态={_enum(score.value_status)}；置信度={_enum(score.confidence)}；"
            f"tie-break={fmt(score.tie_break_key)}；"
            f"关键假设={fmt(score.assumptions)}；备注={fmt(score.notes)}"
        )
        contributions: list[float] = []
        has_unknown_dimension = False
        for dim in score.dimensions:
            contribution_text, contribution = _score_contribution_text(
                dim, score.weighted_score
            )
            if contribution is None:
                has_unknown_dimension = True
            else:
                contributions.append(contribution)
            lines.append(
                f"  - {_enum(dim.dimension)}：score={dim.score if dim.score is not None else MISSING_VALUE_TEXT}；"
                f"权重={dim.weight:g}；{contribution_text}；"
                f"状态={_enum(dim.value_status)}；置信度={_enum(dim.confidence)}；"
                f"依据={dim.basis}；来源={fmt(dim.sources)}；"
                f"假设={fmt(dim.assumptions)}"
            )
        if has_unknown_dimension or score.weighted_score is None:
            lines.append(
                "  - 贡献核对：存在 unknown 维度或加权分为 null，贡献之和与加权分无法核对"
                "（unknown 不按 0 计算）"
            )
        else:
            total = sum(contributions)
            delta = abs(total - float(score.weighted_score))
            verdict = "通过" if delta <= SCORE_TOLERANCE else "未通过"
            lines.append(
                f"  - 贡献核对：贡献之和={total:.4f}；加权分={float(score.weighted_score):.4f}；"
                f"差值={delta:.6f}；核对{verdict}（容差 {SCORE_TOLERANCE:g}）"
            )
    lines.extend(_score_sensitivity_lines(recommendation))
    return lines


def _score_contribution_text(dim: Any, weighted_score: float | None) -> tuple[str, float | None]:
    """Return the deterministic contribution text and value for one dimension."""
    if (
        dim.value_status is ValueStatus.UNKNOWN
        or dim.score is None
        or weighted_score is None
    ):
        return f"贡献={_UNKNOWN_SCORE_TEXT}", None
    score = float(dim.score)
    weight = float(dim.weight)
    contribution = score * weight
    return f"贡献={score:.4f}×{weight:.4f}={contribution:.4f}", contribution


_SENSITIVITY_BOUNDARY_NOTE = (
    "任一维度权重或单项评分变化使加权分超过该差值时相邻名次可能改变"
    "（确定性边界说明，本报告不重新执行权重扰动）"
)


def _score_sensitivity_lines(recommendation: Recommendation) -> list[str]:
    """Ranking-sensitivity lines over candidate weighted scores."""
    candidates = [
        score
        for score in recommendation.soft_scores
        if score.subject_type == "candidate"
    ]
    if not candidates:
        return []
    known: list[SoftScoreProfile] = []
    unknown: list[SoftScoreProfile] = []
    for score in candidates:
        if (
            score.weighted_score is None
            or score.value_status is ValueStatus.UNKNOWN
            or any(
                dim.value_status is ValueStatus.UNKNOWN or dim.score is None
                for dim in score.dimensions
            )
        ):
            unknown.append(score)
        else:
            known.append(score)
    lines: list[str] = []
    if unknown:
        names = "、".join(score.subject_id for score in unknown)
        lines.append(
            f"排序敏感性：候选 {names} 存在 unknown 维度，加权分为 null，"
            "排序敏感性无法计算（不按 0 处理）"
        )
    if not known:
        return lines
    ranked = sorted(
        known,
        key=lambda score: (
            -float(score.weighted_score),  # type: ignore[arg-type]
            score.tie_break_key or "",
            score.subject_id,
        ),
    )
    if len(ranked) < 2:
        lines.append(
            "排序敏感性：仅有 1 个已知加权分的候选，无相邻名次加权分差"
            f"（{_SENSITIVITY_BOUNDARY_NOTE}）"
        )
        return lines
    for first, second in zip(ranked, ranked[1:]):
        first_score = float(first.weighted_score)  # type: ignore[arg-type]
        second_score = float(second.weighted_score)  # type: ignore[arg-type]
        margin = first_score - second_score
        lines.append(
            f"排序敏感性：相邻名次加权分差 {first.subject_id}（{first_score:.4f}）与 "
            f"{second.subject_id}（{second_score:.4f}）= {margin:.4f}；"
            f"{_SENSITIVITY_BOUNDARY_NOTE}"
        )
    return lines


def _tier_sorting_basis(trace: RecommendationTrace) -> list[str]:
    lines: list[str] = []
    for rule in trace.tier_rules:
        lines.append(
            f"- {_enum(rule.tier)}：{rule.reason}；优化顺序 "
            f"{fmt([_enum(item) for item in rule.optimize_order])}；选择策略 {rule.selection_reason}"
        )
    if trace.notes:
        lines.append("推荐 trace 备注：")
        lines.extend(f"- {note}" for note in trace.notes)
    return lines


def _components_cost_section(
    recommendation: Recommendation, minimum_plan: GeneratedSolution | None
) -> list[str]:
    lines: list[str] = []
    for tier_result in recommendation.tiers:
        if tier_result.status is not TierGenerationStatus.GENERATED or tier_result.solution is None:
            continue
        solution = tier_result.solution
        lines.append(f"### {_enum(tier_result.tier)} 档：{solution.architecture_template_id}")
        if solution.components:
            lines.append("- 组件：")
            for component in solution.components:
                lines.append(
                    f"  - {component.component_name}（{_enum(component.component_type)}，{component.component_id}）："
                    f"{component.role}；数量={fmt(component.quantity)}；配置={fmt(component.configuration)}"
                )
        else:
            lines.append("- 组件：未提供")
        if solution.resource_requirements:
            lines.append("- 资源估算：")
            for resource in solution.resource_requirements:
                value = (
                    str(resource.value)
                    if resource.value_status is ValueStatus.KNOWN and resource.value is not None
                    else MISSING_VALUE_TEXT
                )
                lines.append(
                    f"  - {_enum(resource.resource_type)}：{resource.description}；"
                    f"估算={value} {resource.unit}；状态={_enum(resource.value_status)}；依据={resource.basis}"
                )
        else:
            lines.append("- 资源估算：未提供")
        lines.append("- 成本：")
        lines.extend(f"  {line}" for line in format_cost_summary(solution.cost_estimate))
        if solution.rationale:
            lines.append("- 能力补齐与选择理由：")
            lines.extend(f"  - {item}" for item in solution.rationale)
        if solution.assumptions:
            lines.append("- 该方案假设：")
            lines.extend(f"  - {item}" for item in solution.assumptions)
        if solution.risks:
            lines.append("- 该方案风险：")
            lines.extend(f"  - [{_enum(risk.risk_code)}] {risk.summary}" for risk in solution.risks)
    if not lines:
        lines.append("没有任何生成的方案，因此没有组件、资源或成本明细。")
    return lines


def _excluded_section(recommendation: Recommendation, trace: RecommendationTrace) -> list[str]:
    lines: list[str] = []
    if not recommendation.excluded_options:
        lines.append("没有被排除的候选方案。")
    for option in recommendation.excluded_options:
        candidate = option.candidate
        template = getattr(candidate, "architecture_template_id", None) or getattr(
            candidate, "template_id", None
        )
        lines.append(
            f"- 候选 {fmt(template)}：原因 {_enum(option.reason_code)}；规则 {option.rule_id}@{option.rule_version}；"
            f"说明：{option.message}；字段：{fmt(option.field_paths)}；适用档位：{fmt([_enum(t) for t in option.tier_scope])}"
        )
    capability_lines: list[str] = []
    for tier_result in recommendation.tiers:
        if tier_result.status is TierGenerationStatus.GENERATED and tier_result.solution is not None:
            for line in tier_result.solution.rationale:
                if any(
                    token in line
                    for token in ("能力", "补齐", "升级", "capability", "upgrade", "缺口")
                ):
                    capability_lines.append(f"- {_enum(tier_result.tier)}：{line}")
    if capability_lines:
        lines.append("能力补齐原因：")
        lines.extend(capability_lines)
    if trace.rule_evaluations:
        lines.append("规则命中摘要：")
        for evaluation in trace.rule_evaluations[:100]:
            rule_id = getattr(evaluation, "rule_id", "")
            outcome = getattr(evaluation, "outcome", None) or getattr(evaluation, "status", None)
            lines.append(f"- {rule_id}：{fmt(_enum(outcome) if outcome is not None else None)}")
    return lines


def _risks_section(recommendation: Recommendation) -> list[str]:
    lines: list[str] = []
    if recommendation.assumptions:
        lines.append("已知假设：")
        lines.extend(f"- {item}" for item in recommendation.assumptions)
    else:
        lines.append("已知假设：未提供额外假设。")
    if recommendation.risks:
        lines.append("风险：")
        for risk in recommendation.risks:
            lines.append(
                f"- [{_enum(risk.risk_code)}] {risk.summary}（严重度 {_enum(risk.severity)}）："
                f"{risk.description}；影响：{risk.impact}；缓解：{risk.mitigation}"
            )
    else:
        lines.append("风险：未识别到额外风险；未知项仍需确认。")
    return lines


def _missing_section(recommendation: Recommendation) -> list[str]:
    lines: list[str] = []
    if recommendation.missing_information:
        lines.append("缺失信息：")
        lines.extend(f"- {_issue_text(issue)}" for issue in recommendation.missing_information)
    else:
        lines.append("缺失信息：无。")
    if recommendation.warnings:
        lines.append("告警：")
        lines.extend(f"- {_issue_text(issue)}" for issue in recommendation.warnings)
    return lines


def _poc_section(poc_steps: Sequence[PocStep]) -> list[str]:
    if not poc_steps:
        return ["没有可执行的 PoC 步骤（当前没有生成的方案）。"]
    lines = ["以下步骤均为待执行计划；本报告不声称已完成 PoC 实测。"]
    for step in poc_steps:
        lines.append(f"### 步骤 {step.step_no}：{step.title}")
        lines.append(f"- 目标：{step.goal}")
        lines.append(f"- 方法：{step.method}")
        lines.append(f"- 通过标准：{step.pass_criteria}")
        lines.append(f"- 所需数据：{fmt(step.data_needed)}")
    return lines


def _versions_section(
    profile: CompanyProfile,
    recommendation: Recommendation,
    trace: RecommendationTrace,
    rule_snapshot: RuleSnapshot,
    catalog_snapshot: CatalogSnapshot,
    calculation_snapshot: CalculationSnapshot,
    version_stamp: ReportVersionStamp,
    status: ReportStatus,
) -> list[str]:
    lines = [
        f"- 报告状态：{_enum(status)}",
        f"- 报告 schema：{version_stamp.contracts[-1].schema_id}@{version_stamp.contracts[-1].schema_version}",
        f"- 输入 schema 版本：{profile.schema_version}",
        f"- 输入快照：{recommendation.references.input_snapshot_id}",
        f"- 规则快照：{rule_snapshot.snapshot_id}；规则集：{rule_snapshot.rule_set_id}@{rule_snapshot.rule_set_version}",
        f"- 规则快照摘要：{rule_snapshot.content_sha256}",
        f"- 目录快照：{catalog_snapshot.snapshot_id}；版本：{catalog_snapshot.catalog_version}",
        f"- 目录快照摘要：{catalog_snapshot.content_sha256}",
        f"- 计算快照：{calculation_snapshot.snapshot_id}；公式：{calculation_snapshot.formula_id}@{calculation_snapshot.formula_version}",
        "- 输出契约：",
    ]
    for contract in version_stamp.contracts:
        lines.append(
            f"  - {contract.contract}：{contract.schema_id}@{contract.schema_version}"
        )
    lines.append(f"- 模型目录版本：{fmt(trace.catalog_versions)}")
    lines.append(f"- 架构版本：{fmt(trace.architecture_versions)}")
    lines.append(f"- 规则版本：{fmt(trace.rule_versions)}")
    if version_stamp.formula_versions:
        lines.append("- 公式版本：")
        lines.append(
            "  - " + fmt([f"{ref.formula_id}@{ref.formula_version}" for ref in version_stamp.formula_versions])
        )
    else:
        lines.append("- 公式版本：无生成方案（无成本公式引用）")
    lines.append(
        f"- 质量门槛版本：{version_stamp.quality_gate_id}@{version_stamp.quality_gate_version}"
    )
    lines.append(f"- 来源版本：{fmt(profile.source_versions.model_dump(mode='json'))}")
    return lines


def _input_tristate_section(
    confirmations: Sequence[ConfirmationItem],
    unknowns: Sequence[ReportUnknown],
    recommendation: Recommendation,
) -> list[str]:
    lines = [
        "输入三态：known（已知）/ unknown（未知）/ not_provided（未提供）。"
        "unknown 与未提供字段不按 0、false 或默认值处理。",
    ]
    if unknowns:
        lines.append("unknown 字段：")
        for item in unknowns:
            lines.append(
                f"- {item.field_path}：unknown；需确认={fmt(item.requires_confirmation)}；影响：{item.impact}"
            )
    else:
        lines.append("未知字段：输入快照中没有显式 unknown 字段（未提供的字段见输入快照原文）。")
    if confirmations:
        lines.append("待确认事项：")
        for item in confirmations:
            lines.append(
                f"- [{item.code}] {item.message}；字段={fmt(item.field_paths)}；状态={_enum(item.status)}；"
                f"建议={fmt(item.suggestion)}"
            )
    else:
        lines.append("待确认事项：无。")
    if recommendation.required_confirmations:
        lines.append(
            f"（推荐结论共携带 {len(recommendation.required_confirmations)} 项待确认事项，已按 code 去重）"
        )
    return lines


def _cost_basis_section(
    recommendation: Recommendation,
    trace: RecommendationTrace,
    catalog_snapshot: CatalogSnapshot,
    calculation_snapshot: CalculationSnapshot,
    minimum_plan: GeneratedSolution | None,
    test_only: bool,
) -> list[str]:
    lines = [
        f"- 价格快照：{calculation_snapshot.price_snapshot_id}",
        f"- 成本快照：{calculation_snapshot.snapshot_id}",
        f"- 公式：{calculation_snapshot.formula_id}@{calculation_snapshot.formula_version}",
        f"- 目录快照：{catalog_snapshot.snapshot_id}（{catalog_snapshot.catalog_version}）",
        f"- 目录内容摘要：{catalog_snapshot.content_sha256}",
        f"- 成本单位：{calculation_snapshot.unit}",
        "- 价格只来自保存的目录/价格快照；未命中价格或不确定的数值保持 unknown，不伪造价格、不按 0 计。",
    ]
    if test_only:
        lines.append("- 注意：本报告所用目录/价格为测试专用夹具（test-only）数据，不代表任何真实供应商报价。")
    if minimum_plan is not None:
        cost = minimum_plan.cost_estimate
        lines.append(f"- 最小可行档成本口径：{_cost_status_text(cost)}")
        lines.append(f"- 币种：{cost.currency.code}；区域：{cost.region}；税费口径：{cost.tax_basis}")
        if cost.excluded_categories:
            lines.append(
                f"- 未计入类别：{fmt([_enum(item) for item in cost.excluded_categories])}"
            )
        lines.append("- 成本明细与公式：")
        lines.extend(f"  {line}" for line in format_cost_summary(cost))
        if cost.exchange_rate is not None:
            lines.append("- 跨币种换算过程已保存在 calculation_snapshot.parameters 与成本明细中。")
    else:
        lines.append("- 没有生成方案，因此没有成本价格引用。")
    generated = [
        tier_result
        for tier_result in recommendation.tiers
        if tier_result.status is TierGenerationStatus.GENERATED
        and tier_result.solution is not None
    ]
    if generated:
        lines.append("### 各生成方案预算判定")
        for tier_result in generated:
            solution = tier_result.solution
            assert solution is not None
            lines.append(
                f"- {_enum(tier_result.tier)} 档（{solution.architecture_template_id}）："
            )
            lines.extend(
                f"  {line}"
                for line in format_budget_assessments(solution.cost_estimate)
            )
    else:
        lines.append("- 没有生成方案，因此没有预算判定记录（不以 0 或“已满足”代替）。")
    lines.append(f"- 候选成本证据：{len(trace.candidates)} 个候选")
    return lines


def _estimate_status_section(
    recommendation: Recommendation,
    trace: RecommendationTrace,
    calculation_snapshot: CalculationSnapshot,
    status: ReportStatus,
) -> list[str]:
    first_solution = next(
        (
            tier.solution
            for tier in recommendation.tiers
            if tier.status is TierGenerationStatus.GENERATED and tier.solution is not None
        ),
        None,
    )
    cost = first_solution.cost_estimate if first_solution is not None else None
    lines = [
        "估算与实测标识：",
        "- 估算（estimate）：确定性公式/价格快照推导的区间或点值，本报告的成本与容量数字均属估算或未知。",
        "- 样本实测（sample measured）：仅当输入来自实际样本统计并明确标注为样本外推时使用该措辞；"
        "本报告不把样本外推写成 PoC 实测。",
        "- PoC 实测（PoC measured）：本阶段未执行任何 PoC，本报告不包含也不声称 PoC 实测结果；"
        "第 8 节步骤均为待执行计划。",
        f"- 推荐结论置信度：{_enum(recommendation.confidence)}",
        f"- 最小可行档成本状态：{_cost_status_text(cost) if cost is not None else '未提供（无生成方案）'}",
        f"- 计算快照结果状态：{_enum(calculation_snapshot.result_status)}；结果：{calculation_snapshot.result if calculation_snapshot.result is not None else MISSING_VALUE_TEXT}",
        f"- 报告状态：{_enum(status)}；trace_id：{trace.trace_id}",
    ]
    lines.append("复算方式：")
    lines.append("- 复算读取报告内保存的输入/规则/目录/计算快照与导出清单，不使用最新目录替换历史价格。")
    lines.append(
        "- 复算以固定公式重新生成推荐、成本、评分与报告关键数值，并输出机器可读的比对结果；"
        "时间戳等易变字段单独列在 ignored_fields，不参与差异掩盖。"
    )
    lines.append("- 复算失败或快照缺失会明确报错，不会静默回退到最新目录。")
    return lines


def _no_solution_section(
    recommendation: Recommendation, minimum_plan: GeneratedSolution | None, status: ReportStatus
) -> list[str]:
    if recommendation.no_solution is not None:
        no = recommendation.no_solution
        lines = [f"- 结论：{no.summary}", f"- 状态：{_enum(status)}"]
        if no.reasons:
            lines.append("- 原因：")
            for reason in no.reasons:
                rule = reason.rule
                rule_text = (
                    f"；规则 {rule.rule_id}@{rule.rule_version}" if rule is not None else ""
                )
                lines.append(f"  - [{_enum(reason.reason_code)}] {reason.message}{rule_text}")
        if no.unmet_conditions:
            lines.append("- 未满足条件：")
            lines.extend(f"  - {item}" for item in no.unmet_conditions)
        if no.unlock_conditions:
            lines.append("- 解除条件：")
            lines.extend(f"  - {item}" for item in no.unlock_conditions)
        if no.blocking_conflict_codes:
            lines.append(f"- 阻塞性硬冲突：{fmt(no.blocking_conflict_codes)}")
        if no.missing_information:
            lines.append("- 需补充信息：")
            lines.extend(f"  - {_issue_text(issue)}" for issue in no.missing_information)
        lines.append(
            "- 硬约束不可被成本或偏好抵消；在解除条件满足前不生成方案，也不以低质量方案冒充可行方案。"
        )
        return lines
    lines = [
        "- 当前存在可用方案，无“无合适方案”结论。",
        f"- 报告状态：{_enum(status)}；最小可行档：{_enum(recommendation.tiers[0].tier) if minimum_plan is not None else '无'}",
    ]
    if minimum_plan is not None:
        lines.append("- 已生成方案的待确认事项与未知字段仍需在 PoC 前确认；若确认结果与假设不符，应重新生成推荐与报告。")
    return lines


def build_sections(
    *,
    profile: CompanyProfile,
    recommendation: Recommendation,
    trace: RecommendationTrace,
    input_snapshot: Any,
    rule_snapshot: RuleSnapshot,
    catalog_snapshot: CatalogSnapshot,
    calculation_snapshot: CalculationSnapshot,
    version_stamp: ReportVersionStamp,
    derived_parameters: Sequence[DerivedParameter],
    poc_steps: Sequence[PocStep],
    confirmations: Sequence[ConfirmationItem],
    unknowns: Sequence[ReportUnknown],
    minimum_plan: GeneratedSolution | None,
    status: ReportStatus,
    test_only: bool,
) -> dict[SectionCode, tuple[str, list[str]]]:
    """Build the 13 report section bodies with short key points."""
    del input_snapshot

    derived_lines = [
        "- 以下参数均由保存的公式与输入推导，unknown 不按 0 计："
    ]
    if derived_parameters:
        for parameter in derived_parameters:
            value = (
                str(parameter.value)
                if parameter.value_status is ValueStatus.KNOWN and parameter.value is not None
                else MISSING_VALUE_TEXT
            )
            derived_lines.append(
                f"- {parameter.name}：{value} {parameter.unit}；状态={_enum(parameter.value_status)}；"
                f"依据={parameter.basis}；公式={fmt(parameter.formula)}"
            )
    else:
        derived_lines.append("- 无保存的推导参数（如工作量估算缺失则保持 unknown，不补默认值）。")
    derived_lines.extend(_workload_section_from_snapshot(catalog_snapshot))

    tier_lines = _tier_lines(recommendation, trace)
    tier_lines.extend([""] + ["### 三档排序依据与软评分"] + _tier_sorting_basis(trace) + _soft_score_lines(recommendation))
    diff_lines = ["### 档位差异"]
    generated_solutions = [
        (tier_result.tier, tier_result.solution)
        for tier_result in recommendation.tiers
        if tier_result.solution is not None
    ]
    if len(generated_solutions) >= 2:
        base_tier, base = generated_solutions[0]
        for other_tier, other in generated_solutions[1:]:
            diff_lines.append(
                f"- {_enum(base_tier)} vs {_enum(other_tier)}：模板 {base.architecture_template_id} vs "
                f"{other.architecture_template_id}；月度成本 {money_text(base.cost_estimate.monthly.amount)} vs "
                f"{money_text(other.cost_estimate.monthly.amount)}；组件数 {len(base.components)} vs {len(other.components)}"
            )
    else:
        diff_lines.append("- 生成方案不足 2 个，无法比较档位差异；未生成档位的原因与解除条件见上文。")

    excluded_lines = _excluded_section(recommendation, trace)
    version_lines = _versions_section(
        profile,
        recommendation,
        trace,
        rule_snapshot,
        catalog_snapshot,
        calculation_snapshot,
        version_stamp,
        status,
    )

    bodies: dict[SectionCode, tuple[str, list[str]]] = {
        SectionCode.ENTERPRISE_REQUIREMENTS_SUMMARY: (
            "\n".join(_profile_summary(profile)),
            [
                f"项目：{profile.project.project_name}",
                "需求、文档画像、负载、安全与预算偏好均来自输入快照原文。",
                "unknown 字段不按 0 处理。",
            ],
        ),
        SectionCode.DERIVED_TECHNICAL_PARAMETERS: (
            "\n".join(derived_lines),
            [
                f"推导参数数量：{len(derived_parameters)}",
                "区间估算拆分为下限/上限，unknown 保持 unknown。",
            ],
        ),
        SectionCode.TIER_RECOMMENDATIONS_AND_DIFFERENCES: (
            "\n".join(tier_lines + [""] + diff_lines),
            [
                f"最小可行档：{_enum(recommendation.tiers[0].tier) if minimum_plan is not None else '无'}",
                "三档分别为经济型、均衡型、高质量型（按生成状态如实列出）。",
            ],
        ),
        SectionCode.COMPONENTS_RESOURCES_AND_COSTS: (
            "\n".join(_components_cost_section(recommendation, minimum_plan)),
            ["组件、资源估算与成本明细逐档列出。"],
        ),
        SectionCode.EXCLUDED_OPTIONS_AND_REASONS: (
            "\n".join(excluded_lines),
            [f"排除项数量：{len(recommendation.excluded_options)}"],
        ),
        SectionCode.ASSUMPTIONS_AND_RISKS: (
            "\n".join(_risks_section(recommendation)),
            [f"风险数量：{len(recommendation.risks)}"],
        ),
        SectionCode.MISSING_INFORMATION: (
            "\n".join(_missing_section(recommendation)),
            [f"缺失信息数量：{len(recommendation.missing_information)}"],
        ),
        SectionCode.POC_VALIDATION_STEPS: (
            "\n".join(_poc_section(poc_steps)),
            ["PoC 步骤均为待执行计划，不代表已完成实测。"],
        ),
        SectionCode.VERSIONS: (
            "\n".join(version_lines),
            ["输入/规则/目录/模型/硬件/价格/公式/报告版本均已登记。"],
        ),
        SectionCode.INPUT_TRISTATE_AND_CONFIRMATIONS: (
            "\n".join(_input_tristate_section(confirmations, unknowns, recommendation)),
            [f"待确认事项：{len(confirmations)} 项；unknown 字段：{len(unknowns)} 项。"],
        ),
        SectionCode.COST_BASIS_AND_PRICE_SNAPSHOT: (
            "\n".join(
                _cost_basis_section(
                    recommendation,
                    trace,
                    catalog_snapshot,
                    calculation_snapshot,
                    minimum_plan,
                    test_only,
                )
            ),
            ["价格只来自保存的快照；unknown 不按 0 计。"],
        ),
        SectionCode.ESTIMATE_STATUS_CONFIDENCE_AND_RECALCULATION: (
            "\n".join(_estimate_status_section(recommendation, trace, calculation_snapshot, status)),
            ["明确区分估算、样本实测与 PoC 实测；本阶段未执行 PoC。"],
        ),
        SectionCode.NO_SOLUTION_CONCLUSION_AND_UNLOCK_CONDITIONS: (
            "\n".join(_no_solution_section(recommendation, minimum_plan, status)),
            ["无合适方案时给出解除条件；硬约束不可抵消。"],
        ),
    }
    return bodies


def _workload_section_from_snapshot(catalog_snapshot: CatalogSnapshot) -> list[str]:
    """Render the pinned workload snapshot stored inside catalog content."""
    content = catalog_snapshot.content or {}
    workload_data = content.get("workload")
    if not isinstance(workload_data, Mapping):
        return []
    try:
        workload = WorkloadProfileResult.model_validate(workload_data)
    except Exception:
        return ["- 目录快照中的工作量快照无法解析；相关数值保持 unknown。"]
    return ["### 工作量估算快照明细"] + _workload_section(workload)
