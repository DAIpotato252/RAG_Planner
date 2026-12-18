"""阶段 6 可复现体验路径演示（路径 A / 路径 B / stale 语义）。

在项目根目录运行：:

    .\\.venv\\Scripts\\python.exe -X utf8 docs\\demo_stage6.py

脚本只使用临时目录里的 SQLite 数据库与夹具副本，不会改动 ``data/`` 或
``tests/fixtures/``。价格一律来自 ``tests/fixtures/stage6/test_only_catalogs``
（report 中带 ``test_only`` 标记），正式 ``catalogs/pricing.yaml`` 仍为空。

路径 A：企业输入（case_09 default）→ 负载/文档换算 → 成本（含 unit_request / unit_task
        口径）与软评分 → 三档对比 → JSON/HTML 导出（并经报告 API 下载）→ 固定 CLI 复算；
        A2 用 case_01 + 显式已知工作量与 test-only 价格演示预算判定：硬上限满足 /
        区间跨界 / 软上限超支（软上限不排除候选）。
路径 B：成本数据不完整/预算不可判定的几条边界：
        B1 正式目录无价格 → 回退阶段 3 unknown 不按 0（无预算评估记录，不显示“预算内”）；
        B2 夹具缺少检索单价 → cost_unknown 预算判定（未证明满足）；
        B3 硬预算 0 上限 → no_solution；
        B4 预算与外部服务授权为 unknown → 条件化方案与人工确认；
        B5 成本已知但月度预算 unknown → budget_unknown（未证明满足，不按 0/无限预算）。
路径 C：同一 trace 先后生成两个快照报告 → 旧报告 stale；列表默认排除 /
        include_stale=true 包含；download/manifest 过期默认 409 report_stale，
        allow_stale=true 放行并带 X-Report-Stale / X-Report-Freshness 头。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.db.init_db import init_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.schemas.common import ValueStatus  # noqa: E402
from app.schemas.company_profile import CompanyProfile  # noqa: E402
from app.schemas.report import Report  # noqa: E402
from app.schemas.workload_profile import (  # noqa: E402
    DerivedEstimate,
    ValueRange,
    WorkloadProfileResult,
)
from app.services.case_loader import load_case_bundle  # noqa: E402
from app.services.catalog_loader import (  # noqa: E402
    build_catalog_snapshot,
    load_architectures,
    load_catalogs,
    load_rule_catalogs,
)
from app.services.profile_store import save_company_profile  # noqa: E402
from app.services.recommendation_engine import build_recommendation  # noqa: E402
from app.services.report_engine import build_report  # noqa: E402
from app.services.report_export import (  # noqa: E402
    build_exports,
    is_test_only_catalog_content,
)
from app.services.report_store import generate_and_save_report  # noqa: E402
from app.services.workload_profiling import profile_company_profile  # noqa: E402

FIXTURE_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
REPORT_CREATED_AT = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)
SNAPSHOT_CREATED_AT = "2026-12-16T00:00:00Z"


def _profile(case_id: str, variant_id: str = "default"):
    bundle = load_case_bundle(case_id)
    return next(v.input for v in bundle.variants if v.variant_id == variant_id)


def _test_only_snapshot(profile, snapshot_id: str = "stage6-demo-test-snapshot"):
    return build_catalog_snapshot(
        FIXTURE_ROOT,
        snapshot_id=snapshot_id,
        created_at=SNAPSHOT_CREATED_AT,
        trace_id=profile.trace_id,
    )


def _known(estimate: DerivedEstimate, lower: float, upper: float) -> DerivedEstimate:
    data = estimate.model_dump()
    data["value_status"] = "known"
    data["value_range"] = ValueRange(lower=lower, upper=upper).model_dump()
    return DerivedEstimate.model_validate(data)


def _known_workload(profile) -> WorkloadProfileResult:
    """Profiling result with known request/token volumes (demo-only setup).

    Standard cases intentionally leave retrieval / LLM token lines unknown.
    To demonstrate budget verdicts with real test-only prices, this helper
    pins the derived quantities to explicit known values; it never changes
    catalog files or the standard case JSON.
    """

    workload = profile_company_profile(profile)
    request_volume = workload.request_volume.model_copy(
        update={"monthly_requests": _known(workload.request_volume.monthly_requests, 1000, 1000)}
    )
    tokens = workload.tokens.model_copy(
        update={
            "monthly_input_tokens": _known(
                workload.tokens.monthly_input_tokens, 1_000_000, 1_000_000
            ),
            "monthly_output_tokens": _known(
                workload.tokens.monthly_output_tokens, 100_000, 100_000
            ),
        }
    )
    return WorkloadProfileResult.model_validate(
        workload.model_copy(
            update={"request_volume": request_volume, "tokens": tokens}
        ).model_dump(mode="json")
    )


def _with_budget(profile, **updates) -> CompanyProfile:
    prefs = profile.budget_preferences
    one_time = updates.pop("one_time_budget", prefs.one_time_budget)
    monthly = updates.pop("monthly_budget", prefs.monthly_budget)
    if isinstance(one_time, tuple):
        one_time = prefs.one_time_budget.model_copy(
            update={
                "preset": None,
                "lower": one_time[0],
                "upper": one_time[1],
                "lower_inclusive": True,
                "upper_inclusive": True,
            }
        )
    if isinstance(monthly, tuple):
        monthly = prefs.monthly_budget.model_copy(
            update={
                "preset": None,
                "lower": monthly[0],
                "upper": monthly[1],
                "lower_inclusive": True,
                "upper_inclusive": True,
            }
        )
    preferences = prefs.model_copy(
        update={"one_time_budget": one_time, "monthly_budget": monthly, **updates}
    )
    return CompanyProfile.model_validate(
        profile.model_copy(update={"budget_preferences": preferences}).model_dump(
            mode="json"
        )
    )


def _unknown_monthly_budget(profile) -> CompanyProfile:
    prefs = profile.budget_preferences
    monthly = prefs.monthly_budget.model_copy(
        update={
            "value_status": ValueStatus.UNKNOWN,
            "preset": None,
            "lower": None,
            "upper": None,
            "lower_inclusive": False,
            "upper_inclusive": False,
        }
    )
    preferences = prefs.model_copy(update={"monthly_budget": monthly})
    return CompanyProfile.model_validate(
        profile.model_copy(update={"budget_preferences": preferences}).model_dump(
            mode="json"
        )
    )


def _range_text(bounds: dict) -> str:
    if bounds.get("value_status") != "known":
        return "unknown（未估算/未知，不按 0）"
    currency = (bounds.get("currency") or {}).get("code", "")
    return f"{bounds['lower']}–{bounds['upper']} {currency}"


def _budget_text(assessments: list[dict]) -> str:
    if not assessments:
        return "无评估记录（未执行预算判定；不视为满足，也不按 0 计算）"
    parts = []
    for item in assessments:
        kind = "硬上限" if item["is_hard_cap"] else "软上限"
        parts.append(
            f"{item['name']}[{kind}/{item['period']}] 预算 {_range_text(item['budget'])} "
            f"vs 成本 {_range_text(item['cost'])} → status={item['status']} "
            f"satisfied={item['satisfied']} overspend_risk={item['overspend_risk']}"
        )
    return "；".join(parts)


def _print_unit_costs(cost: dict, prefix: str = "  ") -> None:
    request = cost.get("unit_request")
    request_basis = cost.get("unit_request_basis") or {}
    basis_text = request_basis.get("basis") or "缺少每月请求量输入"
    if request is None:
        print(f"{prefix}单位请求成本：未估算（{basis_text}；不按 0 计算）")
    elif request.get("value_status") == "known":
        print(
            f"{prefix}单位请求成本：{_money_period({'amount': request})}/请求；"
            f"口径={basis_text}（{request_basis.get('lower')}–{request_basis.get('upper')} "
            f"{request_basis.get('unit')}）"
        )
    else:
        print(
            f"{prefix}单位请求成本：unknown（{basis_text}；value_status=unknown，"
            "不按 0 计算）"
        )
    task = cost.get("unit_task")
    task_basis = cost.get("unit_task_basis")
    if task is None:
        print(
            f"{prefix}单位任务成本：未估算（unknown；本阶段 profile/wizard 未提供每月"
            "成功任务量输入，不按 0 计算）"
        )
    elif task.get("value_status") == "known":
        print(
            f"{prefix}单位任务成本：{_money_period({'amount': task})}/成功任务；"
            f"口径={json.dumps(task_basis, ensure_ascii=False)}"
        )
    else:
        print(f"{prefix}单位任务成本：unknown（value_status=unknown，不按 0 计算）")


def _report_with_test_only_prices(profile, *, report_id: str):
    """Build a report with known workload and test-only prices (no DB needed)."""

    workload = _known_workload(profile)
    snapshot = _test_only_snapshot(profile, f"stage6-demo-{report_id}-snapshot")
    result = build_recommendation(
        profile, catalog_snapshot=snapshot, workload=workload
    )
    report = build_report(
        profile,
        result,
        rule_catalogs=load_rule_catalogs(),
        architectures=load_architectures(),
        catalogs=snapshot.catalogs,
        engine_catalog_snapshot=snapshot,
        workload=workload,
        created_at=REPORT_CREATED_AT,
        report_id=report_id,
    )
    return result, report


def _money_period(period: dict) -> str:
    amount = period["amount"]
    if amount["value_status"] != "known":
        return (
            f"unknown(status={amount['value_status']}, "
            f"lower={amount['lower']}, upper={amount['upper']})"
        )
    return f"{amount['lower']}–{amount['upper']} {amount['currency']['code']}"


def path_a(out_dir: Path) -> None:
    db_path = out_dir / "path_a.sqlite"
    init_db(db_path)
    profile = _profile("case_09_unknown_boundary_public_api")
    save_company_profile(db_path, profile)

    workload = profile_company_profile(profile)
    workload_data = workload.model_dump(mode="json")

    snapshot = _test_only_snapshot(profile)
    record = generate_and_save_report(
        db_path,
        profile.trace_id,
        engine_catalog_snapshot=snapshot,
        created_at=REPORT_CREATED_AT,
    )
    report = Report.model_validate(record["report"])
    data = report.model_dump(mode="json")

    print("== 路径 A：企业输入 → 负载估算 → 成本/评分 → 三档 → 导出 → 复算 ==")
    print(
        f"trace_id={profile.trace_id} 项目={profile.project.project_name} 案例=case_09(default)"
    )
    documents = workload_data.get("documents") or {}
    page_range = ((documents.get("page_count") or {}).get("manual") or {}).get(
        "value_range"
    )
    print(
        "负载/文档换算："
        f"doc_pages={json.dumps(page_range, ensure_ascii=False)}，"
        f"tokens_keys={sorted((workload_data.get('tokens') or {}))}，"
        f"formula_registry_version={workload_data.get('formula_registry_version')}"
    )
    print(f"payload 摘要：sections={sorted(workload_data)}")

    cost = data["cost_summary"]
    print(
        f"成本：status={cost['status']} currency={cost['currency']} "
        f"one_time={_money_period(cost['one_time'])} monthly={_money_period(cost['monthly'])}"
    )
    print(
        f"  成本快照 cost_snapshot_id={cost['cost_snapshot_id']} "
        f"price_snapshot_id={cost['price_snapshot_id']} formula={cost['formula_id']}@{cost['formula_version']}"
    )
    print(f"  成本预算判定：{_budget_text(cost['budget_assessments'])}")
    _print_unit_costs(cost)
    for item in cost["cost_items"] or []:
        print(f"  - {item['item_id']}: {_money_period({'amount': item['amount']})} | basis={item['basis']}")
    for tier in data["tiers"]:
        solution = tier["solution"]
        if solution is not None and solution.get("cost_estimate"):
            estimate = solution["cost_estimate"]
            print(
                f"  方案成本[{tier['tier']}] status={estimate['status']} "
                f"one_time={_money_period(estimate['one_time'])} "
                f"monthly={_money_period(estimate['monthly'])}"
            )
            print(
                f"    预算判定：{_budget_text(estimate['budget_assessments'])}"
            )
    # case_09：月请求量/Token 量/成本均 unknown；预算按 cost_unknown 处理，不按 0、不视为满足。
    assert cost["status"] == "unknown"
    assert cost["budget_assessments"] and all(
        assessment["status"] == "cost_unknown"
        and assessment["satisfied"] is False
        and assessment["overspend_risk"] is True
        for assessment in cost["budget_assessments"]
    )
    assert cost["unit_request"] is not None
    assert cost["unit_request"]["value_status"] == "unknown"
    assert cost["unit_task"] is None

    print("软评分：")
    for score in data["soft_scores"]:
        dims = {d["dimension"]: (d["value_status"], d["score"], d["weight"]) for d in score["dimensions"]}
        print(
            f"  - {score['subject_id']}: value_status={score['value_status']} "
            f"weighted_score={score['weighted_score']} tie_break_key={score['tie_break_key']}"
        )
        print(f"    preference_order={score['preference_order']} dimensions={dims}")

    print("三档对比：")
    for tier in data["tiers"]:
        solution = tier["solution"]
        if solution is None:
            print(f"  - {tier['tier']}: {tier['status']}；not_generated_reason={tier['not_generated_reason'][:60]}...")
        else:
            print(
                f"  - {tier['tier']}: {tier['status']}；template={solution['architecture_template_id']}；"
                f"summary={solution['summary'][:60]}"
            )
    print(
        f"不可确定/待确认：unknowns={len(data['unknowns'])} confirmations={len(data['confirmations'])} "
        f"missing_information={len(data['missing_information'])}"
    )
    print(f"排除项={[(item.get('architecture_template_id'), item.get('rule_id')) for item in data['excluded_options']]}")

    print("导出：")
    artifacts = build_exports(report)
    for fmt in ("json", "html"):
        artifact = artifacts[fmt]
        out_path = out_dir / artifact.filename
        out_path.write_bytes(artifact.content)
        print(
            f"  {fmt}: file={artifact.filename} bytes={len(artifact.content)} "
            f"sha256={hashlib.sha256(artifact.content).hexdigest()} "
            f"export_id={artifact.manifest.export_id} test_only={artifact.manifest.test_only}"
        )

    settings = Settings(db_path=db_path, log_level="WARNING", env="test", project_root=ROOT)
    with TestClient(create_app(settings)) as client:
        json_resp = client.get(f"/api/v1/reports/{report.id}/download", params={"format": "json"})
        html_resp = client.get(f"/api/v1/reports/{report.id}/download", params={"format": "html"})
        manifest_resp = client.get(f"/api/v1/reports/{report.id}/manifest", params={"format": "html"})
        print(
            f"  报告 API：download json={json_resp.status_code} html={html_resp.status_code} "
            f"manifest={manifest_resp.status_code} "
            f"json_digest_matches={json_resp.content == artifacts['json'].content} "
            f"html_digest_matches={html_resp.content == artifacts['html'].content}"
        )
        assert json_resp.status_code == html_resp.status_code == manifest_resp.status_code == 200
        assert json_resp.content == artifacts["json"].content
        assert html_resp.content == artifacts["html"].content

    print("固定 CLI 复算：")
    command = [
        sys.executable,
        "-X",
        "utf8",
        "-m",
        "app.cli.recompute",
        "--report-id",
        report.id,
        "--db-path",
        str(db_path),
    ]
    completed = subprocess.run(
        command, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=300
    )
    payload = json.loads(completed.stdout)
    print(f"  command={' '.join(command[-4:])}")
    print(
        f"  exit={completed.returncode} status={payload['status']} "
        f"compared_field_count={payload['compared_field_count']} "
        f"digests_equal={payload['report_digest'] == payload['recomputed_digest']}"
    )
    print(
        f"  ignored_fields={[item['path'] for item in payload['ignored_fields']]} "
        f"test_only={payload['test_only']} cost_snapshot_id={payload['cost_snapshot_id']}"
    )
    assert completed.returncode == 0
    assert payload["status"] == "matched"
    assert payload["differences"] == []


def path_a_budget_demos(out_dir: Path) -> None:
    """预算判定演示：硬上限满足 / 硬上限跨界 / 软上限超支。"""

    print(
        "\n== 路径 A 补充：预算判定（case_01 + 显式已知工作量 + test-only 价格）=="
    )
    base = _profile("case_01_low_risk_low_load_low_budget")
    scenarios = [
        (
            "A2-hard-within",
            "硬上限满足",
            _with_budget(
                base,
                one_time_budget=(100.0, 200.0),
                monthly_budget=(2000.0, 3000.0),
            ),
        ),
        (
            "A2-hard-cross",
            "硬上限区间跨界",
            _with_budget(
                base,
                one_time_budget=(100.0, 200.0),
                monthly_budget=(0.0, 5000.0),
            ),
        ),
        (
            "A2-hard-exceed",
            "硬上限超预算",
            _with_budget(
                base,
                one_time_budget=(100.0, 200.0),
                monthly_budget=(100.0, 200.0),
            ),
        ),
        (
            "A2-soft-overspend",
            "软上限超支（保留候选并标记风险）",
            _with_budget(
                base,
                budget_is_hard_cap=False,
                one_time_budget=(100.0, 200.0),
                monthly_budget=(100.0, 200.0),
            ),
        ),
    ]
    for label, title, profile in scenarios:
        result, report = _report_with_test_only_prices(
            profile, report_id=f"report-demo-{label}"
        )
        solutions = [
            tier.solution
            for tier in result.recommendation.tiers
            if tier.solution is not None
        ]
        assert solutions
        estimate = solutions[0].cost_estimate
        assessments = {
            item.name: item for item in estimate.budget_assessments
        }
        report_assessments = report.cost_summary.budget_assessments if report.cost_summary else []
        excluded_budget = [
            option
            for option in result.recommendation.excluded_options
            if option.reason_code.value == "budget_exceeded"
        ]
        print(f"[{label}] {title}；profile={profile.trace_id}")
        print(
            f"  月度成本：{_money_period(estimate.monthly.model_dump(mode='json'))}；"
            f"一次性：{_money_period(estimate.one_time.model_dump(mode='json'))}；"
            f"status={estimate.status.value}"
        )
        print(f"  推荐方案预算判定：{_budget_text(estimate.model_dump(mode='json')['budget_assessments'])}")
        print(f"  报告预算判定：{_budget_text([a.model_dump(mode='json') for a in report_assessments])}")
        print(
            f"  生成方案数={len(solutions)} report.status={report.status.value} "
            f"budget_exceeded 排除数={len(excluded_budget)}"
        )
        assert report_assessments, "report cost_summary should carry budget assessments"
        if label == "A2-hard-within":
            for item in assessments.values():
                assert item.status.value == "within"
                assert item.satisfied is True
                assert item.overspend_risk is False
                assert item.is_hard_cap is True
        elif label == "A2-hard-cross":
            monthly = assessments["monthly_budget"]
            assert monthly.is_hard_cap is True
            assert monthly.status.value == "crosses"
            assert monthly.satisfied is False
            assert monthly.overspend_risk is True
        elif label == "A2-hard-exceed":
            monthly = assessments["monthly_budget"]
            assert monthly.is_hard_cap is True
            assert monthly.status.value == "exceeds"
            assert monthly.satisfied is False
            assert monthly.overspend_risk is True
        else:
            monthly = assessments["monthly_budget"]
            assert monthly.is_hard_cap is False
            assert monthly.status.value == "exceeds"
            assert monthly.satisfied is False
            assert monthly.overspend_risk is True
            assert not excluded_budget, "soft budget must not exclude candidates"


def _incomplete_fixture_copy(out_dir: Path) -> Path:
    catalog_root = out_dir / "incomplete_catalogs"
    shutil.copytree(FIXTURE_ROOT, catalog_root)
    pricing = catalog_root / "catalogs" / "pricing.yaml"
    lines = pricing.read_text(encoding="utf-8").splitlines(keepends=True)
    kept: list[str] = []
    skip = False
    for line in lines:
        if line.strip() == "- id: stage6-test-retrieval-requests":
            skip = True
            continue
        if skip and line.startswith("  - id:"):
            skip = False
        if not skip:
            kept.append(line)
    pricing.write_text("".join(kept), encoding="utf-8")
    return catalog_root


def _report_for_production(db_path: Path, profile, *, report_id: str) -> Report:
    workload = profile_company_profile(profile)
    result = build_recommendation(profile, workload=workload)
    from app.services.catalog_loader import load_architectures, load_catalogs, load_rule_catalogs

    return build_report(
        profile,
        result,
        rule_catalogs=load_rule_catalogs(),
        architectures=load_architectures(),
        catalogs=load_catalogs(),
        engine_catalog_snapshot=None,
        workload=workload,
        created_at=REPORT_CREATED_AT,
        report_id=report_id,
    )


def path_b(out_dir: Path) -> None:
    print("\n== 路径 B：成本数据不完整 / 未知 / 预算边界 ==")
    settings_db = out_dir / "path_b.sqlite"
    init_db(settings_db)

    # B1: 正式目录无价格 → unknown 不按 0。
    profile_b1 = _profile("case_01_low_risk_low_load_low_budget")
    save_company_profile(settings_db, profile_b1)
    record_b1 = generate_and_save_report(
        settings_db,
        profile_b1.trace_id,
        created_at=REPORT_CREATED_AT,
    )
    report_b1 = Report.model_validate(record_b1["report"])
    b1 = report_b1.model_dump(mode="json")
    print("[B1] 正式 catalogs 无价格（case_01 default）")
    print(
        f"  report.status={b1['status']} cost_summary.status={b1['cost_summary']['status']} "
        f"one_time={_money_period(b1['cost_summary']['one_time'])} "
        f"monthly={_money_period(b1['cost_summary']['monthly'])}"
    )
    print(
        f"  test_only={is_test_only_catalog_content(record_b1['report']['catalog_snapshot']['content'])} "
        f"soft_scores={len(b1['soft_scores'])} unknowns={len(b1['unknowns'])} "
        f"missing_information={len(b1['missing_information'])}"
    )
    print(
        f"  预算判定：{_budget_text(b1['cost_summary']['budget_assessments'])}"
        "（正式目录无已知价格 → 阶段 6 成本/评分整体回退阶段 3）"
    )
    _print_unit_costs(b1["cost_summary"])
    assert b1["cost_summary"]["status"] == "unknown"
    assert b1["cost_summary"]["monthly"]["amount"]["lower"] is None
    assert b1["cost_summary"]["monthly"]["amount"]["upper"] is None
    assert b1["cost_summary"]["one_time"]["amount"]["lower"] is None
    assert b1["cost_summary"]["budget_assessments"] == []
    assert b1["cost_summary"]["unit_request"] is None
    assert b1["cost_summary"]["unit_task"] is None
    assert all("预算内" not in s["content_markdown"] for s in b1["sections"])
    assert any("无评估记录" in s["content_markdown"] for s in b1["sections"])

    # B2: test-only 夹具缺少检索单价 → 部分项未知、汇总 unknown。
    profile_b2 = _profile("case_01_low_risk_low_load_low_budget", "default")
    db_b2 = out_dir / "path_b2.sqlite"
    init_db(db_b2)
    save_company_profile(db_b2, profile_b2)
    catalog_root = _incomplete_fixture_copy(out_dir)
    snapshot_b2 = build_catalog_snapshot(
        catalog_root,
        snapshot_id="stage6-demo-incomplete-snapshot",
        created_at=SNAPSHOT_CREATED_AT,
        trace_id=profile_b2.trace_id,
    )
    record_b2 = generate_and_save_report(
        db_b2,
        profile_b2.trace_id,
        engine_catalog_snapshot=snapshot_b2,
        created_at=REPORT_CREATED_AT,
    )
    b2 = record_b2["report"]
    cost_b2 = b2["cost_summary"]
    unknown_items = [i for i in (cost_b2["cost_items"] or []) if i["amount"]["value_status"] != "known"]
    print("[B2] test-only 夹具移除 `stage6-test-retrieval-requests` 单价（case_01 default）")
    print(
        f"  report.status={b2['status']} cost_summary.status={cost_b2['status']} "
        f"one_time={_money_period(cost_b2['one_time'])} monthly={_money_period(cost_b2['monthly'])}"
    )
    print(f"  unknown cost items={len(unknown_items)} of {len(cost_b2['cost_items'] or [])}")
    print(
        "  注：cost_summary.status=unknown 时，按 CostEstimate 契约 cost_items 金额统一为 "
        "unknown；逐行已知值仍保留在成本快照的 lines 中。"
    )
    for item in unknown_items[:2]:
        print(
            f"    - {item['item_id']} amount={item['amount']['value_status']} "
            f"lower={item['amount']['lower']} upper={item['amount']['upper']} basis={item['basis']}"
        )
    print(
        "  soft_scores="
        + str([(s["subject_id"], s["value_status"], s["weighted_score"]) for s in b2["soft_scores"]][:2])
        + " ..."
    )
    print(f"  confirmations={len(b2['confirmations'])} missing_information={len(b2['missing_information'])}")
    print(f"  成本预算判定：{_budget_text(cost_b2['budget_assessments'])}")
    tier_budgets = [
        (
            tier["tier"],
            _budget_text(
                (tier["solution"]["cost_estimate"]["budget_assessments"])
                if tier["solution"] is not None
                else []
            ),
        )
        for tier in b2["tiers"]
    ]
    for tier_name, budget_text in tier_budgets:
        print(f"  方案预算判定[{tier_name}]：{budget_text}")
    assert cost_b2["status"] == "unknown"
    assert unknown_items
    assert all(item["amount"]["lower"] is None and item["amount"]["upper"] is None for item in unknown_items)
    assert any("not priced" in item["basis"] for item in unknown_items)
    assert all(s["weighted_score"] is None for s in b2["soft_scores"])
    assert cost_b2["budget_assessments"] and all(
        a["status"] == "cost_unknown"
        and a["satisfied"] is False
        and a["overspend_risk"] is True
        for a in cost_b2["budget_assessments"]
    )
    assert all("预算内" not in s["content_markdown"] for s in b2["sections"])

    # B3: 硬预算 0 上限 → 无合适方案。
    profile_b3 = _profile("case_10_hard_budget_or_missing_info", "hard_budget_no_candidate")
    db_b3 = out_dir / "path_b3.sqlite"
    init_db(db_b3)
    save_company_profile(db_b3, profile_b3)
    report_b3 = _report_for_production(db_path=db_b3, profile=profile_b3, report_id="report-demo-b3")
    b3 = report_b3.model_dump(mode="json")
    print("[B3] case_10 hard_budget_no_candidate（一次性/月度预算 0、hard_cap=true）")
    print(
        f"  report.status={b3['status']} no_solution_present={b3['no_solution'] is not None} "
        f"reasons={len(b3['no_solution']['reasons'])} "
        f"minimum_viable_tier={b3['minimum_viable_tier']} tiers="
        f"{[(t['tier'], t['status']) for t in b3['tiers']]}"
    )
    assert b3["status"] == "no_solution"
    assert b3["no_solution"] is not None
    assert any(
        reason["reason_code"] == "budget_exceeded"
        for reason in b3["no_solution"]["reasons"]
    )
    assert all(t["solution"] is None for t in b3["tiers"])

    # B4: 预算/外部服务授权为 unknown → 条件化，不当作 0 或无限预算。
    profile_b4 = _profile("case_10_hard_budget_or_missing_info", "severe_missing_information")
    db_b4 = out_dir / "path_b4.sqlite"
    init_db(db_b4)
    save_company_profile(db_b4, profile_b4)
    report_b4 = _report_for_production(db_path=db_b4, profile=profile_b4, report_id="report-demo-b4")
    b4 = report_b4.model_dump(mode="json")
    print("[B4] case_10 severe_missing_information（预算与外部服务授权 unknown）")
    print(
        f"  report.status={b4['status']} no_solution_present={b4['no_solution'] is not None} "
        f"confirmations={len(b4['confirmations'])} missing_information={len(b4['missing_information'])}"
    )
    budget_messages = [c["message"] for c in b4["confirmations"] if "预算" in c["message"]]
    for message in budget_messages[:1]:
        print(f"  预算待确认：{message}")
    assert b4["status"] == "no_solution"
    assert b4["no_solution"] is not None
    assert any("不得当作 0 或无限预算" in c["message"] for c in b4["confirmations"])
    assert any("外部服务授权" in c["message"] for c in b4["confirmations"])
    print("  预算判定：no_solution 无成本估算，不显示“预算内”；unknown 预算仅作待确认。")
    assert b4["cost_summary"] is None
    assert all("预算内" not in s["content_markdown"] for s in b4["sections"])

    # B5: 成本已知、预算金额 unknown → budget_unknown（不按 0/无限预算、不视为满足）。
    profile_b5 = _unknown_monthly_budget(
        _with_budget(
            _profile("case_01_low_risk_low_load_low_budget"),
            one_time_budget=(100.0, 200.0),
        )
    )
    result_b5, report_b5 = _report_with_test_only_prices(
        profile_b5, report_id="report-demo-b5-unknown-budget"
    )
    b5 = report_b5.model_dump(mode="json")
    b5_solution = next(
        tier.solution for tier in result_b5.recommendation.tiers if tier.solution is not None
    )
    b5_assessments = {
        item["name"]: item
        for item in b5_solution.cost_estimate.model_dump(mode="json")["budget_assessments"]
    }
    print("[B5] case_01 + 已知工作量/测试价；一次性预算 100–200、月度预算 unknown")
    print(
        f"  成本 status={b5['cost_summary']['status']}；"
        f"预算判定：{_budget_text(b5['cost_summary']['budget_assessments'])}"
    )
    print(
        "  待确认："
        + str(
            any(c["code"] == "unknown_budget_boundary_confirmation" for c in b5["confirmations"])
        )
    )
    assert b5_assessments["one_time_budget"]["status"] == "within"
    assert b5_assessments["one_time_budget"]["satisfied"] is True
    monthly_unknown = b5_assessments["monthly_budget"]
    assert monthly_unknown["status"] == "budget_unknown"
    assert monthly_unknown["budget"]["value_status"] == "unknown"
    assert monthly_unknown["budget"]["lower"] is None
    assert monthly_unknown["budget"]["upper"] is None
    assert monthly_unknown["satisfied"] is False
    assert monthly_unknown["overspend_risk"] is True
    assert any(
        c["code"] == "unknown_budget_boundary_confirmation"
        for c in b5["confirmations"]
    )
    assert all("预算内" not in s["content_markdown"] for s in b5["sections"])


def stale_semantics(out_dir: Path) -> None:
    """确认旧报告 stale 语义：列表默认排除、过期下载/清单需 allow_stale=true。"""

    print("\n== 路径 C：旧报告 stale 语义（列表 / download / manifest）==")
    db_path = out_dir / "path_c_stale.sqlite"
    init_db(db_path)
    profile = _profile("case_01_low_risk_low_load_low_budget")
    save_company_profile(db_path, profile)
    first = generate_and_save_report(
        db_path,
        profile.trace_id,
        engine_catalog_snapshot=_test_only_snapshot(profile, "stage6-demo-stale-1"),
        created_at=REPORT_CREATED_AT,
    )
    second = generate_and_save_report(
        db_path,
        profile.trace_id,
        engine_catalog_snapshot=_test_only_snapshot(profile, "stage6-demo-stale-2"),
        created_at=REPORT_CREATED_AT + timedelta(minutes=1),
    )
    assert first["report_id"] != second["report_id"]
    assert first["freshness"]["stale"] is False

    settings = Settings(
        db_path=db_path, log_level="WARNING", env="test", project_root=ROOT
    )
    with TestClient(create_app(settings)) as client:
        default_list = client.get(
            "/api/v1/reports", params={"trace_id": profile.trace_id}
        )
        full_list = client.get(
            "/api/v1/reports",
            params={"trace_id": profile.trace_id, "include_stale": "true"},
        )
        default_items = default_list.json()["reports"]
        full_items = full_list.json()["reports"]
        print(
            f"  GET /reports 默认：{[item['report_id'] for item in default_items]} "
            f"（只含最新报告）"
        )
        print(
            "  GET /reports include_stale=true："
            + str(
                [
                    (item["report_id"], item["freshness"]["stale"], item["freshness"]["stale_reason"])
                    for item in full_items
                ]
            )
        )
        assert [item["report_id"] for item in default_items] == [second["report_id"]]
        assert {item["report_id"] for item in full_items} == {
            first["report_id"],
            second["report_id"],
        }
        stale_item = next(
            item for item in full_items if item["report_id"] == first["report_id"]
        )
        assert stale_item["freshness"]["stale"] is True
        assert stale_item["freshness"]["stale_reason"] == "superseded_by_newer_input"

        stale_id = first["report_id"]
        download_denied = client.get(
            f"/api/v1/reports/{stale_id}/download", params={"format": "json"}
        )
        manifest_denied = client.get(
            f"/api/v1/reports/{stale_id}/manifest", params={"format": "html"}
        )
        download_allowed = client.get(
            f"/api/v1/reports/{stale_id}/download",
            params={"format": "json", "allow_stale": "true"},
        )
        manifest_allowed = client.get(
            f"/api/v1/reports/{stale_id}/manifest",
            params={"format": "html", "allow_stale": "true"},
        )
        print(
            f"  过期报告 {stale_id}：download 无 allow_stale="
            f"{download_denied.status_code}/{download_denied.json()['error']['code']}；"
            f"manifest 无 allow_stale={manifest_denied.status_code}/"
            f"{manifest_denied.json()['error']['code']}"
        )
        allowed_headers = {
            "X-Report-Stale": download_allowed.headers.get("X-Report-Stale"),
            "X-Report-Freshness": download_allowed.headers.get("X-Report-Freshness"),
            "X-Report-Stale-Reason": download_allowed.headers.get("X-Report-Stale-Reason"),
            "Cache-Control": download_allowed.headers.get("Cache-Control"),
        }
        print(
            f"  allow_stale=true：download={download_allowed.status_code} "
            f"manifest={manifest_allowed.status_code} headers={allowed_headers}"
        )
        assert download_denied.status_code == manifest_denied.status_code == 409
        assert download_denied.json()["error"]["code"] == "report_stale"
        assert manifest_denied.json()["error"]["code"] == "report_stale"
        assert download_allowed.status_code == manifest_allowed.status_code == 200
        for response in (download_allowed, manifest_allowed):
            assert response.headers["X-Report-Stale"] == "true"
            assert response.headers["X-Report-Freshness"] == "stale"
            assert response.headers["X-Report-Stale-Reason"] == "superseded_by_newer_input"
            assert response.headers["Cache-Control"] == "no-store"
        assert download_allowed.content == build_exports(
            Report.model_validate(first["report"])
        )["json"].content
        assert manifest_allowed.json()["report_id"] == stale_id
        assert manifest_allowed.json()["test_only"] is True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        default=None,
        help="目录用于存放临时数据库与导出文件（默认新建系统临时目录）。",
    )
    args = parser.parse_args(argv)
    if args.out_dir:
        out_dir = Path(args.out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
    else:
        out_dir = Path(tempfile.mkdtemp(prefix="rag-planner-stage6-demo-"))
    path_a(out_dir)
    path_a_budget_demos(out_dir)
    path_b(out_dir)
    stale_semantics(out_dir)
    print(f"\nDEMO OK（临时目录：{out_dir}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
