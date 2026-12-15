"""Contract tests for the Report output schema (T3).

These tests pin the structure and internal consistency rules of the report
contract.  They do not render HTML and do not evaluate rules or costs.
"""

from __future__ import annotations

import copy
import json

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from app.schemas.common import canonical_json_digest
from app.schemas.company_profile import COMPANY_PROFILE_SCHEMA_ID
from app.schemas.recommendation import RECOMMENDATION_SCHEMA_ID
from app.schemas.report import (
    REPORT_SCHEMA_ID,
    SECTION_DEFAULT_TITLES,
    SECTION_ORDER,
    DerivedParameter,
    Report,
    ReportDisplay,
    ReportSection,
    ReportUnknown,
    ReportVersionStamp,
    export_report_schema,
)
from tests.contracts import output_contract_builders as b


REPORT_STATUSES = [
    ("recommended", "complete", 3),
    ("partial", "partial_with_rationale", 2),
    ("no_suitable_solution", "no_solution", 0),
    ("blocked_by_hard_conflict", "blocked_by_hard_conflict", 0),
]


def payload(rec_status: str = "recommended", **kwargs) -> dict:
    return b.make_report(rec_status, **kwargs).model_dump(mode="json")


def parse(data: dict) -> Report:
    return Report.model_validate(data)


def invalid(data: dict, fragment: str | None = None) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Report.model_validate(data)
    if fragment is not None:  # type: ignore[union-attr]
        assert fragment in str(excinfo.value)


# ---------------------------------------------------------------------------
# Valid reports, status mapping, round-trip
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("profile_name", ["minimal", "full"])
@pytest.mark.parametrize("rec_status,report_status,generated_count", REPORT_STATUSES)
def test_report_statuses_validate(rec_status, report_status, generated_count, profile_name):
    report = b.make_report(rec_status, profile_name=profile_name)
    data = report.model_dump(mode="json")
    assert report.status.value == report_status
    generated = [tier for tier in report.tiers if tier.status.value == "generated"]
    assert len(generated) == generated_count
    if generated_count:
        assert report.minimum_viable_tier is not None
        assert report.minimum_plan is not None
        assert report.cost_summary == report.minimum_plan.cost_estimate
        assert report.recalculation is not None
        assert report.no_solution is None
        assert report.poc_validation_steps
    else:
        assert report.minimum_viable_tier is None
        assert report.minimum_plan is None
        assert report.cost_summary is None
        assert report.recalculation is None
        assert report.no_solution is not None
        assert report.poc_validation_steps == []
    assert [tier.tier.value for tier in report.tiers] == [
        "economic",
        "balanced",
        "high_quality",
    ]
    assert [section.section_code for section in report.sections] == [
        code.value for code in SECTION_ORDER
    ]
    assert [section.display_order for section in report.sections] == list(range(1, 14))
    assert parse(data).model_dump(mode="json") == data


def test_partial_report_without_economic_uses_balanced_as_minimum_viable():
    report = b.make_report("partial", generated_tiers=["balanced", "high_quality"])
    assert report.minimum_viable_tier.value == "balanced"
    assert report.minimum_plan is not None
    assert report.minimum_plan == report.tiers[1].solution
    assert report.cost_summary == report.tiers[1].solution.cost_estimate


def test_partial_report_with_single_generated_tier_validates():
    report = b.make_report("partial", generated_tiers=["economic"])
    generated = [tier for tier in report.tiers if tier.status.value == "generated"]
    assert len(generated) == 1
    assert report.minimum_viable_tier.value == "economic"
    assert report.minimum_plan == report.tiers[0].solution
    Report.model_validate(report.model_dump(mode="json"))


def test_complete_report_minimum_viable_tier_is_economic():
    report = b.make_report("recommended")
    assert report.minimum_viable_tier.value == "economic"
    assert report.minimum_plan == report.tiers[0].solution


def test_report_round_trip_all_statuses():
    for rec_status, _, _ in REPORT_STATUSES:
        report = b.make_report(rec_status)
        dumped = report.model_dump(mode="json")
        text = json.dumps(dumped, ensure_ascii=False, indent=2)
        again = Report.model_validate_json(text)
        assert again == report
        assert again.model_dump(mode="json") == dumped
        assert parse(dumped) == report
        assert Report.model_validate(dumped).model_dump(mode="json") == dumped
        # Repeated validation of the same input is deterministic and never
        # mutates the caller's data.
        input_copy = copy.deepcopy(dumped)
        assert Report.model_validate(input_copy) == report
        assert input_copy == dumped
        assert canonical_json_digest(
            report.input_snapshot.profile
        ) == report.input_snapshot.canonical_sha256


def test_report_json_schema_accepts_valid_reports_for_all_statuses():
    schema = export_report_schema()
    validator = Draft202012Validator(schema)
    for profile_name in ("minimal", "full"):
        for rec_status, _, _ in REPORT_STATUSES:
            data = payload(rec_status, profile_name=profile_name)
            errors = list(validator.iter_errors(data))
            assert errors == [], [error.message for error in errors]
    unknown_cost = payload("recommended", cost_status="unknown")
    assert list(validator.iter_errors(unknown_cost)) == []


def test_report_json_schema_rejects_structural_violations():
    schema = export_report_schema()
    validator = Draft202012Validator(schema)
    bad = payload()
    del bad["input_snapshot"]
    assert list(validator.iter_errors(bad))
    bad = payload()
    bad["status"] = "done"
    assert list(validator.iter_errors(bad))
    bad = payload()
    bad["sections"][0]["section_code"] = "unknown_section"
    assert list(validator.iter_errors(bad))
    bad = payload()
    bad["display"]["html_escape_required"] = False
    assert list(validator.iter_errors(bad))
    bad = payload()
    bad["extra"] = True
    assert list(validator.iter_errors(bad))
    bad = payload()
    bad["confirmations"][0]["status"] = "maybe"
    assert list(validator.iter_errors(bad))
    bad = payload()
    bad["unknowns"] = [
        {
            "field_path": "security.user_query_egress_allowed",
            "value": False,
            "message": "x",
            "impact": "y",
            "requires_confirmation": True,
        }
    ]
    assert list(validator.iter_errors(bad))


# ---------------------------------------------------------------------------
# Status / tier consistency
# ---------------------------------------------------------------------------
def test_complete_requires_three_generated_tiers():
    data = payload()
    data["status"] = "partial_with_rationale"
    invalid(data, "inconsistent")
    data = payload()
    data["tiers"][2].update(
        {
            "status": "not_generated",
            "solution": None,
            "not_generated_reason": "理由",
            "unlock_conditions": ["放宽约束"],
        }
    )
    invalid(data, "inconsistent")


def test_partial_requires_one_or_two_generated_tiers():
    data = payload("recommended")
    data["status"] = "partial_with_rationale"
    invalid(data, "inconsistent")
    data = payload("partial")
    data["status"] = "no_solution"
    data["no_solution"] = b.no_solution_block(False)
    invalid(data, "inconsistent")
    data = payload("partial")
    del data["tiers"][0]["solution"]
    invalid(data)


def test_no_solution_statuses_require_zero_generated_tiers():
    for report_status in ("no_solution", "blocked_by_hard_conflict"):
        data = payload("recommended")
        data["status"] = report_status
        data["no_solution"] = b.no_solution_block(
            report_status == "blocked_by_hard_conflict"
        )
        invalid(data, "inconsistent")


def test_zero_tier_report_cannot_be_partial_or_complete():
    for status in ("complete", "partial_with_rationale"):
        data = payload("no_suitable_solution")
        data["status"] = status
        data["no_solution"] = None
        invalid(data, "inconsistent")


def test_tiers_must_be_exactly_three_in_canonical_order():
    data = payload()
    data["tiers"] = data["tiers"][:2]
    invalid(data)
    data = payload()
    data["tiers"].append(copy.deepcopy(data["tiers"][0]))
    invalid(data)
    data = payload()
    data["tiers"][0], data["tiers"][1] = data["tiers"][1], data["tiers"][0]
    invalid(data, "order")
    data = payload()
    data["tiers"][0]["tier"] = "ultra"
    invalid(data)
    data = payload()
    data["tiers"][1]["tier"] = "economic"
    invalid(data)
    data = payload()
    del data["tiers"]
    invalid(data)


def test_duplicate_generated_solution_payload_is_rejected():
    data = payload()
    data["tiers"][1]["solution"] = copy.deepcopy(data["tiers"][0]["solution"])
    invalid(data, "must not repeat")


def test_generated_tiers_share_price_snapshot_currency_and_quality_gate():
    data = payload()
    data["tiers"][1]["solution"]["cost_estimate"]["price_snapshot_id"] = "another_price"
    invalid(data, "price_snapshot_id")
    data = payload()
    data["tiers"][1]["solution"]["cost_estimate"]["currency"] = {"code": "USD"}
    for period in ("one_time", "monthly"):
        data["tiers"][1]["solution"]["cost_estimate"][period]["amount"]["currency"] = {
            "code": "USD"
        }
    invalid(data, "currency")
    data = payload()
    data["tiers"][1]["solution"]["quality_gate"]["gate_version"] = "2.0.0"
    invalid(data, "quality gate")


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------
SECTION_CODES = [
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


def test_thirteen_required_sections_exist_in_plan_order():
    assert [code.value for code in SECTION_ORDER] == SECTION_CODES
    assert len(SECTION_DEFAULT_TITLES) == 13
    for index, code in enumerate(SECTION_ORDER, start=1):
        assert SECTION_DEFAULT_TITLES[code]
    report = b.make_report()
    assert [section.title for section in report.sections] == [
        SECTION_DEFAULT_TITLES[code] for code in SECTION_ORDER
    ]
    assert [section.content_markdown for section in report.sections]


def test_sections_cannot_be_missing_or_duplicated():
    data = payload()
    data["sections"] = data["sections"][:12]
    invalid(data)
    data = payload()
    data["sections"] = data["sections"][:12] + [copy.deepcopy(data["sections"][0])]
    invalid(data, "canonical order")
    data = payload()
    data["sections"][0]["section_code"] = "unknown_section"
    invalid(data)
    data = payload()
    data["sections"][2]["section_code"] = "missing_information"
    invalid(data)


def test_sections_must_be_in_canonical_display_order():
    data = payload()
    data["sections"][0], data["sections"][1] = (
        data["sections"][1],
        data["sections"][0],
    )
    invalid(data, "canonical order")
    data = payload()
    data["sections"][4]["display_order"] = 6
    invalid(data, "display_order")
    data = payload()
    data["sections"][0]["display_order"] = 0
    invalid(data)


def test_section_content_and_title_must_be_non_blank_and_present():
    for field in ("section_code", "title", "display_order", "content_markdown"):
        data = payload()
        del data["sections"][0][field]
        invalid(data)
    data = payload()
    data["sections"][0]["content_markdown"] = "   "
    invalid(data)
    data = payload()
    data["sections"][0]["title"] = ""
    invalid(data)
    data = payload()
    data["sections"][0]["extra"] = "x"
    invalid(data)
    data = payload()
    data["sections"][0]["key_points"] = ["   "]
    invalid(data)


def test_section_html_is_data_and_is_not_escaped_by_the_contract():
    data = payload()
    raw = '<script>alert("x")</script> & <b>raw</b>'
    data["sections"][0]["content_markdown"] = raw
    report = parse(data)
    assert report.sections[0].content_markdown == raw
    assert report.display.html_escape_required is True
    dumped = report.model_dump(mode="json")
    assert dumped["sections"][0]["content_markdown"] == raw
    semantics = export_report_schema()["x-semantics"]
    assert "escape" in semantics["sections"].lower()
    assert "html_escape_required" in semantics["display"]


# ---------------------------------------------------------------------------
# Minimum viable plan, cost summary and recalculation
# ---------------------------------------------------------------------------
def test_minimum_viable_tier_must_be_first_generated_tier():
    data = payload()
    data["minimum_viable_tier"] = "balanced"
    invalid(data, "minimum_viable_tier")
    data = payload("partial")
    data["minimum_viable_tier"] = "balanced"
    invalid(data, "minimum_viable_tier")
    data = payload("partial", generated_tiers=["balanced", "high_quality"])
    data["minimum_viable_tier"] = "economic"
    invalid(data, "minimum_viable_tier")
    data = payload("recommended")
    data["minimum_viable_tier"] = None
    invalid(data, "minimum_viable_tier")


def test_minimum_plan_must_equal_the_minimum_viable_tier_solution():
    data = payload()
    data["minimum_plan"] = copy.deepcopy(data["tiers"][1]["solution"])
    invalid(data, "minimum_plan")
    data = payload()
    data["minimum_plan"] = None
    invalid(data, "minimum_plan")
    data = payload("partial", generated_tiers=["balanced", "high_quality"])
    data["minimum_plan"] = copy.deepcopy(data["tiers"][0]["solution"])
    invalid(data, "minimum_plan")


def test_cost_summary_must_equal_minimum_plan_cost():
    data = payload()
    data["cost_summary"] = copy.deepcopy(data["tiers"][1]["solution"]["cost_estimate"])
    # Different price snapshot than the minimum plan's formula snapshot.
    data["cost_summary"]["price_snapshot_id"] = "other_price"
    invalid(data, "cost_summary")
    data = payload()
    data["cost_summary"] = None
    invalid(data, "cost_summary")
    data = payload("partial", generated_tiers=["balanced", "high_quality"])
    data["cost_summary"] = copy.deepcopy(data["tiers"][2]["solution"]["cost_estimate"])
    invalid(data, "cost_summary")


def test_recalculation_required_and_must_match_minimum_plan_cost():
    data = payload()
    data["recalculation"] = None
    invalid(data, "recalculation")
    data = payload()
    data["recalculation"]["cost_status"] = "unknown"
    invalid(data, "recalculation")
    data = payload()
    data["recalculation"]["formula_id"] = "some_other_formula"
    invalid(data, "recalculation")
    data = payload()
    data["recalculation"]["formula_version"] = "9.9.9"
    invalid(data, "recalculation")
    data = payload()
    data["recalculation"]["price_snapshot_id"] = "other_price"
    invalid(data, "recalculation")


def test_recalculation_must_be_deterministic_and_complete():
    for field in (
        "cost_status",
        "formula_id",
        "formula_version",
        "price_snapshot_id",
        "regime",
        "formula_parameters",
        "steps",
        "deterministic",
    ):
        data = payload()
        del data["recalculation"][field]
        invalid(data)
    data = payload()
    data["recalculation"]["deterministic"] = False
    invalid(data, "deterministic")
    data = payload()
    data["recalculation"]["steps"] = []
    invalid(data)
    data = payload()
    data["recalculation"]["regime"] = "  "
    invalid(data)
    data = payload()
    data["recalculation"]["formula_parameters"] = {"quantity": float("nan")}
    invalid(data)
    data = payload()
    data["recalculation"]["formula_parameters"] = {"quantity": float("inf")}
    invalid(data)
    data = payload()
    data["recalculation"]["steps"] = ["   "]
    invalid(data)


def test_unknown_cost_report_keeps_unknown_and_present_cost_fields():
    report = b.make_report("recommended", cost_status="unknown")
    data = report.model_dump(mode="json")
    assert report.cost_summary is not None
    assert report.cost_summary.status.value == "unknown"
    assert report.minimum_plan is not None
    assert report.minimum_plan.cost_estimate.status.value == "unknown"
    assert report.recalculation is not None
    assert report.recalculation.cost_status.value == "unknown"
    for period in ("one_time", "monthly"):
        amount = data["cost_summary"][period]["amount"]
        assert amount["value_status"] == "unknown"
        assert amount["lower"] is None and amount["upper"] is None
    assert parse(data) == report

    # Claiming a known cost summary for an unknown-plan report is rejected.
    bad = payload("recommended", cost_status="unknown")
    bad["cost_summary"] = copy.deepcopy(payload("recommended")["cost_summary"])
    invalid(bad, "cost_summary")


def test_no_plan_report_forbids_plan_cost_and_recalculation():
    for rec_status, _, _ in REPORT_STATUSES[2:]:
        data = payload(rec_status)
        assert data["minimum_viable_tier"] is None
        assert data["minimum_plan"] is None
        assert data["cost_summary"] is None
        assert data["recalculation"] is None
        with_plan = payload("recommended")
        mutated = copy.deepcopy(data)
        mutated["minimum_plan"] = copy.deepcopy(with_plan["minimum_plan"])
        invalid(mutated, "minimum_plan")
        mutated = copy.deepcopy(data)
        mutated["cost_summary"] = copy.deepcopy(with_plan["cost_summary"])
        invalid(mutated, "cost_summary")
        mutated = copy.deepcopy(data)
        mutated["recalculation"] = copy.deepcopy(with_plan["recalculation"])
        invalid(mutated, "cost_summary and recalculation")
        mutated = copy.deepcopy(data)
        mutated["minimum_viable_tier"] = "economic"
        invalid(mutated, "minimum_viable_tier")


# ---------------------------------------------------------------------------
# Version stamp and traceability
# ---------------------------------------------------------------------------
def test_version_stamp_contracts_exactly_three_matching_schemas():
    data = payload()
    data["version_stamp"]["contracts"] = data["version_stamp"]["contracts"][:2]
    invalid(data)
    data = payload()
    data["version_stamp"]["contracts"].append(
        copy.deepcopy(data["version_stamp"]["contracts"][0])
    )
    invalid(data)
    data = payload()
    data["version_stamp"]["contracts"][0]["schema_id"] = "https://wrong/schema"
    invalid(data, "schema_id")
    data = payload()
    data["version_stamp"]["contracts"][0]["contract"] = "report"
    invalid(data)
    data = payload()
    data["version_stamp"]["contracts"][0]["schema_version"] = "2.0.0"
    invalid(data)
    data = payload()
    data["version_stamp"]["contracts"] = [
        {
            "contract": "company_profile",
            "schema_version": "1.0.0",
            "schema_id": COMPANY_PROFILE_SCHEMA_ID,
        },
        {
            "contract": "recommendation",
            "schema_version": "1.0.0",
            "schema_id": RECOMMENDATION_SCHEMA_ID,
        },
        {
            "contract": "report",
            "schema_version": "1.0.0",
            "schema_id": REPORT_SCHEMA_ID,
        },
    ]
    parse(data)
    assert REPORT_SCHEMA_ID.endswith("/report.schema.json")


def test_version_stamp_all_fields_required():
    for field in ReportVersionStamp.model_fields:
        data = payload()
        del data["version_stamp"][field]
        invalid(data)


def test_version_stamp_must_agree_with_references():
    data = payload()
    data["version_stamp"]["rule_set_id"] = "other_rules"
    invalid(data, "rule set")
    data = payload()
    data["version_stamp"]["rule_set_version"] = "2.0.0"
    invalid(data, "rule set")
    data = payload()
    data["version_stamp"]["catalog_snapshot_id"] = "other_catalog"
    invalid(data, "catalog")
    data = payload()
    data["version_stamp"]["formula_versions"] = []
    invalid(data, "formula_versions")
    data = payload()
    data["version_stamp"]["formula_versions"].append(
        copy.deepcopy(data["version_stamp"]["formula_versions"][0])
    )
    invalid(data, "duplicate formula")


def test_version_stamp_quality_gate_matches_minimum_plan():
    data = payload()
    data["version_stamp"]["quality_gate_id"] = "another_gate"
    invalid(data, "quality gate")
    data = payload()
    data["version_stamp"]["quality_gate_version"] = "2.0.0"
    invalid(data, "quality gate")
    data = payload("partial", generated_tiers=["balanced", "high_quality"])
    data["version_stamp"]["quality_gate_id"] = "another_gate"
    invalid(data, "quality gate")
    # A no-plan report has no solution gate to compare; structural checks only.
    no_plan = payload("no_suitable_solution")
    no_plan["version_stamp"]["quality_gate_id"] = "another_gate"
    parse(no_plan)


def test_trace_ids_and_snapshot_ids_must_agree():
    data = payload()
    data["trace_id"] = "another-trace"
    invalid(data, "trace_id")
    data = payload()
    data["traceability"]["profile_snapshot_id"] = "another_snapshot"
    invalid(data, "profile_snapshot_id")
    data = payload()
    data["traceability"]["recommendation_id"] = "another_rec"
    invalid(data, "recommendation_id")
    data = payload()
    data["traceability"]["recommendation_references"]["input_snapshot_id"] = (
        "another_snapshot"
    )
    invalid(data, "input_snapshot_id")
    data = payload()
    data["traceability"]["recommendation_references"]["input_trace_id"] = (
        "another-trace"
    )
    invalid(data, "trace_id")
    data = payload()
    data["traceability"]["recommendation_references"]["rule_set_id"] = "other_rules"
    invalid(data, "rule set")
    data = payload()
    data["traceability"]["recommendation_references"]["catalog_snapshot_id"] = (
        "other_catalog"
    )
    invalid(data, "catalog")
    data = payload()
    data["recommendation_id"] = "another_rec"
    invalid(data, "recommendation_id")


def test_input_snapshot_digest_and_captured_at_are_enforced():
    data = payload()
    data["input_snapshot"]["profile"]["project"]["project_name"] = "被篡改的项目名"
    invalid(data, "canonical_sha256")
    data = payload()
    data["input_snapshot"]["canonical_sha256"] = "0" * 64
    invalid(data, "canonical_sha256")
    data = payload()
    data["input_snapshot"]["profile"]["unexpected"] = True
    invalid(data)
    data = payload()
    data["input_snapshot"]["captured_at"] = "2026-12-15T04:00:00Z"
    invalid(data, "captured_at")
    data = payload()
    data["input_snapshot"]["trace_id"] = "another-trace"
    invalid(data)
    data = payload()
    data["input_snapshot"]["schema_version"] = "2.0.0"
    invalid(data)
    data = payload()
    data["input_snapshot"]["snapshot_id"] = "another_snapshot"
    invalid(data)
    for field in ("snapshot_id", "trace_id", "schema_version", "captured_at", "canonical_sha256", "profile"):
        data = payload()
        del data["input_snapshot"][field]
        invalid(data)


def test_input_snapshot_profile_must_satisfy_the_input_contract():
    data = payload()
    del data["input_snapshot"]["profile"]["security"]["user_query_egress_allowed"]
    digest = canonical_json_digest(data["input_snapshot"]["profile"])
    data["input_snapshot"]["canonical_sha256"] = digest
    invalid(data)
    data = payload()
    data["input_snapshot"]["profile"]["security"]["user_query_egress_allowed"] = "true"
    data["input_snapshot"]["canonical_sha256"] = canonical_json_digest(
        data["input_snapshot"]["profile"]
    )
    invalid(data)


def test_snapshot_digest_is_meaningful_and_profile_is_preserved_verbatim():
    profile_raw = b.load_profile_raw("full")
    data = payload("recommended", profile_name="full")
    assert data["input_snapshot"]["profile"] == profile_raw
    assert data["input_snapshot"]["canonical_sha256"] == canonical_json_digest(
        profile_raw
    )
    # Recompute the digest after an allowed edit: only the digest changes.
    data["input_snapshot"]["profile"]["project"]["project_name"] = "合法改名后的项目"
    data["input_snapshot"]["canonical_sha256"] = canonical_json_digest(
        data["input_snapshot"]["profile"]
    )
    parse(data)


def test_report_source_versions_must_equal_input_snapshot():
    data = payload()
    data["source_versions"] = {"contract": "2.0.0"}
    invalid(data, "source_versions")
    data = payload()
    del data["source_versions"]
    invalid(data)


# ---------------------------------------------------------------------------
# Four snapshots: input / rule / catalog / calculation
# ---------------------------------------------------------------------------
def test_all_four_snapshots_are_required():
    for field in (
        "input_snapshot",
        "rule_snapshot",
        "catalog_snapshot",
        "calculation_snapshot",
    ):
        data = payload()
        del data[field]
        invalid(data, field)


def test_rule_and_catalog_snapshot_envelopes_are_complete():
    for snapshot, fields in (
        (
            "rule_snapshot",
            (
                "snapshot_id",
                "schema_version",
                "source",
                "content_sha256",
                "content",
                "rule_set_id",
                "rule_set_version",
            ),
        ),
        (
            "catalog_snapshot",
            (
                "snapshot_id",
                "schema_version",
                "source",
                "content_sha256",
                "content",
                "catalog_version",
            ),
        ),
    ):
        for field in fields:
            data = payload()
            del data[snapshot][field]
            invalid(data, field)

        # The digest pins the snapshot content.
        data = payload()
        data[snapshot]["content"]["tampered"] = True
        invalid(data, "content_sha256")
        data = payload()
        data[snapshot]["content_sha256"] = "0" * 64
        invalid(data, "content_sha256")
        # Envelope version is pinned.
        data = payload()
        data[snapshot]["schema_version"] = "2.0.0"
        invalid(data, "schema_version")
        data = payload()
        data[snapshot]["source"] = "   "
        invalid(data)
        data = payload()
        data[snapshot]["content"]["bad"] = float("nan")
        invalid(data)


def test_snapshot_ids_must_agree_across_references_and_version_stamp():
    # Rule snapshot identity and rule-set version.
    data = payload()
    data["rule_snapshot"]["snapshot_id"] = "other_rule_snapshot"
    invalid(data, "rule_snapshot_id")
    data = payload()
    data["rule_snapshot"]["rule_set_id"] = "other_rules"
    invalid(data, "rule set")
    data = payload()
    data["rule_snapshot"]["rule_set_version"] = "9.9.9"
    invalid(data, "rule set")
    data = payload()
    data["traceability"]["recommendation_references"]["rule_set_id"] = "other_rules"
    invalid(data, "rule set")
    # Catalog snapshot identity.
    data = payload()
    data["catalog_snapshot"]["snapshot_id"] = "other_catalog_snapshot"
    invalid(data, "catalog_snapshot_id")
    data = payload()
    data["catalog_snapshot"]["catalog_version"] = "catalog-9.9.9"
    parse(data)  # catalog_version is carried; ids still line up
    data["catalog_snapshot"]["catalog_version"] = ""
    invalid(data)
    # Calculation snapshot identity.
    data = payload()
    data["calculation_snapshot"]["snapshot_id"] = "other_calc"
    invalid(data, "calculation_snapshot_id")
    # Traceability digests pin the snapshot content.
    data = payload()
    data["traceability"]["rule_digest"] = "f" * 64
    invalid(data, "rule_digest")
    data = payload()
    data["traceability"]["catalog_digest"] = "f" * 64
    invalid(data, "catalog_digest")


def test_calculation_snapshot_keeps_unknown_distinct_from_zero():
    # Unknown cost in the minimum plan -> unknown calculation result, null result.
    report = b.make_report("recommended", cost_status="unknown")
    data = report.model_dump(mode="json")
    assert data["cost_summary"]["status"] == "unknown"
    assert data["cost_summary"]["one_time"]["amount"]["value_status"] == "unknown"
    assert data["cost_summary"]["monthly"]["amount"]["value_status"] == "unknown"
    assert data["calculation_snapshot"]["result_status"] == "unknown"
    assert data["calculation_snapshot"]["result"] is None
    for period in ("one_time", "monthly"):
        amount = data["cost_summary"][period]["amount"]
        assert amount["value_status"] == "unknown"
        assert amount["lower"] is None and amount["upper"] is None
    # Unknown result must be null, never a number (0 included).
    data = payload(cost_status="unknown")
    data["calculation_snapshot"]["result"] = 0
    invalid(data, "unknown calculation result")
    # Known result requires a value; negative values are rejected.
    data = payload()
    data["calculation_snapshot"]["result"] = None
    invalid(data, "known calculation result")
    data = payload()
    data["calculation_snapshot"]["result"] = -1
    invalid(data, "negative")
    data = payload()
    data["calculation_snapshot"]["result"] = float("inf")
    invalid(data)
    # Unknown calculation result conflicts with a known minimum-plan cost.
    data = payload()
    data["calculation_snapshot"]["result_status"] = "unknown"
    data["calculation_snapshot"]["result"] = None
    invalid(data, "known minimum-plan cost")
    # Known calculation result conflicts with an unknown minimum-plan cost.
    data = payload(cost_status="unknown")
    data["calculation_snapshot"]["result_status"] = "known"
    data["calculation_snapshot"]["result"] = 1.0
    invalid(data, "unknown minimum-plan cost")


def test_calculation_snapshot_traces_formula_price_and_inputs():
    data = payload()
    data["calculation_snapshot"]["formula_id"] = "other_formula"
    invalid(data, "formula")
    data = payload()
    data["calculation_snapshot"]["formula_version"] = "9.9.9"
    invalid(data, "formula")
    data = payload()
    data["calculation_snapshot"]["price_snapshot_id"] = "other_price"
    invalid(data, "price_snapshot_id")
    # Absent price id is allowed; when present it must match.
    data = payload()
    data["calculation_snapshot"]["price_snapshot_id"] = None
    parse(data)
    for field in (
        "snapshot_id",
        "schema_version",
        "source",
        "formula_id",
        "formula_version",
        "input_references",
        "parameters",
        "unit",
        "result_status",
    ):
        data = payload()
        del data["calculation_snapshot"][field]
        invalid(data)
    data = payload()
    data["calculation_snapshot"]["input_references"] = []
    invalid(data, "input_references")
    data = payload()
    data["calculation_snapshot"]["input_references"] = ["a", "a"]
    invalid(data, "duplicate")
    data = payload()
    data["calculation_snapshot"]["input_references"] = ["  "]
    invalid(data)
    data = payload()
    data["calculation_snapshot"]["parameters"] = {"x": float("nan")}
    invalid(data)
    data = payload()
    data["calculation_snapshot"]["unit"] = "  "
    invalid(data)
    # A calculation snapshot is still required when no tier is generated.
    data = payload("no_suitable_solution")
    assert data["calculation_snapshot"]["result_status"] == "unknown"
    del data["calculation_snapshot"]
    invalid(data, "calculation_snapshot")


# ---------------------------------------------------------------------------
# Confirmations and unknowns
# ---------------------------------------------------------------------------
def test_confirmation_codes_must_be_unique_and_stable():
    data = payload()
    data["confirmations"].append(copy.deepcopy(data["confirmations"][0]))
    invalid(data, "confirmation")
    data = payload()
    data["confirmations"][0]["code"] = "Bad Code"
    invalid(data)
    data = payload()
    data["confirmations"][0]["status"] = "unknown"
    invalid(data)
    data = payload()
    data["confirmations"][0]["message"] = "  "
    invalid(data)
    data = payload()
    data["confirmations"][0]["field_paths"].append(
        data["confirmations"][0]["field_paths"][0]
    )
    invalid(data)
    data = payload()
    data["confirmations"][0]["field_paths"] = ["Security.User"]
    invalid(data)
    data = payload()
    data["confirmations"][0]["status"] = "confirmed"
    parse(data)
    data = payload()
    del data["confirmations"]
    invalid(data)


def test_unknown_entries_must_be_literal_unknown_not_false_or_zero():
    base = {
        "field_path": "security.user_query_egress_allowed",
        "value": "unknown",
        "message": "数据出域边界未确认",
        "impact": "未确认前不得视作允许公共 API",
        "requires_confirmation": True,
    }
    data = payload()
    data["unknowns"] = [copy.deepcopy(base)]
    assert parse(data).unknowns[0].value == "unknown"
    for bad_value in (False, True, 0, "false", "unknown "):
        bad = copy.deepcopy(base)
        bad["value"] = bad_value
        data = payload()
        data["unknowns"] = [bad]
        invalid(data)
    for field in base:
        bad = copy.deepcopy(base)
        del bad[field]
        data = payload()
        data["unknowns"] = [bad]
        invalid(data)
    bad = copy.deepcopy(base)
    bad["message"] = "   "
    data = payload()
    data["unknowns"] = [bad]
    invalid(data)
    data = payload()
    data["unknowns"] = [copy.deepcopy(base), copy.deepcopy(base)]
    invalid(data, "unique")
    data = payload()
    data["unknowns"] = [base]
    bad = copy.deepcopy(base)
    bad["field_path"] = "Security.User"
    data["unknowns"].append(bad)
    invalid(data)
    data = payload("no_suitable_solution")
    data["unknowns"] = [base]
    parse(data)


def test_unknown_requires_confirmation_flag_is_a_real_boolean():
    base = {
        "field_path": "security.user_query_egress_allowed",
        "value": "unknown",
        "message": "x",
        "impact": "y",
        "requires_confirmation": True,
    }
    for bad_value in (None, "true", 1, 0):
        bad = copy.deepcopy(base)
        bad["requires_confirmation"] = bad_value
        data = payload()
        data["unknowns"] = [bad]
        invalid(data)
    ReportUnknown.model_validate(base)
    assert ReportUnknown.model_validate(base).value == "unknown"


# ---------------------------------------------------------------------------
# No-solution conclusion
# ---------------------------------------------------------------------------
def test_no_solution_required_and_forbidden_by_status():
    for rec_status, _, _ in REPORT_STATUSES[2:]:
        data = payload(rec_status)
        data["no_solution"] = None
        invalid(data, "requires no_solution")
    for rec_status, _, _ in REPORT_STATUSES[:2]:
        data = payload(rec_status)
        data["no_solution"] = b.no_solution_block(False)
        invalid(data, "no_solution must be null")


def test_blocked_report_requires_blocking_conflict_codes():
    data = payload("blocked_by_hard_conflict")
    data["no_solution"]["blocking_conflict_codes"] = []
    invalid(data, "blocking_conflict_codes")
    data = payload("blocked_by_hard_conflict")
    data["no_solution"]["blocking_conflict_codes"] = ["Data Egress"]
    invalid(data)
    data = payload("blocked_by_hard_conflict")
    del data["no_solution"]["blocking_conflict_codes"]
    invalid(data)


def test_no_solution_not_blocked_cannot_carry_blocking_conflict_codes():
    data = payload("no_suitable_solution")
    data["no_solution"]["blocking_conflict_codes"] = [
        "data_egress_public_api_conflict"
    ]
    invalid(data, "blocking_conflict_codes")


def test_no_solution_requires_summary_reasons_unmet_and_unlock():
    for field in (
        "summary",
        "reasons",
        "unmet_conditions",
        "unlock_conditions",
    ):
        data = payload("no_suitable_solution")
        del data["no_solution"][field]
        invalid(data)
    for field in ("reasons", "unmet_conditions", "unlock_conditions"):
        data = payload("no_suitable_solution")
        data["no_solution"][field] = []
        invalid(data)
    data = payload("no_suitable_solution")
    data["no_solution"]["reasons"][0]["reason_code"] = "made_up"
    invalid(data)
    for rec_status, _, _ in REPORT_STATUSES[2:]:
        data = payload(rec_status)
        assert data["no_solution"]["summary"]
        assert data["no_solution"]["unlock_conditions"]


# ---------------------------------------------------------------------------
# PoC validation steps
# ---------------------------------------------------------------------------
def test_poc_steps_required_and_numbered_for_plan_reports():
    data = payload()
    data["poc_validation_steps"] = []
    invalid(data, "PoC")
    data = payload()
    data["poc_validation_steps"][0]["step_no"] = 2
    invalid(data, "1..n")
    data = payload()
    second = copy.deepcopy(data["poc_validation_steps"][0])
    second["step_no"] = 2
    second["title"] = "第二步"
    data["poc_validation_steps"].append(second)
    parse(data)
    data["poc_validation_steps"][1]["step_no"] = 3
    invalid(data, "1..n")
    data = payload()
    second = copy.deepcopy(data["poc_validation_steps"][0])
    second["step_no"] = 1
    data["poc_validation_steps"].append(second)
    invalid(data, "1..n")
    data = payload()
    data["poc_validation_steps"][0]["step_no"] = 0
    invalid(data)
    data = payload()
    data["poc_validation_steps"][0]["step_no"] = "1"
    invalid(data)


def test_poc_steps_optional_for_no_solution_but_still_numbered_if_present():
    step = copy.deepcopy(payload()["poc_validation_steps"][0])
    for rec_status, _, _ in REPORT_STATUSES[2:]:
        data = payload(rec_status)
        data["poc_validation_steps"] = [copy.deepcopy(step)]
        parse(data)
        data["poc_validation_steps"][0]["step_no"] = 2
        invalid(data, "1..n")


def test_poc_step_fields_required_and_non_blank():
    for field in (
        "step_no",
        "title",
        "goal",
        "method",
        "pass_criteria",
    ):
        data = payload()
        del data["poc_validation_steps"][0][field]
        invalid(data)
    data = payload()
    data["poc_validation_steps"][0]["method"] = "   "
    invalid(data)
    data = payload()
    data["poc_validation_steps"][0]["data_needed"] = [""]
    invalid(data)


# ---------------------------------------------------------------------------
# Derived parameters and display settings
# ---------------------------------------------------------------------------
def test_derived_parameters_keep_unknown_distinct_from_zero():
    data = payload()
    unknown_index = 1
    assert data["derived_parameters"][unknown_index]["value_status"] == "unknown"
    assert data["derived_parameters"][unknown_index]["value"] is None
    bad = copy.deepcopy(data)
    bad["derived_parameters"][unknown_index]["value"] = 0
    invalid(bad, "unknown derived parameter")
    bad = copy.deepcopy(data)
    bad["derived_parameters"][0]["value"] = None
    invalid(bad, "known derived parameter")
    bad = copy.deepcopy(data)
    bad["derived_parameters"][0]["value"] = -1
    invalid(bad)
    bad = copy.deepcopy(data)
    bad["derived_parameters"][0]["value"] = float("nan")
    invalid(bad)
    bad = copy.deepcopy(data)
    bad["derived_parameters"][0]["value_status"] = "maybe"
    invalid(bad)
    bad = copy.deepcopy(data)
    bad["derived_parameters"][0]["name"] = "  "
    invalid(bad)
    bad = copy.deepcopy(data)
    bad["derived_parameters"][0]["source_field_paths"] = ["Workload.DAILY"]
    invalid(bad)
    for field in (
        "name",
        "value_status",
        "unit",
        "basis",
    ):
        bad = copy.deepcopy(data)
        del bad["derived_parameters"][0][field]
        invalid(bad)


def test_display_requires_html_escape_and_bounded_decimals():
    for field in ReportDisplay.model_fields:
        data = payload()
        del data["display"][field]
        invalid(data)
    data = payload()
    data["display"]["html_escape_required"] = False
    invalid(data)
    data = payload()
    data["display"]["html_escape_required"] = "true"
    invalid(data)
    for value in (-1, 3, 10):
        data = payload()
        data["display"]["amount_decimals"] = value
        invalid(data)
    for value in (-1, 4):
        data = payload()
        data["display"]["percent_decimals"] = value
        invalid(data)
    for value in (0, 2):
        data = payload()
        data["display"]["amount_decimals"] = value
        parse(data)
    for value in (0, 3):
        data = payload()
        data["display"]["percent_decimals"] = value
        parse(data)
    data = payload()
    data["display"]["thousands_separator"] = ";"
    invalid(data)
    for value in (",", "_", " ", "none"):
        data = payload()
        data["display"]["thousands_separator"] = value
        parse(data)
    data = payload()
    data["display"]["currency_display"] = "€"
    invalid(data)
    for value in ("code", "symbol", "code_and_symbol"):
        data = payload()
        data["display"]["currency_display"] = value
        parse(data)
    data = payload()
    data["display"]["missing_value_text"] = "  "
    invalid(data)
    data = payload()
    data["display"]["date_format"] = "DD/MM/YYYY"
    invalid(data)
    for value in ("YYYY-MM-DD", "YYYY-MM-DDTHH:mm:ssZ"):
        data = payload()
        data["display"]["date_format"] = value
        parse(data)


# ---------------------------------------------------------------------------
# Envelope
# ---------------------------------------------------------------------------
def test_all_top_level_required_fields_are_enforced():
    required = set(Report.model_json_schema()["required"])
    assert {
        "id",
        "schema_version",
        "created_at",
        "source_versions",
        "assumptions",
        "confidence",
        "trace_id",
        "recommendation_id",
        "status",
        "title",
        "tiers",
        "sections",
        "derived_parameters",
        "poc_validation_steps",
        "input_snapshot",
        "confirmations",
        "unknowns",
        "excluded_options",
        "risks",
        "missing_information",
        "traceability",
        "version_stamp",
        "display",
    } <= required
    for field in sorted(required):
        data = payload()
        del data[field]
        invalid(data)
    data = payload()
    data["extra_field"] = True
    invalid(data)
    data = payload()
    data["total_cost"] = 100
    invalid(data)


def test_report_envelope_values_are_strict():
    data = payload()
    data["schema_version"] = "2.0.0"
    invalid(data)
    data = payload()
    data["created_at"] = "2026-12-15T03:00:00"
    invalid(data)
    data = payload()
    data["trace_id"] = "bad trace"
    invalid(data)
    data = payload()
    data["id"] = "bad/id"
    invalid(data)
    data = payload()
    data["recommendation_id"] = " bad"
    invalid(data)
    data = payload()
    data["title"] = "   "
    invalid(data)
    data = payload()
    data["assumptions"] = ["   "]
    invalid(data)
    data = payload()
    data["confidence"] = "very_high"
    invalid(data)
    data = payload()
    data["status"] = "complete "
    invalid(data)
    data = payload()
    del data["title"]
    invalid(data)


def test_report_schema_metadata_and_single_source():
    schema = export_report_schema()
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == REPORT_SCHEMA_ID
    assert schema["x-schema-version"] == "1.0.0"
    assert set(schema["x-statuses"]) == {
        "complete",
        "partial_with_rationale",
        "no_solution",
        "blocked_by_hard_conflict",
    }
    section_order = schema["x-section-order"]
    assert len(section_order) == 13
    assert [entry["display_order"] for entry in section_order] == list(range(1, 14))
    assert [entry["section_code"] for entry in section_order] == SECTION_CODES
    for entry in section_order:
        assert entry["default_title"]
    semantics = schema["x-semantics"]
    for key in (
        "status",
        "sections",
        "minimum_viable_plan",
        "cost",
        "input_snapshot",
        "snapshots",
        "versions",
        "display",
        "tristate",
    ):
        assert semantics[key]
    assert "total_cost" not in schema["properties"]
    assert "total" not in schema["$defs"]["CostEstimate"]["properties"]
    assert "html_escape_required" in schema["$defs"]["ReportDisplay"]["properties"]
    assert schema == export_report_schema()
    for definition in (
        "ReportSection",
        "DerivedParameter",
        "PocStep",
        "RecalculationInfo",
        "InputSnapshot",
        "RuleSnapshot",
        "CatalogSnapshot",
        "CalculationSnapshot",
        "ReportTraceability",
        "ReportVersionStamp",
        "ReportDisplay",
        "ReportUnknown",
    ):
        assert definition in schema["$defs"]


def test_sections_and_constants_are_single_defined():
    assert SECTION_ORDER[0].value == SECTION_CODES[0]
    assert SECTION_ORDER[-1].value == SECTION_CODES[-1]
    assert issubclass(ReportSection, object)
    assert issubclass(DerivedParameter, object)
