"""Report export helpers: canonical JSON, escaped standalone HTML, manifests.

The JSON export is the plain ``Report`` document itself (no envelope).  The
HTML export is a single self-contained document; every dynamic value (user
input, catalog text, error messages, "other" free text) passes through
``html.escape`` and no script is emitted.  The manifest is a separate sidecar
record and is never embedded into the exported file.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from typing import Any

from app.schemas.common import ValueStatus, canonical_json_digest
from app.schemas.recommendation import TierGenerationStatus
from app.schemas.report import Report, ReportStatus
from app.schemas.report_export import (
    EXTENSION_BY_FORMAT,
    MEDIA_TYPE_BY_FORMAT,
    ExportFormat,
    ReportExportManifest,
)
from app.schemas.scoring import SCORING_FORMULA_VERSION, WEIGHT_SCHEME_VERSION
from app.services.report_engine import is_test_only_catalog_content
from app.services.report_engine_helpers import MISSING_VALUE_TEXT, money_text

__all__ = [
    "ExportedArtifact",
    "build_export_artifact",
    "build_exports",
    "export_report_html",
    "export_report_json",
    "report_canonical_json",
    "report_digest",
    "safe_export_filename",
]

_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")
_STATUS_LABELS = {
    "complete": "完整（三档方案均已生成）",
    "partial_with_rationale": "部分（1–2 档生成并附原因）",
    "no_solution": "无合适方案",
    "blocked_by_hard_conflict": "被硬冲突阻塞",
}
_FORMAT_TITLES = {"json": "JSON 报告", "html": "HTML 报告"}
_METRIC_SOURCE_LABELS = {
    "estimate": "估算（estimate）",
    "document_sample": "阶段 5 文档样本（document_sample）",
    "poc_measured": "阶段 7 PoC 实测（poc_measured）",
}


@dataclass(frozen=True)
class ExportedArtifact:
    """One rendered export plus its sidecar manifest."""

    format: str
    media_type: str
    filename: str
    content: bytes
    manifest: ReportExportManifest


def _e(value: Any) -> str:
    """Escape any dynamic value for HTML text or attribute context."""
    if value is None:
        return html.escape(MISSING_VALUE_TEXT, quote=True)
    if isinstance(value, bool):
        return "是" if value else "否"
    return html.escape(str(value), quote=True)


def report_canonical_json(report: Report) -> bytes:
    """Serialize the report as canonical UTF-8 JSON bytes."""
    payload = report.model_dump(mode="json")
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return text.encode("utf-8")


def report_digest(report: Report) -> str:
    """Canonical digest of the Report JSON document."""
    return canonical_json_digest(report.model_dump(mode="json"))


def safe_export_filename(report: Report, fmt: str) -> str:
    """Return a plain basename ending with the format's extension."""
    if fmt not in EXTENSION_BY_FORMAT:
        raise ValueError(f"unsupported export format: {fmt}")
    extension = EXTENSION_BY_FORMAT[fmt]
    stem = _SAFE_NAME.sub("_", report.id)
    stem = stem.strip("._") or "report"
    stem = stem[:180]
    return f"{stem}{extension}"


def export_report_json(report: Report) -> bytes:
    """Export the report as plain JSON that re-validates against the schema."""
    data = report_canonical_json(report)
    # Defensive self-check: an export that does not validate must never leave
    # the service boundary.
    Report.model_validate_json(data)
    return data


def _json_block(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, default=str)
    return f'<pre class="json">{_e(text)}</pre>'


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{_e(item)}</th>" for item in headers)
    if not rows:
        body = f'<tr><td colspan="{len(headers)}">无</td></tr>'
    else:
        body = "".join(
            "<tr>" + "".join(f"<td>{cell if isinstance(cell, _Raw) else _e(cell)}</td>" for cell in row) + "</tr>"
            for row in rows
        )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


class _Raw(str):
    """Marker for HTML snippets assembled only from escaped fragments."""


def _cost_brief(report: Report) -> str:
    cost = report.cost_summary
    if cost is None:
        return "无生成方案，无成本估算"
    return "；".join(
        [
            f"状态：{cost.status.value}",
            f"一次性：{money_text(cost.one_time.amount)}",
            f"月度：{money_text(cost.monthly.amount)}",
            f"年度：{money_text(cost.annual)}",
            f"币种：{cost.currency.code}",
        ]
    )


def _tiers_html(report: Report) -> str:
    rows: list[str] = []
    for tier in report.tiers:
        status = (
            "已生成"
            if tier.status is TierGenerationStatus.GENERATED and tier.solution is not None
            else "未生成"
        )
        parts = [
            f'<section class="card tier" data-tier="{_e(tier.tier.value)}">',
            f"<h3>{_e(tier.tier.value)}：{_e(status)}</h3>",
        ]
        if tier.solution is not None:
            solution = tier.solution
            parts.append(
                f"<p><strong>架构模板：</strong>{_e(solution.architecture_template_id)}"
                f"@{_e(solution.architecture_template_version)}</p>"
            )
            parts.append(f"<p><strong>摘要：</strong>{_e(solution.summary)}</p>")
            parts.append(f"<p><strong>成本：</strong>{_e(_cost_brief_for_cost(solution.cost_estimate))}</p>")
            parts.append(
                f"<p><strong>数据状态：</strong>估算/未知数据，未执行 PoC 实测</p>"
            )
            if solution.rationale:
                parts.append(
                    "<ul>"
                    + "".join(f"<li>{_e(item)}</li>" for item in solution.rationale)
                    + "</ul>"
                )
        else:
            parts.append(
                f"<p><strong>未生成原因：</strong>{_e(tier.not_generated_reason or '未提供')}</p>"
            )
            if tier.unlock_conditions:
                parts.append(
                    "<p><strong>解除条件：</strong></p><ul>"
                    + "".join(f"<li>{_e(item)}</li>" for item in tier.unlock_conditions)
                    + "</ul>"
                )
        parts.append("</section>")
        rows.append("".join(parts))
    return '<div class="tiers">' + "".join(rows) + "</div>"


def _cost_brief_for_cost(cost: Any) -> str:
    return "；".join(
        [
            f"状态：{cost.status.value}",
            f"一次性：{money_text(cost.one_time.amount)}",
            f"月度：{money_text(cost.monthly.amount)}",
            f"年度：{money_text(cost.annual)}",
            f"币种：{cost.currency.code}",
        ]
    )


def _sections_html(report: Report) -> str:
    parts: list[str] = []
    for section in sorted(report.sections, key=lambda item: item.display_order):
        key_points = ""
        if section.key_points:
            key_points = (
                '<ul class="points">'
                + "".join(f"<li>{_e(point)}</li>" for point in section.key_points)
                + "</ul>"
            )
        parts.append(
            f'<section class="report-section" id="section-{_e(section.section_code.value)}">'
            f'<h2>{_e(section.display_order)}. {_e(section.title)}</h2>'
            f"{key_points}"
            f'<pre class="md">{_e(section.content_markdown)}</pre>'
            "</section>"
        )
    return "".join(parts)


def _versions_html(report: Report) -> str:
    stamp = report.version_stamp
    contracts = "<br>".join(
        f"{_e(item.contract)}：{_e(item.schema_id)}@{_e(item.schema_version)}"
        for item in stamp.contracts
    )
    formulas = "<br>".join(
        f"{_e(item.formula_id)}@{_e(item.formula_version)}"
        for item in stamp.formula_versions
    ) or "无"
    rows = [
        ["报告 ID", report.id],
        ["推荐 ID", report.recommendation_id],
        ["trace_id", report.trace_id],
        ["报告状态", _STATUS_LABELS.get(report.status.value, report.status.value)],
        ["生成时间（UTC）", report.created_at.isoformat()],
        ["置信度", report.confidence.value],
        ["规则集", f"{stamp.rule_set_id}@{stamp.rule_set_version}"],
        ["目录快照", stamp.catalog_snapshot_id],
        ["质量门槛", f"{stamp.quality_gate_id}@{stamp.quality_gate_version}"],
        ["输出契约", _Raw(contracts)],
        ["公式版本", _Raw(formulas)],
        ["来源版本", _Raw(_e(json.dumps(report.source_versions.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)))],
        ["输入快照", report.input_snapshot.snapshot_id],
        ["规则快照", report.rule_snapshot.snapshot_id],
        ["目录快照 ID", report.catalog_snapshot.snapshot_id],
        ["计算快照", report.calculation_snapshot.snapshot_id],
    ]
    return _table(["项目", "值"], rows)


def _tiers_table_html(report: Report) -> str:
    rows: list[list[Any]] = []
    for tier in report.tiers:
        solution = tier.solution
        rows.append(
            [
                tier.tier.value,
                "已生成" if solution is not None else "未生成",
                solution.architecture_template_id if solution is not None else "—",
                solution.cost_estimate.status.value if solution is not None else "—",
                money_text(solution.cost_estimate.one_time.amount) if solution is not None else "—",
                money_text(solution.cost_estimate.monthly.amount) if solution is not None else "—",
                (tier.not_generated_reason or "—") if solution is None else "—",
            ]
        )
    return _table(["档位", "状态", "架构模板", "成本状态", "一次性", "月度", "未生成原因"], rows)


def _params_html(report: Report) -> str:
    rows = [
        [
            param.name,
            (
                str(param.value)
                if param.value_status is ValueStatus.KNOWN and param.value is not None
                else MISSING_VALUE_TEXT
            ),
            param.unit,
            param.value_status.value,
            param.basis,
            param.formula or "—",
        ]
        for param in report.derived_parameters
    ]
    return _table(["参数", "值", "单位", "状态", "依据", "公式"], rows)


def _poc_html(report: Report) -> str:
    if not report.poc_validation_steps:
        return "<p>没有可执行的 PoC 步骤（当前没有生成的方案）。</p>"
    rows = [
        [
            str(step.step_no),
            step.title,
            step.goal,
            step.method,
            step.pass_criteria,
            "、".join(step.data_needed),
        ]
        for step in report.poc_validation_steps
    ]
    return _table(["步骤", "标题", "目标", "方法", "通过标准", "所需数据"], rows)


def _confirmations_html(report: Report) -> str:
    rows = [
        [
            item.code,
            item.message,
            "、".join(item.field_paths),
            item.status.value,
            item.suggestion or "—",
        ]
        for item in report.confirmations
    ]
    return _table(["代码", "事项", "字段", "状态", "建议"], rows)


def _unknowns_html(report: Report) -> str:
    rows = [
        [
            item.field_path,
            item.value,
            item.message,
            item.impact,
            "是" if item.requires_confirmation else "否",
        ]
        for item in report.unknowns
    ]
    return _table(["字段", "值", "说明", "影响", "需确认"], rows)


def _excluded_html(report: Report) -> str:
    rows = []
    for option in report.excluded_options:
        candidate = option.candidate
        template = getattr(candidate, "architecture_template_id", None) or getattr(
            candidate, "template_id", None
        )
        rows.append(
            [
                template or "—",
                option.reason_code.value,
                option.message,
                f"{option.rule_id}@{option.rule_version}",
                "、".join(option.field_paths),
                "、".join(item.value for item in option.tier_scope),
            ]
        )
    return _table(["候选模板", "原因代码", "说明", "规则", "字段", "适用档位"], rows)


def _risks_html(report: Report) -> str:
    rows = [
        [
            risk.risk_code.value,
            risk.summary,
            risk.severity.value,
            risk.description,
            risk.impact,
            risk.mitigation,
        ]
        for risk in report.risks
    ]
    return _table(["风险代码", "摘要", "严重度", "描述", "影响", "缓解"], rows)


def _soft_scores_html(report: Report) -> str:
    rows: list[list[Any]] = []
    for score in report.soft_scores:
        dims = "；".join(
            f"{dim.dimension.value}="
            + (f"{dim.score:g}" if dim.score is not None else "unknown")
            + f"（权重 {dim.weight:g}，{dim.value_status.value}）"
            for dim in score.dimensions
        )
        rows.append(
            [
                score.subject_type,
                score.subject_id,
                (f"{score.weighted_score:g}" if score.weighted_score is not None else "unknown"),
                score.value_status.value,
                score.confidence.value,
                dims,
                score.tie_break_key or "—",
            ]
        )
    return _table(["对象类型", "对象", "加权分", "状态", "置信度", "维度", "tie-break"], rows)


def _snapshots_html(report: Report) -> str:
    snapshots = {
        "输入快照": report.input_snapshot.model_dump(mode="json"),
        "规则快照": report.rule_snapshot.model_dump(mode="json"),
        "目录快照": report.catalog_snapshot.model_dump(mode="json"),
        "计算快照": report.calculation_snapshot.model_dump(mode="json"),
        "复算信息": report.recalculation.model_dump(mode="json") if report.recalculation else None,
        "追溯信息": report.traceability.model_dump(mode="json"),
        "显示设置": report.display.model_dump(mode="json"),
    }
    if report.provenance is not None:
        snapshots["阶段 7 PoC 校准来源快照"] = report.provenance.model_dump(mode="json")
    parts: list[str] = []
    for title, payload in snapshots.items():
        parts.append(
            f"<details><summary>{_e(title)}</summary>{_json_block(payload)}</details>"
        )
    return "".join(parts)


def _estimate_text(value: Any) -> str:
    if value is None:
        return "无"
    if value.value_status is ValueStatus.UNKNOWN or value.value_status == "unknown":
        return f"未知（unknown，单位 {value.unit}）"
    if value.upper is None or value.upper == value.lower:
        text = f"{value.lower} {value.unit}"
    else:
        text = f"{value.lower}–{value.upper} {value.unit}"
    if getattr(value, "currency", None) is not None:
        currency = value.currency
        code = getattr(currency, "code", currency)
        text = f"{text} {code}"
    return text


def _measured_text(value: Any) -> str:
    if value is None:
        return "无"
    if value.value_status is ValueStatus.UNKNOWN or value.value_status == "unknown":
        return f"未知（unknown，单位 {value.unit}）"
    return f"{value.value} {value.unit}"


def _provenance_html(report: Report) -> str:
    provenance = report.provenance
    if provenance is None:
        return ""
    impact = provenance.ranking_impact
    parts: list[str] = [
        '<section id="poc-provenance"><h2>阶段 7 PoC 实测来源与校准追溯</h2>',
        "<p><strong>数据来源区分：</strong>估算（estimate）、阶段 5 文档样本（document_sample）、"
        "阶段 7 PoC 实测（poc_measured）。只有通过判定并经显式映射校准的合格真实实测才标记为"
        " poc_measured；simulated 模拟结果与未通过判定的结果均未用于校准。</p>",
    ]
    parts.append(
        _table(
            ["追溯项", "值"],
            [
                ["校准版本 ID", provenance.calibration_version_id],
                ["校准记录 ID", "、".join(provenance.calibration_ids) or "无"],
                ["映射 ID", f"{provenance.mapping_id}@{provenance.mapping_version}"],
                ["基准报告 ID", provenance.baseline_report_id],
                ["基准推荐 ID", provenance.baseline_recommendation_id],
                ["目标模板 ID", provenance.target_template_id or "无"],
                ["基准 run_id", "、".join(provenance.run_ids)],
                ["基准 trace_id", "、".join(provenance.benchmark_trace_ids)],
            ],
        )
    )
    metric_rows: list[list[Any]] = []
    for entry in provenance.metric_changes:
        metric_name = entry.benchmark_metric or "无"
        if entry.aggregate_statistic:
            metric_name = f"{metric_name}（{entry.aggregate_statistic}）"
        metric_rows.append(
            [
                entry.estimate_field,
                metric_name,
                f"{_METRIC_SOURCE_LABELS.get(entry.source_before.value, entry.source_before.value)} → "
                f"{_METRIC_SOURCE_LABELS.get(entry.source_after.value, entry.source_after.value)}",
                f"{_estimate_text(entry.baseline_estimate)}（原）",
                f"{_measured_text(entry.measured)}（PoC 实测）",
                f"{_estimate_text(entry.calibrated_estimate)}（校准后）"
                if entry.applied
                else "未替换（保留原估算）",
                "已应用" if entry.applied else "未应用",
                entry.rejection_reason or "无",
                entry.calibration_id or "无",
                f"{entry.run_id} / {entry.trace_id}",
            ]
        )
    parts.append("<h3>指标来源与校准前后值</h3>")
    parts.append(
        _table(
            [
                "估算字段",
                "基准指标（统计量）",
                "来源变化",
                "校准前估算（estimate）",
                "阶段 7 PoC 实测（poc_measured）",
                "校准后估算",
                "是否应用",
                "未应用原因",
                "校准记录 ID",
                "run_id / trace_id",
            ],
            metric_rows,
        )
    )
    tier_rows = [
        [
            tier_name,
            impact.baseline_tier_templates.get(tier_name) or "无",
            impact.calibrated_tier_templates.get(tier_name) or "无",
            impact.baseline_tier_statuses.get(tier_name) or "无",
            impact.calibrated_tier_statuses.get(tier_name) or "无",
        ]
        for tier_name in ("economic", "balanced", "high_quality")
    ]
    parts.append("<h3>校准是否影响推荐排序</h3>")
    parts.append(
        _table(
            ["排名影响项", "值"],
            [
                ["是否影响推荐排序/分档", "是" if impact.affects_ranking else "否"],
                ["说明", impact.summary],
                [
                    "报告状态（校准前 → 校准后）",
                    f"{impact.baseline_status or '无'} → {impact.calibrated_status or '无'}",
                ],
                [
                    "最小可行档（校准前 → 校准后）",
                    f"{impact.baseline_minimum_viable_tier or '无'} → "
                    f"{impact.calibrated_minimum_viable_tier or '无'}",
                ],
                ["变化字段", "、".join(impact.changed_fields) or "无"],
            ],
        )
    )
    parts.append(
        _table(
            ["档位", "校准前模板", "校准后模板", "校准前状态", "校准后状态"],
            tier_rows,
        )
    )
    parts.append("</section>")
    return "".join(parts)


def _no_solution_html(report: Report) -> str:
    if report.no_solution is None:
        return "<p>当前存在可用方案，无“无合适方案”结论。</p>"
    no = report.no_solution
    parts = [f"<p><strong>结论：</strong>{_e(no.summary)}</p>"]
    if no.unlock_conditions:
        parts.append(
            "<p><strong>解除条件：</strong></p><ul>"
            + "".join(f"<li>{_e(item)}</li>" for item in no.unlock_conditions)
            + "</ul>"
        )
    if no.blocking_conflict_codes:
        parts.append(
            "<p><strong>阻塞性硬冲突：</strong>"
            + _e("、".join(no.blocking_conflict_codes))
            + "</p>"
        )
    return "".join(parts)


def export_report_html(report: Report) -> bytes:
    """Render a fully escaped, standalone HTML report document."""
    test_only = is_test_only_catalog_content(report.catalog_snapshot.content)
    status_label = _STATUS_LABELS.get(report.status.value, report.status.value)
    title = report.title
    stale_note = (
        '<p class="stale">提示：该导出文件对应生成时的输入与快照版本；若之后输入已更新，'
        "此文件不会冒充最新版本，请以服务端当前状态与下载响应头为准。</p>"
    )
    test_only_note = (
        '<p class="warning">注意：本报告所用目录/价格为测试专用夹具（test-only）数据，'
        "不代表真实供应商报价。</p>"
        if test_only
        else ""
    )
    if report.provenance is None:
        data_nature_html = (
            '<p class="badge">数据性质：估算（estimate）/ 未知（unknown）标识；本阶段未执行 PoC 实测，不含 PoC 实测结果。</p>\n'
            '  <p class="badge">数据性质说明：① 估算（estimate）——由确定性规则与成本公式计算；② 样本实测（sample measured）——仅指阶段 4 提供的文档/负载样本统计（如报告含此类数据会注明来源），不等同于生产实测；③ PoC 实测（PoC measured）——本阶段未执行，本报告不含任何 PoC 实测结果。</p>'
        )
    else:
        applied_count = len(report.provenance.calibration_ids)
        data_nature_html = (
            f'<p class="badge">数据性质：估算（estimate）/ 阶段 5 文档样本（document_sample）/ 阶段 7 PoC 实测（poc_measured）三类来源分别标注；本报告仅将 {applied_count} 项合格真实实测用于校准，未使用任何 simulated 模拟结果。</p>\n'
            '  <p class="badge">数据性质说明：① 估算（estimate）——由确定性规则与成本公式计算；② 阶段 5 文档样本（document_sample）——阶段 5 文档/负载分析样本统计，不等同于生产实测；③ 阶段 7 PoC 实测（poc_measured）——仅指通过判定且经显式映射校准的合格真实实测，校准前后变化及是否影响推荐排序见“阶段 7 PoC 实测来源与校准追溯”一节。</p>'
        )
    body = f"""<header>
  <h1>{_e(title)}</h1>
  <p class="meta">报告 ID：{_e(report.id)} · trace_id：{_e(report.trace_id)} · 推荐 ID：{_e(report.recommendation_id)}</p>
  <p class="meta">生成时间（UTC）：{_e(report.created_at.isoformat())} · 置信度：{_e(report.confidence.value)} · 状态：{_e(status_label)}</p>
  {data_nature_html}
  {stale_note}
  {test_only_note}
</header>
<main>
<section class="summary">
  <h2>结论摘要</h2>
  <p><strong>最小可行档：</strong>{_e(report.minimum_viable_tier.value if report.minimum_viable_tier is not None else '无')}</p>
  <p><strong>最小方案模板：</strong>{_e(report.minimum_plan.architecture_template_id if report.minimum_plan is not None else '无')}</p>
  <p><strong>成本摘要：</strong>{_e(_cost_brief(report))}</p>
  <p><strong>最小方案质量门槛：</strong>{_e(report.minimum_plan.quality_gate.gate_id + "@" + report.minimum_plan.quality_gate.gate_version if report.minimum_plan is not None else "不适用")}</p>
</section>
{_tiers_html(report)}
<section class="report-sections">
{_sections_html(report)}
</section>
<section id="tiers-table"><h2>三档方案一览</h2>{_tiers_table_html(report)}</section>
<section id="derived-parameters"><h2>系统推导参数</h2>{_params_html(report)}</section>
<section id="poc-steps"><h2>PoC 验证步骤（待执行计划）</h2>{_poc_html(report)}</section>
<section id="confirmations"><h2>待确认事项</h2>{_confirmations_html(report)}</section>
<section id="unknowns"><h2>未知字段</h2>{_unknowns_html(report)}</section>
<section id="soft-scores"><h2>偏好软评分</h2>{_soft_scores_html(report)}</section>
<section id="excluded"><h2>排除项与规则原因</h2>{_excluded_html(report)}</section>
<section id="risks"><h2>风险</h2>{_risks_html(report)}</section>
<section id="no-solution"><h2>无解结论与解除条件</h2>{_no_solution_html(report)}</section>
<section id="versions"><h2>版本与追溯</h2>{_versions_html(report)}</section>
{_provenance_html(report)}
<section id="snapshots"><h2>保存的快照</h2>{_snapshots_html(report)}</section>
</main>
<footer>
  <p>本报告为确定性估算与可追溯快照的呈现，不构成合规认证、供应商报价承诺或上线保证；未知项需确认，PoC 实测需另行执行并回填。</p>
  <p>显示设置：{_e(json.dumps(report.display.model_dump(mode="json"), ensure_ascii=False, sort_keys=True))}；缺失值标记：{_e(MISSING_VALUE_TEXT)}。</p>
</footer>"""

    document = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="report-id" content="{_e(report.id)}">
<meta name="trace-id" content="{_e(report.trace_id)}">
<title>{_e(title)}</title>
<style>
:root {{ color-scheme: light; }}
body {{ margin: 0; padding: 24px; font-family: "Segoe UI", "Microsoft YaHei", sans-serif; line-height: 1.6; color: #1f2933; background: #f7f8fa; }}
header, main, footer {{ max-width: 1080px; margin: 0 auto; }}
header {{ background: #fff; border: 1px solid #d9dee5; border-radius: 8px; padding: 20px; }}
h1 {{ font-size: 24px; margin: 0 0 8px; }}
h2 {{ font-size: 18px; margin: 24px 0 8px; border-left: 4px solid #3b6ea5; padding-left: 8px; }}
h3 {{ font-size: 16px; margin: 12px 0 6px; }}
.meta {{ color: #52606d; margin: 4px 0; word-break: break-word; }}
.badge {{ background: #eef3f8; border-radius: 4px; padding: 8px; }}
.stale {{ background: #fff4e5; padding: 8px; border-radius: 4px; }}
.warning {{ background: #fdecea; padding: 8px; border-radius: 4px; }}
section {{ background: #fff; border: 1px solid #e4e7eb; border-radius: 8px; padding: 16px; margin-top: 16px; }}
pre {{ white-space: pre-wrap; word-break: break-word; font-family: inherit; margin: 8px 0; }}
pre.json {{ font-family: Consolas, monospace; font-size: 12px; background: #f5f7fa; padding: 8px; border-radius: 4px; max-height: 480px; overflow: auto; }}
table {{ width: 100%; border-collapse: collapse; table-layout: fixed; margin-top: 8px; }}
th, td {{ border: 1px solid #d9dee5; padding: 6px; text-align: left; vertical-align: top; word-break: break-word; overflow-wrap: anywhere; }}
th {{ background: #f0f4f8; }}
.tiers {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; margin-top: 16px; }}
.tier {{ margin-top: 0; }}
.points {{ margin: 4px 0 8px; padding-left: 20px; color: #52606d; }}
details {{ margin: 8px 0; }}
summary {{ cursor: pointer; font-weight: 600; }}
footer {{ color: #52606d; font-size: 12px; padding: 16px 0; }}
</style>
</head>
<body>
{body}
</body>
</html>
"""
    return document.encode("utf-8")


def _artifact_digest(content: bytes) -> str:
    import hashlib

    return "sha256:" + hashlib.sha256(content).hexdigest()


def build_export_artifact(report: Report, fmt: str) -> ExportedArtifact:
    """Render and build the sidecar manifest for one export format."""
    if fmt == ExportFormat.JSON.value:
        content = export_report_json(report)
    elif fmt == ExportFormat.HTML.value:
        content = export_report_html(report)
    else:
        raise ValueError(f"unsupported export format: {fmt}")
    artifact_digest = _artifact_digest(content)
    report_hash = report_digest(report)
    filename = safe_export_filename(report, fmt)
    export_id = "export_" + canonical_json_digest(
        {
            "report_id": report.id,
            "format": fmt,
            "report_digest": report_hash,
            "artifact_digest": artifact_digest,
        }
    ).split(":", 1)[1][:32]
    cost = report.cost_summary
    soft = list(report.soft_scores)
    provenance = report.provenance
    provenance_digest = (
        canonical_json_digest(provenance.model_dump(mode="json"))
        if provenance is not None
        else None
    )
    manifest = ReportExportManifest(
        export_id=export_id,
        report_id=report.id,
        recommendation_id=report.recommendation_id,
        trace_id=report.trace_id,
        report_schema_version=report.schema_version,
        format=ExportFormat(fmt),
        media_type=MEDIA_TYPE_BY_FORMAT[fmt],
        filename=filename,
        created_at=report.created_at,
        report_digest=report_hash,
        artifact_digest=artifact_digest,
        byte_size=len(content),
        source_versions=report.source_versions,
        cost_snapshot_id=(cost.cost_snapshot_id if cost is not None else None),
        cost_snapshot_digest=None,
        price_snapshot_id=(cost.price_snapshot_id if cost is not None else None),
        formula_refs=tuple(report.version_stamp.formula_versions),
        weight_scheme_version=WEIGHT_SCHEME_VERSION if soft else None,
        scoring_version=SCORING_FORMULA_VERSION if soft else None,
        test_only=is_test_only_catalog_content(report.catalog_snapshot.content),
        assumptions=tuple(report.assumptions[:50]),
        calibration_version_id=(
            provenance.calibration_version_id if provenance is not None else None
        ),
        calibration_ids=(
            tuple(provenance.calibration_ids) if provenance is not None else ()
        ),
        benchmark_run_ids=(
            tuple(provenance.run_ids) if provenance is not None else ()
        ),
        benchmark_trace_ids=(
            tuple(provenance.benchmark_trace_ids) if provenance is not None else ()
        ),
        calibration_snapshot_id=(
            "prov-" + provenance_digest.split(":", 1)[-1][:16]
            if provenance_digest is not None
            else None
        ),
        calibration_snapshot_digest=provenance_digest,
        affects_ranking=(
            provenance.ranking_impact.affects_ranking
            if provenance is not None
            else None
        ),
    )
    return ExportedArtifact(
        format=fmt,
        media_type=MEDIA_TYPE_BY_FORMAT[fmt],
        filename=filename,
        content=content,
        manifest=manifest,
    )


def build_exports(report: Report) -> dict[str, ExportedArtifact]:
    """Build both JSON and HTML exports for a report."""
    return {
        fmt: build_export_artifact(report, fmt)
        for fmt in (ExportFormat.JSON.value, ExportFormat.HTML.value)
    }
