"""Unit tests for the deterministic Phase 6 report builder."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.schemas.company_profile import DeploymentMode
from app.schemas.report import (
    Report,
    ReportStatus,
    SectionCode,
)
from app.services.case_loader import load_case_bundle
from app.services.catalog_loader import (
    build_catalog_snapshot,
    load_architectures,
    load_catalogs,
    load_rule_catalogs,
)
from app.services.recommendation_engine import build_recommendation
from app.services.report_engine import build_report
from app.services.workload_profiling import profile_company_profile

ROOT = Path(__file__).resolve().parents[2]
STAGE6_TEST_ONLY_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
CREATED_AT = datetime(2026, 12, 16, 1, 2, 3, tzinfo=timezone.utc)
SECTION_ORDER = [
    "enterprise_requirements_summary",
    "derived_technical_parameters",
    "tier_recommendations_and_differences",
    "components_resources_and_costs",
    "excluded_options_and_reasons",
    "assumptions_and_risks",
    "missing_information",
    "poc_validation_steps",
    "versions",
    "input_tristate_and_confirmations",
    "cost_basis_and_price_snapshot",
    "estimate_status_confidence_and_recalculation",
    "no_solution_conclusion_and_unlock_conditions",
]


def _profile(case_id: str = "case_01_low_risk_low_load_low_budget", variant: str = "default"):
    bundle = load_case_bundle(case_id)
    return next(v.input for v in bundle.variants if v.variant_id == variant)


def _snapshot(test_only_root: Path = STAGE6_TEST_ONLY_ROOT):
    return build_catalog_snapshot(
        test_only_root,
        snapshot_id="stage6-test-snapshot",
        created_at="2026-12-16T00:00:00Z",
        trace_id="report-engine-test",
    )


def _report(profile, *, snapshot=None, created_at=CREATED_AT):
    snapshot = snapshot if snapshot is not None else _snapshot()
    workload = profile_company_profile(profile)
    result = build_recommendation(
        profile, catalog_snapshot=snapshot, workload=workload
    )
    return result, build_report(
        profile,
        result,
        rule_catalogs=load_rule_catalogs(),
        architectures=load_architectures(),
        catalogs=snapshot.catalogs,
        engine_catalog_snapshot=snapshot,
        workload=workload,
        created_at=created_at,
    )


def test_report_validates_and_has_thirteen_ordered_sections() -> None:
    profile = _profile()
    result, report = _report(profile)
    assert isinstance(report, Report)
    Report.model_validate(report.model_dump(mode="json"))
    assert [s.section_code.value for s in report.sections] == SECTION_ORDER
    assert [s.display_order for s in report.sections] == list(range(1, 14))
    assert len(report.sections) == 13
    assert report.trace_id == profile.trace_id
    assert report.recommendation_id == result.recommendation.id
    assert report.created_at == CREATED_AT
    assert report.display.html_escape_required is True


def test_report_snapshots_and_recalculation_are_traceable() -> None:
    profile = _profile()
    result, report = _report(profile)
    assert report.input_snapshot.profile == profile.model_dump(mode="json")
    assert report.input_snapshot.snapshot_id == result.recommendation.references.input_snapshot_id
    assert report.catalog_snapshot.snapshot_id.startswith("catalog_")
    assert report.rule_snapshot.snapshot_id
    assert report.calculation_snapshot.snapshot_id
    assert report.recalculation is not None
    assert report.recalculation.deterministic is True
    assert report.recalculation.formula_id
    contracts = [
        item.schema_id if hasattr(item, "schema_id") else item.get("schema_id")
        for item in report.version_stamp.contracts
    ]
    contract_text = " ".join(str(c) for c in contracts)
    for name in ("company_profile.schema.json", "recommendation.schema.json", "report.schema.json"):
        assert name in contract_text
    assert report.cost_summary is not None
    assert report.minimum_plan is not None
    assert report.cost_summary.cost_snapshot_id.startswith("cost-snapshot-")
    assert report.cost_summary.price_snapshot_id == "stage6-test-snapshot"
    # Unknown monthly cost stays unknown, never zero.
    assert report.cost_summary.monthly.amount.lower is None
    assert report.cost_summary.monthly.amount.upper is None
    assert report.cost_summary.one_time.amount.lower == 0.0
    # Known cost lines keep their basis, sources and catalogue item ids.
    known = [
        item
        for item in report.cost_summary.cost_items
        if item.amount.lower is not None
    ]
    assert known
    assert all(item.basis for item in known)
    assert any("test-only" in source for item in known for source in item.sources)


def test_report_is_deterministic_and_created_at_is_the_only_volatile_field() -> None:
    profile = _profile()
    _, first = _report(profile, created_at=CREATED_AT)
    _, second = _report(profile, created_at=CREATED_AT)
    assert json.dumps(first.model_dump(mode="json"), sort_keys=True) == json.dumps(
        second.model_dump(mode="json"), sort_keys=True
    )
    later = datetime(2026, 12, 17, 4, 5, 6, tzinfo=timezone.utc)
    _, other = _report(profile, created_at=later)
    first_doc = first.model_dump(mode="json")
    other_doc = other.model_dump(mode="json")
    assert first_doc["created_at"] != other_doc["created_at"]
    first_doc.pop("created_at")
    other_doc.pop("created_at")
    assert json.dumps(first_doc, sort_keys=True) == json.dumps(
        other_doc, sort_keys=True
    )


def test_report_soft_scores_cover_tiers_and_candidates() -> None:
    profile = _profile()
    result, report = _report(profile)
    assert report.soft_scores
    for score in report.soft_scores:
        assert score.value_status in {"known", "estimated", "unknown"}
        assert score.dimensions
        subject = score.subject_type
        assert subject in {"tier", "candidate", "tier_plan", "architecture"}
    generated = [
        tier
        for tier in report.tiers
        if tier.status.value == "generated" and tier.solution is not None
    ]
    assert generated
    if report.poc_validation_steps:
        assert [s.step_no for s in report.poc_validation_steps] == list(
            range(1, len(report.poc_validation_steps) + 1)
        )
    for tier in generated:
        assert tier.solution is not None
        assert tier.solution.quality_gate is not None
    # No tier or PoC step claims a measured PoC result at this stage.
    dumped = json.dumps(report.model_dump(mode="json"), ensure_ascii=False).lower()
    assert "poc_passed" not in dumped
    assert "poc_measured" not in dumped
    assert "已通过 poc" not in dumped


def test_report_unknown_cost_phase3_stays_unknown_not_zero() -> None:
    profile = _profile()
    catalog_snapshot = None
    workload = profile_company_profile(profile)
    result = build_recommendation(profile, workload=workload)
    report = build_report(
        profile,
        result,
        rule_catalogs=load_rule_catalogs(),
        architectures=load_architectures(),
        catalogs=load_catalogs(),
        engine_catalog_snapshot=catalog_snapshot,
        workload=workload,
        created_at=CREATED_AT,
    )
    assert report.cost_summary is not None
    assert report.cost_summary.status.value == "unknown"
    assert report.cost_summary.monthly.amount.lower is None
    assert report.cost_summary.monthly.amount.upper is None
    assert report.soft_scores == []
    assert report.minimum_plan is not None
    assert report.calculation_snapshot.result_status.value == "unknown"
    assert report.calculation_snapshot.result is None


def test_report_no_solution_carries_unlock_conditions() -> None:
    profile = _profile("case_02_no_egress_no_gpu")
    result, report = _report(profile)
    assert result.recommendation.status.value in {"partial", "no_suitable_solution"}
    if report.status is ReportStatus.NO_SOLUTION:
        assert report.minimum_viable_tier is None
        assert report.minimum_plan is None
        assert report.cost_summary is None
        assert report.no_solution is not None
        assert report.no_solution.unlock_conditions
        assert report.tiers
        assert all(tier.solution is None for tier in report.tiers)
    else:
        assert report.status is ReportStatus.PARTIAL_WITH_RATIONALE
        generated = [t for t in report.tiers if t.status.value == "generated"]
        assert 1 <= len(generated) <= 2
    assert report.sections[-1].section_code is SectionCode.NO_SOLUTION_CONCLUSION_AND_UNLOCK_CONDITIONS


def test_report_blocked_profile_has_no_fabricated_solution() -> None:
    base = _profile("case_02_no_egress_no_gpu")
    blocked = base.model_copy(
        update={
            "deployment": base.deployment.model_copy(
                update={"deployment_mode": DeploymentMode.PUBLIC_MODEL_API}
            )
        }
    )
    result = build_recommendation(blocked, workload=profile_company_profile(blocked))
    report = build_report(
        blocked,
        result,
        rule_catalogs=load_rule_catalogs(),
        architectures=load_architectures(),
        catalogs=load_catalogs(),
        engine_catalog_snapshot=None,
        workload=profile_company_profile(blocked),
        created_at=CREATED_AT,
    )
    assert report.status is ReportStatus.BLOCKED_BY_HARD_CONFLICT
    assert report.minimum_viable_tier is None
    assert report.minimum_plan is None
    assert report.cost_summary is None
    assert report.no_solution is not None
    assert report.no_solution.blocking_conflict_codes
    assert all(tier.solution is None for tier in report.tiers)
    assert report.excluded_options or report.confirmations or report.missing_information


# ---------------------------------------------------------------------------
# Stage 6 budget verdicts, unit costs and soft-score contributions in reports
# ---------------------------------------------------------------------------
def _section_text(report: Report, code: SectionCode) -> str:
    return next(s for s in report.sections if s.section_code is code).content_markdown


def _budget_report(profile, *, evidence=None):
    from tests.unit.test_recommendation_budget import _known_workload

    snapshot = _snapshot()
    workload = _known_workload(profile)
    result = build_recommendation(
        profile,
        catalog_snapshot=snapshot,
        workload=workload,
        score_evidence=evidence,
    )
    report = build_report(
        profile,
        result,
        rule_catalogs=load_rule_catalogs(),
        architectures=load_architectures(),
        catalogs=snapshot.catalogs,
        engine_catalog_snapshot=snapshot,
        workload=workload,
        score_evidence=evidence,
        created_at=CREATED_AT,
    )
    return result, report


def test_report_renders_budget_assessments_for_every_generated_solution() -> None:
    from app.services.report_engine_helpers import (
        format_budget_assessments,
        format_cost_brief,
        format_cost_summary,
        money_text,
    )
    from tests.unit.test_recommendation_budget import _with_budget

    profile = _with_budget(
        _profile(),
        one_time_budget=(100.0, 200.0),
        monthly_budget=(2000.0, 3000.0),
    )
    _, report = _budget_report(profile)
    cost = report.cost_summary
    assert cost is not None
    assessments = cost.budget_assessments
    assert [a.name for a in assessments] == ["one_time_budget", "monthly_budget"]
    for assessment in assessments:
        assert assessment.is_hard_cap is True
        assert assessment.status.value in {"within", "crosses", "exceeds"}
        assert assessment.message
    assert cost.unit_request is not None
    assert cost.unit_request.value_status.value == "known"
    assert cost.unit_request_basis is not None
    assert cost.unit_request_basis.unit == "requests"

    generated = [t for t in report.tiers if t.status.value == "generated"]
    assert generated
    period_labels = {"one_time": "一次性", "monthly": "月度"}
    for tier in generated:
        assert tier.solution is not None
        estimate = tier.solution.cost_estimate
        assert estimate.budget_assessments
        assert [a.name for a in estimate.budget_assessments] == [
            "one_time_budget",
            "monthly_budget",
        ]

    tier_section = _section_text(
        report, SectionCode.TIER_RECOMMENDATIONS_AND_DIFFERENCES
    )
    detail_section = _section_text(
        report, SectionCode.COMPONENTS_RESOURCES_AND_COSTS
    )
    for tier in generated:
        estimate = tier.solution.cost_estimate
        brief = format_cost_brief(estimate)
        assert "预算判定" in brief
        assert brief in tier_section
        for assessment in estimate.budget_assessments:
            assert assessment.name in brief
            assert f"[{assessment.name} 周期={assessment.period} " in brief
            assert money_text(assessment.budget) in brief
            assert money_text(assessment.cost) in brief
            assert "已满足" in brief or "未证明满足" in brief
    # Detailed budget lines are rendered for the tier(s) that fit before the
    # 20000-character section cap; every tier still carries the short brief.
    first_estimate = generated[0].solution.cost_estimate
    for line in format_budget_assessments(first_estimate):
        assert line.lstrip() in detail_section
    for assessment in first_estimate.budget_assessments:
        assert period_labels[assessment.period] in detail_section
        assert assessment.message in detail_section
    # The minimum plan's full cost summary (section 11) also renders its
    # budget verdicts.
    basis_section = _section_text(report, SectionCode.COST_BASIS_AND_PRICE_SNAPSHOT)
    for line in format_budget_assessments(cost):
        assert line.lstrip() in basis_section
    # HTML export renders the same verdicts (escaped) rather than dropping them.
    from app.services.report_export import export_report_html

    html_text = export_report_html(report).decode("utf-8")
    assert "预算判定" in html_text
    assert "one_time_budget" in html_text and "monthly_budget" in html_text
    assert "预算区间：" in html_text and "成本区间：" in html_text


def test_report_budget_reports_soft_overspend_and_unknown_without_zero() -> None:
    from app.services.report_engine_helpers import format_budget_assessments
    from tests.unit.test_recommendation_budget import (
        _unknown_monthly,
        _with_budget,
    )

    # Soft target: not enforced, but overspend risk is flagged.
    soft_profile = _with_budget(
        _profile(),
        budget_is_hard_cap=False,
        one_time_budget=(100.0, 200.0),
        monthly_budget=(100.0, 200.0),
    )
    _, soft_report = _budget_report(soft_profile)
    soft_assessments = soft_report.cost_summary.budget_assessments
    monthly = next(a for a in soft_assessments if a.name == "monthly_budget")
    assert monthly.is_hard_cap is False
    assert monthly.satisfied is False
    assert monthly.overspend_risk is True
    assert monthly.status.value == "exceeds"
    soft_section = _section_text(
        soft_report, SectionCode.COMPONENTS_RESOURCES_AND_COSTS
    )
    for line in format_budget_assessments(soft_report.cost_summary):
        assert line.lstrip() in soft_section
    assert "软上限（soft target）" in soft_section
    assert "未证明满足" in soft_section
    assert "超支风险=是" in soft_section
    assert "budget_is_hard_cap=False" in soft_section or "软上限" in soft_section

    # Unknown monthly budget: kept as unknown, never read as 0.
    unknown_budget_profile = _unknown_monthly(
        _with_budget(_profile(), one_time_budget=(100.0, 200.0))
    )
    _, unknown_budget_report = _budget_report(unknown_budget_profile)
    unknown_assessments = unknown_budget_report.cost_summary.budget_assessments
    unknown_monthly = next(
        a for a in unknown_assessments if a.name == "monthly_budget"
    )
    assert unknown_monthly.status.value == "budget_unknown"
    assert unknown_monthly.satisfied is False
    assert unknown_monthly.overspend_risk is True
    unknown_lines = format_budget_assessments(unknown_budget_report.cost_summary)
    monthly_line = next(line for line in unknown_lines if "monthly_budget" in line)
    assert "预算区间：unknown（未估算/未知）" in monthly_line
    assert "0.00" not in monthly_line
    assert "budget_unknown" in monthly_line
    assert "未证明满足" in monthly_line

    # Unknown hard cap: no assessment is produced and no satisfaction claimed.
    unknown_cap_profile = _with_budget(_profile(), budget_is_hard_cap="unknown")
    _, unknown_cap_report = _budget_report(unknown_cap_profile)
    assert unknown_cap_report.cost_summary.budget_assessments == []
    unknown_cap_lines = format_budget_assessments(unknown_cap_report.cost_summary)
    assert len(unknown_cap_lines) == 1
    assert "预算判定：无评估记录" in unknown_cap_lines[0]
    assert "不视为满足" in unknown_cap_lines[0]
    cap_section = _section_text(
        unknown_cap_report, SectionCode.COMPONENTS_RESOURCES_AND_COSTS
    )
    assert "预算判定：无评估记录" in cap_section
    assert "满足判定=已满足" not in cap_section
    assert "超支风险=是" not in cap_section

    # Unknown cost: assessments stay present, unsatisfied and flagged.
    _, unknown_cost_report = _report(_profile("case_09_unknown_boundary_public_api"))
    unknown_cost_lines = format_budget_assessments(unknown_cost_report.cost_summary)
    assert unknown_cost_lines
    assert any("cost_unknown" in line for line in unknown_cost_lines)
    assert any(
        "成本未知（未证明满足，不按 0 处理）" in line for line in unknown_cost_lines
    )
    assert any(
        "成本区间：unknown（未估算/未知）" in line for line in unknown_cost_lines
    )
    cost_section = _section_text(
        unknown_cost_report, SectionCode.COMPONENTS_RESOURCES_AND_COSTS
    )
    assert "成本未知（未证明满足，不按 0 处理）" in cost_section
    assert "CNY 0.00" not in cost_section


def test_unit_request_and_unit_task_costs_render_with_basis_and_unknown_never_zero() -> None:
    from app.schemas.common import Quantity, ValueStatus
    from app.schemas.recommendation import CostUnitTaskBasis
    from app.services.report_engine_helpers import (
        format_cost_brief,
        format_cost_summary,
        money_text,
    )
    from tests.unit.test_recommendation_budget import _with_budget

    profile = _with_budget(
        _profile(),
        one_time_budget=(100.0, 200.0),
        monthly_budget=(2000.0, 3000.0),
    )
    _, report = _budget_report(profile)
    cost = report.cost_summary
    assert cost.unit_request is not None
    request_line = next(
        line
        for line in format_cost_summary(cost)
        if line.startswith("- 单位请求成本：")
    )
    assert money_text(cost.unit_request) in request_line
    assert "口径：每月请求量=1000.00 requests；状态=known" in request_line
    assert "；" in request_line
    assert "0.00" in request_line  # a known value, not the missing-value placeholder
    task_line = next(
        line for line in format_cost_summary(cost) if line.startswith("- 单位任务成本：")
    )
    assert task_line == "- 单位任务成本：未估算/未知（未提供每月成功任务量输入，不按 0 计算）"

    # Known per-task cost renders its value and basis.
    known_task = cost.monthly.amount.model_copy(
        update={"lower": 0.5, "upper": 1.0}
    )
    basis = CostUnitTaskBasis(
        definition="每成功任务（测试口径）",
        successful_tasks_per_month=Quantity(
            value_status=ValueStatus.KNOWN,
            value=100.0,
            unit="successful_tasks_per_month",
        ),
        sources=["test_only:unit-task-basis"],
        assumptions=["合成测试口径"],
    )
    with_task = cost.model_copy(
        update={"unit_task": known_task, "unit_task_basis": basis}
    )
    task_line = next(
        line
        for line in format_cost_summary(with_task)
        if line.startswith("- 单位任务成本：")
    )
    assert money_text(known_task) in task_line
    assert "口径：每月成功任务量=100.00 successful_tasks_per_month；状态=known" in task_line
    assert "定义：每成功任务（测试口径）" in task_line
    assert "来源：test_only:unit-task-basis" in task_line
    assert "口径假设：合成测试口径" in task_line
    brief = format_cost_brief(with_task)
    assert "单位任务成本 " + money_text(known_task) in brief

    # Missing request input stays an explicit unknown, never 0.
    without_request = cost.model_copy(
        update={"unit_request": None, "unit_request_basis": None}
    )
    request_line = next(
        line
        for line in format_cost_summary(without_request)
        if line.startswith("- 单位请求成本：")
    )
    assert request_line == "- 单位请求成本：未估算/未知（缺少每月请求量输入，不按 0 计算）"
    assert "单位请求成本 未估算/未知（缺少每月请求量输入，不按 0 计算）" in format_cost_brief(
        without_request
    )

    # Unknown request quantity from the real engine renders unknown + basis.
    _, unknown_report = _report(_profile("case_09_unknown_boundary_public_api"))
    unknown_cost = unknown_report.cost_summary
    request_line = next(
        line
        for line in format_cost_summary(unknown_cost)
        if line.startswith("- 单位请求成本：")
    )
    assert "单位请求成本：未估算/未知（缺少每月请求量输入，不按 0 计算）" in request_line
    assert "口径：每月请求量=unknown（未估算/未知） requests；状态=unknown" in request_line
    assert "0.00" not in request_line
    section = _section_text(
        unknown_report, SectionCode.COMPONENTS_RESOURCES_AND_COSTS
    )
    assert "单位请求成本：未估算/未知（缺少每月请求量输入，不按 0 计算）" in section
    assert "CNY 0.00" not in section


def test_soft_score_contributions_and_ranking_sensitivity_render_for_known_and_unknown() -> None:
    from app.services.report_engine_helpers import _score_sensitivity_lines
    from tests.unit.test_recommendation_engine import _evidence_for_high

    # No latency evidence: every soft score is unknown and must stay null.
    _, unknown_report = _report(_profile())
    assert unknown_report.soft_scores
    assert all(score.weighted_score is None for score in unknown_report.soft_scores)
    unknown_section = _section_text(
        unknown_report, SectionCode.TIER_RECOMMENDATIONS_AND_DIFFERENCES
    )
    assert "贡献=unknown（未知，不按 0 计算）" in unknown_section
    assert "贡献=0.0000" not in unknown_section

    # Known scoring evidence on case_09: contributions, sum check and margins.
    profile = _profile("case_09_unknown_boundary_public_api")
    evidence = _evidence_for_high("hybrid")
    result, report = _budget_report(profile, evidence=evidence)
    assert report.soft_scores
    known_scores = [
        score for score in report.soft_scores if score.weighted_score is not None
    ]
    unknown_scores = [
        score for score in report.soft_scores if score.weighted_score is None
    ]
    assert known_scores and unknown_scores
    section = _section_text(
        report, SectionCode.TIER_RECOMMENDATIONS_AND_DIFFERENCES
    )
    for score in report.soft_scores:
        assert score.subject_id in section
        assert len(score.dimensions) == 4
    for score in known_scores:
        contributions = []
        for dim in score.dimensions:
            if dim.score is not None:
                contribution = dim.score * dim.weight
                contributions.append(contribution)
                assert (
                    f"贡献={dim.score:.4f}×{dim.weight:.4f}="
                    f"{contribution:.4f}"
                ) in section
            else:
                assert "贡献=unknown（未知，不按 0 计算）" in section
        total = sum(contributions)
        delta = abs(total - score.weighted_score)
        assert (
            f"贡献之和={total:.4f}；加权分={score.weighted_score:.4f}；"
            f"差值={delta:.6f}；核对通过"
        ) in section
    for score in unknown_scores:
        assert (
            f"排序敏感性：候选 {score.subject_id} 存在 unknown 维度，"
            "加权分为 null，排序敏感性无法计算（不按 0 处理）" in section
        )
    assert "相邻名次加权分差" in section
    # Adjacent margins are computed from the known ranking and sum to max-min.
    ordered = sorted(
        known_scores,
        key=lambda s: (-s.weighted_score, s.tie_break_key or "", s.subject_id),
    )
    margins = []
    for before, after in zip(ordered, ordered[1:]):
        margin = before.weighted_score - after.weighted_score
        margins.append(margin)
        assert margin >= 0
        assert (
            f"相邻名次加权分差 {before.subject_id}（{before.weighted_score:.4f}）"
            f"与 {after.subject_id}（{after.weighted_score:.4f}）= {margin:.4f}"
        ) in section
    assert abs(sum(margins) - (ordered[0].weighted_score - ordered[-1].weighted_score)) < 1e-9

    # Equal weighted scores fall back to tie_break_key order.
    template = known_scores[0]
    tied = [
        template.model_copy(
            update={
                "subject_id": subject,
                "tie_break_key": key,
                "weighted_score": 0.5,
            }
        )
        for subject, key in (("zz_candidate", "zz_key"), ("aa_candidate", "aa_key"))
    ]
    recommendation = result.recommendation.model_copy(update={"soft_scores": tied})
    tie_lines = _score_sensitivity_lines(recommendation)
    assert any(
        "相邻名次加权分差 aa_candidate（0.5000）与 zz_candidate（0.5000）= 0.0000" in line
        for line in tie_lines
    )
    # A single known score cannot have an adjacent-rank margin.
    single = result.recommendation.model_copy(
        update={"soft_scores": [known_scores[0]]}
    )
    single_lines = _score_sensitivity_lines(single)
    assert any("仅有 1 个已知加权分的候选" in line for line in single_lines)
