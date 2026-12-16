"""Unit tests for JSON/HTML report export, escaping and manifests."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from app.schemas.report import Report
from app.services.case_loader import load_case_bundle
from app.services.catalog_loader import (
    build_catalog_snapshot,
    load_architectures,
    load_catalogs,
    load_rule_catalogs,
)
from app.services.recommendation_engine import build_recommendation
from app.services.report_engine import build_report
from app.services.report_export import (
    build_export_artifact,
    build_exports,
    export_report_html,
    export_report_json,
    report_digest,
    safe_export_filename,
)
from app.services.workload_profiling import profile_company_profile

ROOT = Path(__file__).resolve().parents[2]
STAGE6_TEST_ONLY_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
CREATED_AT = datetime(2026, 12, 16, 1, 2, 3, tzinfo=timezone.utc)
SCRIPT = "<script>alert('xss')</script>"


def _profile():
    bundle = load_case_bundle("case_01_low_risk_low_load_low_budget")
    return next(v.input for v in bundle.variants if v.variant_id == "default")


def _make_report(*, test_only: bool = True) -> Report:
    profile = _profile()
    workload = profile_company_profile(profile)
    if test_only:
        snapshot = build_catalog_snapshot(
            STAGE6_TEST_ONLY_ROOT,
            snapshot_id="stage6-test-snapshot",
            created_at="2026-12-16T00:00:00Z",
            trace_id="report-export-test",
        )
        result = build_recommendation(
            profile, catalog_snapshot=snapshot, workload=workload
        )
        return build_report(
            profile,
            result,
            rule_catalogs=load_rule_catalogs(),
            architectures=load_architectures(),
            catalogs=snapshot.catalogs,
            engine_catalog_snapshot=snapshot,
            workload=workload,
            created_at=CREATED_AT,
        )
    result = build_recommendation(profile, workload=workload)
    return build_report(
        profile,
        result,
        rule_catalogs=load_rule_catalogs(),
        architectures=load_architectures(),
        catalogs=load_catalogs(),
        engine_catalog_snapshot=None,
        workload=workload,
        created_at=CREATED_AT,
    )


def _tampered(report: Report) -> Report:
    doc = report.model_dump(mode="json")
    doc["title"] = SCRIPT + " 项目评估"
    doc["sections"][0]["content_markdown"] = (
        "目录文件名：" + SCRIPT + " 以及其他 <img src=x onerror=alert(2)>"
    )
    doc["sections"][0]["key_points"] = ["<b onmouseover=alert(3)>other</b>"]
    for item in doc["excluded_options"]:
        item["message"] = "其他 " + SCRIPT
        break
    for item in doc["confirmations"]:
        item["message"] = item["message"] + " " + SCRIPT
        break
    for item in doc["missing_information"]:
        if isinstance(item, dict) and "message" in item:
            item["message"] = item["message"] + " " + SCRIPT
            break
    return Report.model_validate(doc)


def test_json_export_is_plain_report_and_revalidates() -> None:
    report = _make_report()
    content = export_report_json(report)
    text = content.decode("utf-8")
    parsed = json.loads(text)
    assert set(parsed) == set(Report.model_fields)
    assert "manifest" not in parsed
    assert "export" not in parsed
    assert Report.model_validate_json(content).model_dump(
        mode="json"
    ) == report.model_dump(mode="json")
    assert text == json.dumps(
        report.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    for section in parsed["sections"]:
        assert "section_code" in section and "content_markdown" in section
    assert parsed["trace_id"] == report.trace_id


def test_json_export_conforms_to_checked_in_report_schema() -> None:
    """The exported JSON must validate against contracts/report.schema.json.

    Pydantic round-tripping alone is not enough: the public report contract is
    the checked-in JSON Schema, so a field/type drift must be caught here.
    """
    schema_path = ROOT / "contracts" / "report.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    report = _make_report()
    exported = json.loads(export_report_json(report))
    validator.validate(exported)

    # Negative controls: a changed type and an unknown top-level field must be
    # rejected by the contract schema (proves the validation has teeth).
    wrong_type = dict(exported)
    wrong_type["title"] = 12345
    assert list(validator.iter_errors(wrong_type))

    extra_field = dict(exported)
    extra_field["not_in_contract"] = "unexpected"
    assert list(validator.iter_errors(extra_field))

    missing_field = dict(exported)
    missing_field.pop("sections")
    assert list(validator.iter_errors(missing_field))


def test_export_manifest_is_a_deterministic_sidecar() -> None:
    report = _make_report()
    artifacts = build_exports(report)
    assert set(artifacts) == {"json", "html"}
    for fmt, artifact in artifacts.items():
        assert artifact.format == fmt
        assert artifact.filename == safe_export_filename(report, fmt)
        assert artifact.filename.endswith("." + fmt)
        assert "/" not in artifact.filename and "\\" not in artifact.filename
        assert artifact.manifest.format.value == fmt
        assert artifact.manifest.report_id == report.id
        assert artifact.manifest.report_digest == report_digest(report)
        assert artifact.manifest.artifact_digest == "sha256:" + hashlib.sha256(
            artifact.content
        ).hexdigest()
        assert artifact.manifest.byte_size == len(artifact.content)
        assert artifact.manifest.trace_id == report.trace_id
        assert artifact.manifest.encoding == "utf-8"
        assert artifact.manifest.test_only is True
        assert artifact.manifest.cost_snapshot_id == report.cost_summary.cost_snapshot_id
        assert artifact.manifest.price_snapshot_id == report.cost_summary.price_snapshot_id
        # The manifest never embeds bytes or report content.
        dumped = artifact.manifest.model_dump(mode="json")
        assert "content" not in dumped and "report" not in dumped
        again = build_export_artifact(report, fmt)
        assert again.manifest == artifact.manifest
        assert again.content == artifact.content
        assert again.manifest.export_id == artifact.manifest.export_id
    # JSON output must not contain the HTML document or vice versa.
    assert b"<!DOCTYPE html>" not in artifacts["json"].content
    assert artifacts["html"].manifest.export_id != artifacts["json"].manifest.export_id


def test_html_escapes_all_dynamic_text() -> None:
    report = _make_report()
    tampered = _tampered(report)
    html_text = export_report_html(tampered).decode("utf-8")
    assert SCRIPT not in html_text
    assert "<img src=x onerror=" not in html_text
    assert "<b onmouseover=" not in html_text
    assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in html_text
    assert "&lt;img src=x onerror=alert(2)&gt;" in html_text
    assert "&lt;b onmouseover=alert(3)&gt;other&lt;/b&gt;" in html_text
    # The Content-Security-Policy forbids scripts entirely.
    assert "default-src 'none'" in html_text
    assert "<meta http-equiv=\"Content-Security-Policy\"" in html_text


def test_html_declares_estimate_sample_and_poc_status() -> None:
    report = _make_report()
    html_text = export_report_html(report).decode("utf-8")
    assert "估算（estimate）" in html_text
    assert "样本实测（sample measured）" in html_text
    assert "PoC 实测（PoC measured）" in html_text
    assert "本阶段未执行 PoC 实测" in html_text
    assert "本报告不含任何 PoC 实测结果" in html_text
    assert "不构成合规认证、供应商报价承诺或上线保证" in html_text
    assert "测试专用夹具（test-only）" in html_text
    for forbidden in (
        "已通过 PoC 实测",
        "PoC 实测通过",
        "已获得合规认证",
        "保证上线",
        "供应商报价承诺有效",
    ):
        assert forbidden not in html_text
    assert report.trace_id in html_text
    assert report.id in html_text
    assert "sections" in html_text or "企业需求摘要" in html_text
    assert len(html_text) > 5000


def test_phase3_report_html_marks_unknown_and_not_test_only() -> None:
    report = _make_report(test_only=False)
    artifact = build_exports(report)["html"]
    html_text = artifact.content.decode("utf-8")
    assert artifact.manifest.test_only is False
    assert "测试专用夹具（test-only）" not in html_text
    assert "unknown" in html_text
    assert "未知" in html_text


def test_export_filename_is_sanitized_and_report_validation_blocks_injection() -> None:
    report = _make_report()
    name = safe_export_filename(report, "json")
    assert name == report.id + ".json"
    with pytest.raises(ValueError):
        safe_export_filename(report, "exe")
    with pytest.raises(ValueError):
        build_export_artifact(report, "pdf")


def test_html_escapes_rendered_budget_assessment_text() -> None:
    """Budget verdict names/messages rendered from helpers must be escaped too."""
    from app.services.report_engine_helpers import format_cost_summary
    from tests.unit.test_recommendation_budget import _with_budget
    from tests.unit.test_report_engine import _budget_report

    profile = _with_budget(
        _profile(),
        one_time_budget=(100.0, 200.0),
        monthly_budget=(2000.0, 3000.0),
    )
    _, report = _budget_report(profile)
    cost = report.cost_summary
    assert cost is not None and cost.budget_assessments
    script_name = "预算" + SCRIPT
    script_message = "说明" + SCRIPT
    tampered_first = cost.budget_assessments[0].model_copy(
        update={"name": script_name, "message": script_message}
    )
    tampered_cost = cost.model_copy(
        update={
            "budget_assessments": [
                tampered_first,
                *cost.budget_assessments[1:],
            ]
        }
    )
    doc = report.model_dump(mode="json")
    doc["cost_summary"] = tampered_cost.model_dump(mode="json")
    for tier in doc["tiers"]:
        solution = tier.get("solution")
        if solution is None:
            continue
        assessments = solution["cost_estimate"]["budget_assessments"]
        assessments[0]["name"] = script_name
        assessments[0]["message"] = script_message
        if tier["tier"] == report.minimum_viable_tier.value:
            solution["cost_estimate"] = tampered_cost.model_dump(mode="json")
    minimum_solution = next(
        tier["solution"]
        for tier in doc["tiers"]
        if tier["tier"] == report.minimum_viable_tier.value
    )
    doc["minimum_plan"] = minimum_solution
    for index in (3, 10):
        doc["sections"][index]["content_markdown"] = "；".join(
            format_cost_summary(tampered_cost)
        )
    tampered = Report.model_validate(doc)
    html_text = export_report_html(tampered).decode("utf-8")
    assert SCRIPT not in html_text
    assert "预算&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in html_text
    assert "说明&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in html_text
    assert "预算判定" in html_text
    assert "预算区间：" in html_text
    assert "成本区间：" in html_text
