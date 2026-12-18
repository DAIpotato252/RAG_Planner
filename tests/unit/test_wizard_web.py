"""Tests for the wizard form metadata, template shell and static assets.

The browser script itself is not executed here (the repository has no
JavaScript runtime); these tests lock the server-rendered contract that the
script consumes: a metadata tree covering every Appendix A control, a thin
template that only embeds JSON, and static assets that never build HTML from
strings.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

from app.web.forms import build_wizard_meta, get_form_meta

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = PROJECT_ROOT / "app" / "static" / "wizard"
TEMPLATE_PATH = PROJECT_ROOT / "app" / "templates" / "wizard.html"

EXPECTED_GROUPS = [
    "project",
    "documents",
    "workload",
    "security",
    "deployment",
    "budget_preferences",
    "sample",
]

VALID_CONTROLS = {
    "text",
    "single_select",
    "multi_select",
    "range",
    "text_list",
    "time_interval_list",
    "time_window",
    "tri_state",
    "device_group_list",
    "numeric",
    "catalog_picker",
    "quantity",
    "priority_rank",
    "file_directory_authorization",
    "readonly_summary",
    "boolean",
}
VALID_KINDS = {"scalar", "model", "model_list", "quantity"}
CONDITION_KEYS = {"path", "equals", "in", "contains", "contains_any"}

# Tri-state inputs are reserved for deterministic security/permission/audit
# fields (plus the budget hard-cap and explicit external-analysis consent).
TRI_STATE_PATHS = {
    "workload.has_access_logs",
    "security.raw_documents_egress_allowed",
    "security.retrieval_chunks_egress_allowed",
    "security.user_query_egress_allowed",
    "security.model_output_egress_allowed",
    "security.must_acl_prefilter",
    "security.must_provide_citation",
    "security.must_retain_audit",
    "security.must_human_review",
    "security.needs_realtime_business_systems",
    "budget_preferences.budget_is_hard_cap",
    "sample.external_analysis_authorized",
}


def _walk(fields: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for field in fields:
        yield field
        for child in field.get("fields") or []:
            yield from _walk([child])


def _all_fields(meta: dict[str, Any]) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    for step in meta["steps"]:
        fields.extend(_walk(step["fields"]))
    return fields


def test_meta_steps_follow_the_eight_step_contract() -> None:
    meta = build_wizard_meta()
    steps = meta["steps"]
    assert [step["step"] for step in steps] == list(range(1, 9))
    assert [step["group"] for step in steps[:7]] == EXPECTED_GROUPS
    assert steps[7]["group"] is None
    assert all(isinstance(step["title"], str) and step["title"] for step in steps)
    assert all(step["fields"] for step in steps[:7])
    assert steps[7]["fields"] == []
    assert meta["group_labels"] == {
        step["group"]: step["title"] for step in steps[:7]
    }


def test_every_descriptor_is_renderable_with_known_path_and_control() -> None:
    meta = build_wizard_meta()
    paths: list[str] = []
    for field in _all_fields(meta):
        path = field["path"]
        assert field["control"] in VALID_CONTROLS, path
        assert field["kind"] in VALID_KINDS, path
        assert isinstance(field["label"], str) and field["label"], path
        assert isinstance(field["system_managed"], bool), path
        assert field["path"].split(".", 1)[0] in EXPECTED_GROUPS, path
        paths.append(path)
        options = field.get("options")
        if options is not None:
            values = [str(option["value"]) for option in options]
            assert len(values) == len(set(values)), path
            assert all(
                isinstance(option.get("label"), str) and option["label"]
                for option in options
            ), path
            assert all(isinstance(option.get("exclusive"), bool) for option in options)
    assert len(paths) == len(set(paths)), "duplicate field paths in metadata"
    # The metadata is the single source of truth for labels used by the script.
    assert set(meta["field_index"]) >= set(paths)
    assert meta["field_index"]["project.industry"] == "所属行业"


def test_conditions_reference_existing_fields_and_are_paired() -> None:
    meta = build_wizard_meta()
    index = set(meta["field_index"])
    conditions = 0
    for field in _all_fields(meta):
        for key in ("show_when", "required_when"):
            condition = field.get(key)
            if condition is None:
                continue
            assert isinstance(condition, dict)
            assert set(condition) - CONDITION_KEYS == set(), field["path"]
            assert condition["path"] in index, (
                field["path"],
                condition["path"],
            )
            conditions += 1
        if field.get("required_when") is not None:
            assert field.get("show_when") is not None, field["path"]
    assert conditions > 0


def test_ranges_carry_normalization_unit_and_unknown_handling() -> None:
    meta = build_wizard_meta()
    ranges = [f for f in _all_fields(meta) if f["control"] == "range"]
    assert ranges
    for field in ranges:
        path = field["path"]
        assert field["supports_custom"] is True, path
        assert field["unknown_handling"] in {"value_status", "not_allowed"}, path
        allowed = field["allowed_range"]
        assert set(allowed) >= {"min", "max", "integer", "allow_zero"}, path
        assert isinstance(field["unit"], str) and field["unit"], path
        assert isinstance(field["normalization"], str) and field["normalization"], path
        assert field["presets"] is None or isinstance(field["presets"], list), path
        if field["unknown_handling"] == "value_status":
            assert field["required"] is False or field.get("required_when") is None
    by_path = {field["path"]: field for field in ranges}
    for path in (
        "documents.document_total_size",
        "documents.file_count_range",
        "workload.daily_active_users",
        "workload.acceptable_wait_time",
        "budget_preferences.one_time_budget",
        "budget_preferences.monthly_budget",
        "deployment.servers[].memory_total_gb",
    ):
        assert path in by_path, path
    assert by_path["budget_preferences.one_time_budget"]["currency_required"] is True
    assert by_path["budget_preferences.monthly_budget"]["currency_required"] is True
    assert by_path["deployment.servers[].memory_total_gb"]["unknown_handling"] == (
        "not_allowed"
    )


def test_tri_state_is_only_used_for_deterministic_flags() -> None:
    meta = build_wizard_meta()
    tri_paths = {
        field["path"] for field in _all_fields(meta) if field["control"] == "tri_state"
    }
    assert tri_paths == TRI_STATE_PATHS


def test_priority_rank_has_four_unique_options_and_default_order() -> None:
    meta = build_wizard_meta()
    rank_fields = [
        f for f in _all_fields(meta) if f["control"] == "priority_rank"
    ]
    assert len(rank_fields) == 1
    rank = rank_fields[0]
    assert rank["path"] == "budget_preferences.preference_ranking"
    values = [option["value"] for option in rank["options"]]
    assert sorted(values) == ["cost", "latency", "ops_simplicity", "quality"]
    assert sorted(rank["default_order"]) == sorted(values)
    assert rank["required"] is True


def test_system_managed_and_technical_fields_are_not_inputs() -> None:
    meta = build_wizard_meta()
    index = meta["field_index"]
    for technical in (
        "schema_version",
        "created_at",
        "trace_id",
        "source_versions",
        "draft_id",
        "draft_data",
        "revision",
    ):
        assert technical not in index
    field = next(
        f for f in _all_fields(meta) if f["path"] == "sample.analysis_limits"
    )
    assert field["system_managed"] is True
    assert all(child["system_managed"] for child in field["fields"])
    fields = {f["path"]: f for f in _all_fields(meta)}
    assert fields["project.project_name"]["required"] is True
    assert fields["project.industry_other"]["show_when"] == {
        "path": "project.industry",
        "equals": "other",
    }
    for key in ("server_ip", "hostname", "password", "api_key"):
        assert not any(key in path for path in index), key


def test_meta_exposes_all_appendix_a_controls() -> None:
    meta = build_wizard_meta()
    controls = {field["control"] for field in _all_fields(meta)}
    assert controls == VALID_CONTROLS
    assert meta["envelope"]["assumptions"]["max_items"] == 50
    assert meta["envelope"]["assumptions"]["max_length"] == 500
    confidence_values = {
        option["value"] for option in meta["envelope"]["confidence"]["options"]
    }
    assert confidence_values == {"low", "medium", "high"}


def test_label_catalog_covers_recommendation_contract_values() -> None:
    meta = build_wizard_meta()
    labels = meta["labels"]
    for value in ("economic", "balanced", "high_quality"):
        assert labels["tier"].get(value), value
    for status in (
        "recommended",
        "partial",
        "no_suitable_solution",
        "blocked_by_hard_conflict",
    ):
        assert labels["recommendation_status"].get(status), status
    for status in ("generated", "not_generated"):
        assert labels["tier_status"].get(status), status
    for value in ("low", "medium", "high"):
        assert labels["confidence"].get(value), value


def test_cached_meta_matches_builder() -> None:
    first = get_form_meta()
    assert first is get_form_meta()
    assert first == build_wizard_meta()


def test_template_only_embeds_json_and_uses_autoescaping() -> None:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert 'id="wizard-meta"' in template
    assert "{{ meta | tojson }}" in template
    assert "{{ drafts | tojson }}" in template
    assert 'data-draft-id="{{ draft_id }}"' in template
    assert "/static/wizard/wizard.css" in template
    assert "/static/wizard/wizard.js" in template
    assert "| safe" not in template
    assert "{{ drafts }}" not in template
    assert "<noscript>" in template


def test_static_assets_exist_and_are_non_trivial() -> None:
    js = STATIC_DIR / "wizard.js"
    css = STATIC_DIR / "wizard.css"
    assert css.is_file() and css.stat().st_size > 1000
    assert js.is_file() and js.stat().st_size > 10000


def test_script_never_builds_html_from_strings() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for sink in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert sink not in script, sink
    assert "textContent" in script
    assert "createElement" in script


def test_script_covers_every_control_kind_and_api_error_code() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "f.control === 'boolean'",
        "f.control === 'range'",
        "f.control === 'priority_rank'",
        "f.control === 'tri_state'",
        "f.control === 'multi_select'",
        "f.control === 'single_select'",
        "f.control === 'text_list'",
        "f.control === 'numeric'",
        "f.control === 'time_window'",
        "f.kind === 'model_list'",
        "f.kind === 'model'",
        "f.kind === 'quantity'",
    ):
        assert marker in script, marker
    for marker in (
        "/api/v1/wizard/drafts",
        "/submit",
        "/validate",
        "/validate/step/7",
        "/snapshot",
        "/recommendation",
        "wizard_revision_conflict",
        "wizard_draft_blocked",
        "wizard_draft_incomplete",
        "wizard_already_submitted",
        "wizard_recommendation_not_found",
    ):
        assert marker in script, marker
    # No cost amounts are rendered while the cost estimate is unknown.
    assert "cost.status === 'unknown'" in script
    assert "不展示金额" in script


def test_confirmation_page_builds_eight_step_summary_with_special_items() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "function buildInputSummary()",
        "function collectSummaryRows(",
        "八步输入摘要",
        "需要特别确认的输入",
        "其他（含补充文本）",
        "自定义范围 / 自定义填写",
        "不确定 / 暂不确定",
        "summary-tag-other",
        "summary-tag-custom",
        "summary-tag-unknown",
        "value.textContent = row.text",
        "appendChild(buildInputSummary())",
    ):
        assert marker in script, marker
    assert "免费" not in script


def test_step7_analysis_import_accepts_only_bounded_json_files() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "function appendAnalysisImport(",
        "type: 'file'",
        "accept: '.json,application/json'",
        "name.toLowerCase().slice(-5) !== '.json'",
        "file.size > 1000000",
        "FileReader",
        "reader.readAsText(file, 'utf-8')",
        "仅支持 .json 分析结果文件",
        "分析结果文件过大（上限 1 MB）",
        "/validate/step/7",
        "导入并校验分析结果",
    ):
        assert marker in script, marker


def _js_map_keys(script: str, name: str) -> set[str]:
    match = re.search(
        r"var " + re.escape(name) + r" = \{(.*?)\n  \};", script, re.DOTALL
    )
    assert match is not None, name
    return set(re.findall(r"^\s{4}([a-z_]+):", match.group(1), re.MULTILINE))


def test_step7_document_profile_panel_is_local_file_upload_not_directory_picker() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "function buildDocumentProfilePanel()",
        "function buildDocProfileDetail(",
        "function loadDocProfileList()",
        "function loadDocProfileDetail(",
        "function importDocumentProfileFromPending(",
        "function buildDocumentAnalysisSection(",
        "/document-profiles/import?expected_revision=",
        "/document-profiles",
        "type: 'file'",
        "accept: '.json,application/json'",
        "name.toLowerCase().slice(-5) !== '.json'",
        "file.size > 1000000",
        "FileReader",
        "reader.readAsText(file, 'utf-8')",
        "这不是服务器目录选择",
        "本机统计文件导入",
        "仅支持 .json 文档画像统计文件",
        "所选文件过大（上限 1 MB",
        "请先选择本机 DocumentProfile JSON 文件，或粘贴已有合规 JSON",
        "服务端不会读取本机目录或文件路径",
        "appendChild(buildDocumentProfilePanel())",
    ):
        assert marker in script, marker
    # The upload path must go through same-origin API calls only: no absolute
    # URLs, no server-side directory browser assumptions.
    for forbidden in ("http://", "https://", "//cdn", "showDirectoryPicker", "webkitdirectory"):
        assert forbidden not in script, forbidden


def test_step7_document_profile_panel_shows_required_states_and_provenance() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "样本来源（脱敏标签）",
        "代表性",
        "置信度",
        "已加密",
        "文件损坏",
        "未知 / 不支持的格式",
        "完成",
        "部分失败",
        "输入版本与 stale 状态",
        "最近一次画像导入（新输入版本）",
        "当前草稿版本",
        "旧推荐已过期（stale）",
        "旧快照与旧推荐已标记为过期（stale）",
        "staleReasonText",
        "document_analysis_imported",
        "覆盖主要文件类型",
        "分层抽样",
        "实测（measured）",
        "手工修正（manual）",
        "分析外推（extrapolated）",
        "doc-stale-banner",
        "doc-profile-notice",
        "analysis_id",
        "成功 / 失败 / 加密 / 损坏 / 未知格式计数",
        "置信度受样本覆盖率与失败文件影响",
    ):
        assert marker in script, marker
    # Failure/status counts are summarized from profile counts and per-file
    # statuses, never trusted as pre-rendered HTML.
    for marker in (
        "function buildAnalysisSummaryBlock(",
        "已解析（成功）",
        "跳过",
        "失败文件数",
        "encrypted",
        "corrupt",
        "unsupported_format",
    ):
        assert marker in script, marker


def test_step7_document_profile_labels_cover_contract_values() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    expected = {
        "DOC_SOURCE_MODE_LABELS": {"directory", "files"},
        "DOC_REPRESENTATIVENESS_LABELS": {
            "covers_main_types",
            "partial_types",
            "temporary_sample",
            "unknown",
        },
        "DOC_SELECTION_METHOD_LABELS": {
            "enterprise_selected",
            "stratified_sampling",
            "full_small_directory",
        },
        "DOC_COMPLETION_LABELS": {"complete", "partial_failure", "failed"},
        "DOC_DRAFT_STATUS_LABELS": {"editing", "submitted"},
        "DOC_BASIS_LABELS": {"measured", "inferred", "unknown"},
        "DOC_FORMAT_LABELS": {
            "pdf",
            "word",
            "ppt",
            "excel",
            "txt_markdown",
            "html",
            "image_scan",
            "email",
            "other",
        },
    }
    for name, keys in expected.items():
        assert keys <= _js_map_keys(script, name), name
    failure_keys = _js_map_keys(script, "DOC_FAILURE_REASON_LABELS")
    # Required categories the panel must be able to surface, whatever values
    # the backend adds later (unknown values fall back to the raw string).
    assert {
        "encrypted",
        "corrupt",
        "unsupported_format",
    } <= failure_keys
    assert "failed" in _js_map_keys(script, "DOC_READ_STATUS_LABELS")


def test_step7_document_profile_panel_renders_untrusted_text_via_dom_only() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    panel_start = script.index("function docKvTable(")
    panel_end = script.index("function buildField(", panel_start)
    panel = script[panel_start:panel_end]
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in panel, sink
    assert "docKvTable(" in panel
    assert "textContent" in script
    # Detail JSON is rendered as a text node (el child), never as markup.
    assert "el('pre'" in panel
    assert "JSON.stringify(" in panel
    # No remote images/styles anywhere in the wizard assets or template.
    css = (STATIC_DIR / "wizard.css").read_text(encoding="utf-8")
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    for text in (script, css, template):
        for forbidden in ("http://", "https://", "@import", "url("):
            assert forbidden not in text, (forbidden, text[:40])


def test_step7_analysis_widget_separates_measured_and_manual_fields() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "function buildAnalysisWidget(",
        "function cloneAnalysisFieldForManual(",
        "'.manual_estimate'",
        "manual_estimate",
        "measured",
        "实测（measured）",
        "手工修正（manual）",
        "手工修正-",
        "分析结果-",
        "清除此字段修正",
        "确认以上分析结果",
        "refreshConfirmed",
    ):
        assert marker in script, marker
    # Widget writes only manual_estimate fields; the measured summary is
    # rendered read-only and is not written from the manual editor.
    assert "state.data" in script
    # Each of the seven analysis fields has a label in the manual editor.
    for key in (
        "file_formats",
        "languages",
        "scan_ratio",
        "table_ratio",
        "page_count",
        "text_density_chars_per_page",
        "failed_file_count",
    ):
        assert key in script, key


# ---------------------------------------------------------------------------
# Stage 6: report loading, three-tier comparison, costs/scores, provenance
# ---------------------------------------------------------------------------
def test_stage6_report_is_loaded_from_saved_input_snapshot() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "function rememberReportHistory(view)",
        "function ensureReportLoaded()",
        "function loadStage6Report(traceId)",
        "function retryStage6Report()",
        "state.result.snapshot_trace_id",
        "report_payload_invalid",
        "api('POST', '/api/v1/reports', { trace_id: traceId })",
        "if (state.view === 'editor' && state.step === 8 && state.result) ensureReportLoaded();",
        "buildStage6ReportSection(state.result)",
        "reportTraceId",
        "reportLoading",
        "if (state.step === 8) render();",
    ):
        assert marker in script, marker
    # Loading a new input snapshot drops the previous report binding and keeps
    # the old view for traceability instead of silently reusing it.
    assert "if (state.report) rememberReportHistory(state.report);" in script
    assert "state.report = null;" in script
    # The legacy unknown-cost contract is preserved: no fabricated amounts.
    assert "cost.status === 'unknown'" in script
    assert "不展示金额" in script
    assert "免费" not in script


def test_stage6_tier_comparison_shows_cost_scores_constraints_and_provenance() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "三档方案对比（经济型 / 均衡型 / 高质量型）",
        "function buildStage6TierComparisonData(",
        "function buildStage6TierCard(",
        "function buildStage6CostBlock(",
        "function buildStage6UnitTaskBasis(",
        "function buildStage6SoftScoreBlock(",
        "function buildStage6ExcludedTable(",
        "function buildStage6NoSolutionBox(",
        "function buildStage6HardConstraintBlock(",
        "function buildStage6UncertaintyBlock(",
        "function buildStage6AssumptionsBlock(",
        "function buildStage6TraceCard(",
        "function buildStage6CostSummary(",
        "一次性建设成本",
        "月度运行成本",
        "年度成本",
        "单位任务成本",
        "unit_task_basis",
        "successful_tasks_per_month",
        "price_snapshot_id",
        "formula_id",
        "formula_version",
        "cost_snapshot_id",
        "tax_basis",
        "excluded_categories",
        "included_categories",
        "stage6ScoreText",
        "stage6WeightedScoreText",
        "stage6PreferenceOrderText",
        "dimension.value_status === 'unknown'",
        "profile.weighted_score === null",
        "dim.basis",
        "dim.sources",
        "dim.confidence",
        "scoring_version",
        "weight_scheme_id",
        "preference_order",
    ):
        assert marker in script, marker
    # The comparison maps Stage 6 report fields, not legacy placeholders.
    for marker in (
        "softScores || []",
        "subject_id",
        "architecture_template_id",
        "components",
        "rationale",
        "硬约束不可抵消",
        "excluded_options",
        "report.confirmations",
        "report.no_solution",
        "report.missing_information",
        "report.unknowns",
        "report.risks",
        "report.assumptions",
        "report.version_stamp",
        "report.traceability",
        "version_stamp",
        "formula_versions",
        "quality_gate_id",
        "contracts",
        "recalculation",
        "report_digest",
        "freshness",
        "current_input_trace_id",
        "minimum_viable_tier",
    ):
        assert marker in script, marker
    # Soft score missing values stay unknown, never zero and never best.
    assert "不按 0 计" in script
    assert "不默认最优" in script
    assert "未提供评分档案" in script
    assert "未生成方案（不适用）" in script
    # Label maps cover the contract enums used by Stage 6 report fields.
    expected_maps = {
        "STAGE6_DIMENSION_LABELS": {"quality", "cost", "latency", "ops_simplicity"},
        "STAGE6_DEPLOYMENT_LABELS": {
            "external_api",
            "single_node",
            "hybrid_split",
            "distributed_cluster",
        },
        "STAGE6_REPORT_STATUS_LABELS": {
            "complete",
            "partial_with_rationale",
            "no_solution",
            "blocked_by_hard_conflict",
            "recommended",
            "partial",
            "no_suitable_solution",
        },
        "STAGE6_CONFIRMATION_STATUS_LABELS": {"pending", "confirmed", "declined"},
        "STAGE6_COST_CATEGORY_LABELS": {
            "document_ingestion",
            "incremental_update",
            "vector_index_storage",
            "retrieval_rerank_compute",
            "generation_inference",
            "server_depreciation",
            "power_and_hosting",
            "network",
            "monitoring_and_evaluation",
            "manual_review",
            "other",
        },
    }
    for name, keys in expected_maps.items():
        assert keys <= _js_map_keys(script, name), name


def test_stage6_insufficient_information_is_shown_as_unknown_not_zero() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "function stage6CostCoverage(cost)",
        "function stage6CostUnknownTexts(cost)",
        "function stage6MoneyRangeKnown(range)",
        "function buildStage6CostUnknownList(cost)",
        "未估算（unknown）",
        "部分可计算（partial）",
        "已估算（estimated）",
        "已实测（measured）",
        "未估算（unknown；未提供年度聚合）",
        "未估算（unknown；未提供每月成功任务量输入）",
        "未估算 / 未知的成本项",
        "未估算 / 未知的成本项（",
        "缺失的价格 / 设备 / 负载与其它输入信息",
        "缺失的价格 / 设备 / 负载与其它输入信息（",
        "缺失信息",
        "unknown 输入字段",
        "该档位未生成方案：成本未估算（unknown），不显示为 0；软评分未知（unknown），不默认最优。",
        "不显示为 0",
        "不显示空白或 0",
        "未生成不等于 0 成本，也不表示成本为零",
        "请查看硬约束、缺失信息与解除条件",
        "未提供（可能无可行方案）",
        "stage6CostCoverage(cost)",
        "unknownPeriods",
        "unknownItems",
        "cost_items",
        "missing_information",
        "function buildStage6Fallback(rec)",
    ):
        assert marker in script, marker
    # Unknown periods/items are listed individually and never converted to 0.
    assert "unknownItems.push(" in script
    assert "unknownPeriods.push(" in script
    assert "不按 0 计" in script
    assert "state.reportError" in script
    assert "buildStage6Fallback(result && result.recommendation)" in script


def test_stage6_downloads_mark_stale_and_offer_return_to_wizard() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "function stage6DownloadHref(view, formatFlag, stale)",
        "function stage6ManifestHref(view, formatFlag)",
        "function stage6DownloadLink(label, href)",
        "/api/v1/reports/",
        "/download?format=",
        "/manifest?format=",
        "allow_stale=true",
        "下载 HTML 报告",
        "下载 JSON 报告",
        "下载旧版 HTML 报告（已过期，仅供追溯）",
        "下载旧版 JSON 报告（已过期，仅供追溯）",
        "报告导出（对应当前输入版本）",
        "报告导出（对应旧输入版本，已过期，仅供追溯）",
        "JSON 导出清单（manifest）",
        "HTML 导出清单（manifest）",
        "target: '_blank'",
        "rel: 'noopener'",
        "freshness.stale === true",
        "freshness.current_input_trace_id",
        "stage6-stale-banner",
        "阶段 6 报告已过期",
        "仅供追溯。报告对应输入快照 trace_id：",
        "旧报告保留、不作废；下载入口已明确标注旧版本。",
        "function stage6StaleReasonText(reason)",
        "newer_input_snapshot_available",
        "superseded_by_newer_report",
        "superseded_by_newer_input",
        "对应旧输入快照",
        "function buildStage6HistoryBlock()",
        "历史报告（已过期，仅供追溯）",
        "旧版本下载链接带 allow_stale=true",
        "function returnToWizardForSupplement()",
        "goToStep(1)",
        "返回向导补充信息",
        "重新提交并生成新快照",
        "旧报告会标记为过期并保留追溯",
        "stage6-download-warning",
        "stage6-download-meta",
        "stage6-fresh-banner",
        "阶段 6 报告对应当前输入版本",
    ):
        assert marker in script, marker


def test_stage6_section_is_dom_only_and_never_masks_unknown_with_charts_or_color() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    start = script.index("  // Stage 6 report: tier comparison, cost ranges, soft scores, provenance")
    end = script.index("  var WORKLOAD_SECTIONS = [", start)
    block = script[start:end]
    for sink in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert sink not in block, sink
    for forbidden in ("http://", "https://", "//cdn", "免费"):
        assert forbidden not in block, forbidden
    # Unknown data is presented as explicit text, never as charts or color.
    for forbidden in ("canvas", "Chart(", "chart.js", "backgroundColor", "style.color", "strokeStyle", "fillStyle"):
        assert forbidden not in block, forbidden
    assert "textContent" in block
    assert "不用图表或颜色掩盖缺失数据" in block
    assert "不按 0 计" in block
    assert "未知（unknown）" in block


def test_stage12_budget_assessments_unit_request_and_stale_manifest_links() -> None:
    script = (STATIC_DIR / "wizard.js").read_text(encoding="utf-8")
    for marker in (
        "function buildStage6BudgetAssessmentBlock(cost)",
        "if (!cost || !Array.isArray(cost.budget_assessments) || !cost.budget_assessments.length) return null;",
        "企业预算判定（硬上限 / 软目标）",
        "硬上限（hard cap）",
        "软目标（soft target）",
        "硬上限仅在成本区间上界明确不超过预算下界时才算已满足；软目标保留方案并标注超支风险；unknown 保持未知，不视为满足、不按 0 计。",
        "within: '已满足（within）'",
        "exceeds: '超出预算（exceeds）'",
        "crosses: '区间跨界、未证明满足（crosses）'",
        "cost_unknown: '成本未估算，无法判定（cost_unknown）'",
        "budget_unknown: '预算未知，无法判定（budget_unknown）'",
        "未证明满足（not satisfied；unknown 不视为 0 或满足）",
        "有超支风险（overspend_risk）",
        "item.message || '未提供说明（未知）'",
        "stage6MoneyText(item.budget, cost.currency)",
        "stage6MoneyText(item.cost, cost.currency)",
        "var budgetBlock = buildStage6BudgetAssessmentBlock(cost);",
        "if (budgetBlock) box.appendChild(budgetBlock);",
        "function stage6UnitRequestText(cost)",
        "function buildStage6UnitRequestBasis(basis)",
        "function stage6CostQuantityRangeText(quantity)",
        "单位请求成本：",
        "单位请求口径（每月请求量）：",
        "缺少每月请求量输入",
        "未估算（unknown；未提供每月成功任务量输入）",
        "cost.unit_request",
        "cost.unit_request_basis",
        "stage6CostQuantityRangeText(basis)",
        "if (basis.basis) box.appendChild(el('div', {}, '口径依据：' + basis.basis));",
        "stage6ManifestHref(view, 'json', stale)",
        "stage6ManifestHref(view, 'html', stale)",
        "var stale = arguments.length > 2 && arguments[2] === true;",
        "if (stale) base += '&allow_stale=true';",
    ):
        assert marker in script, marker

    # Budget / unit-request helpers never substitute unknown with numeric 0.
    def block_of(signature: str) -> str:
        start = script.index(signature)
        brace = script.index("{", start)
        depth = 0
        for index in range(brace, len(script)):
            if script[index] == "{":
                depth += 1
            elif script[index] == "}":
                depth -= 1
                if depth == 0:
                    return script[start : index + 1]
        raise AssertionError(f"unbalanced function block: {signature}")

    for signature in (
        "function buildStage6BudgetAssessmentBlock(cost)",
        "function stage6BudgetSatisfiedText(assessment)",
        "function stage6BudgetOverspendText(assessment)",
        "function stage6UnitRequestText(cost)",
        "function stage6CostQuantityRangeText(quantity)",
        "function buildStage6UnitRequestBasis(basis)",
    ):
        helper = block_of(signature)
        for substitution in ("|| 0", ": 0", "?? 0", "Number(null)", "Number(undefined)"):
            assert substitution not in helper, (signature, substitution)

    unit_request = block_of("function stage6UnitRequestText(cost)")
    # known range goes through stage6MoneyText; missing/unknown gets explicit text.
    assert "if (!stage6MoneyRangeKnown(range)) return '未估算（unknown；缺少每月请求量输入）';" in unit_request
    assert "return stage6MoneyText(range, cost.currency);" in unit_request
    quantity = block_of("function stage6CostQuantityRangeText(quantity)")
    assert "quantity.value_status === 'unknown'" in quantity
    assert "'未知（unknown，不按 0 计）'" in quantity
    assert "fmtNumber(lower)" in quantity and "fmtNumber(upper)" in quantity

    # A new (non-stale) report keeps manifest links free of allow_stale; only
    # stale reports get the explicit override, matching download links.
    manifest_helper = block_of("function stage6ManifestHref(view, formatFlag)")
    assert "var stale = arguments.length > 2 && arguments[2] === true;" in manifest_helper
    assert "if (stale) base += '&allow_stale=true';" in manifest_helper
    assert "allow_stale" not in manifest_helper.split("if (stale)")[0]
