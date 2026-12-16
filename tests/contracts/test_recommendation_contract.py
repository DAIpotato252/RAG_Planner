"""Contract tests for the Recommendation output schema (T3).

Structure only: these tests never exercise ranking, rule evaluation or cost
calculation.  They prove the Pydantic contract rejects inconsistent state and
that the exported JSON Schema accepts real instances.
"""

from __future__ import annotations

import copy
import json

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from app.schemas.common import Issue, canonical_json_digest
from app.schemas.recommendation import (
    RECOMMENDATION_SCHEMA_ID,
    CostEstimate,
    ExcludedOption,
    Recommendation,
    Risk,
    SolutionComponent,
    TierResult,
    export_recommendation_schema,
)
from tests.contracts import output_contract_builders as b


def payload(status: str = "recommended", **kwargs) -> dict:
    return b.make_recommendation(status, **kwargs).model_dump(mode="json")


def parse(data: dict) -> Recommendation:
    return Recommendation.model_validate(data)


def invalid(data: dict, fragment: str | None = None) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Recommendation.model_validate(data)
    if fragment is not None:  # type: ignore[union-attr]
        assert fragment in str(excinfo.value)


def cost_invalid(data: dict, fragment: str | None = None) -> None:
    with pytest.raises(ValidationError) as excinfo:
        CostEstimate.model_validate(data)
    if fragment is not None:  # type: ignore[union-attr]
        assert fragment in str(excinfo.value)


# ---------------------------------------------------------------------------
# Status / tier consistency
# ---------------------------------------------------------------------------
def test_recommended_has_three_generated_tiers():
    rec = b.make_recommendation("recommended")
    assert rec.status.value == "recommended"
    assert [tier.tier.value for tier in rec.tiers] == [
        "economic",
        "balanced",
        "high_quality",
    ]
    assert all(tier.status.value == "generated" for tier in rec.tiers)
    assert all(tier.solution is not None for tier in rec.tiers)
    assert all(tier.not_generated_reason is None for tier in rec.tiers)
    assert all(tier.unlock_conditions == [] for tier in rec.tiers)
    assert rec.no_solution is None
    assert rec.required_confirmations == []
    assert rec.missing_information == []
    assert rec.warnings == []


def test_tiers_array_order_is_not_part_of_the_contract():
    data = payload("recommended")
    data["tiers"] = list(reversed(data["tiers"]))

    rec = parse(data)
    assert [tier.tier.value for tier in rec.tiers] == [
        "high_quality",
        "balanced",
        "economic",
    ]

    schema = export_recommendation_schema()
    assert "not significant" in schema["x-semantics"]["tiers"]
    validator = Draft202012Validator(schema)
    errors = list(validator.iter_errors(data))
    assert errors == [], [error.message for error in errors]


@pytest.mark.parametrize(
    "generated",
    [
        ["economic"],
        ["balanced"],
        ["high_quality"],
        ["economic", "balanced"],
        ["economic", "high_quality"],
        ["balanced", "high_quality"],
    ],
)
def test_partial_accepts_one_or_two_generated_tiers(generated):
    data = payload("partial", generated_tiers=generated)
    rec = parse(data)
    assert rec.status.value == "partial"
    actual = [tier.tier.value for tier in rec.tiers if tier.status.value == "generated"]
    assert actual == generated
    assert rec.no_solution is None


def test_partial_reasons_and_unlock_conditions_survive_round_trip():
    rec = b.make_recommendation("partial")
    data = rec.model_dump(mode="json")
    missing = [tier for tier in data["tiers"] if tier["status"] == "not_generated"]
    assert missing
    assert missing[0]["not_generated_reason"]
    assert missing[0]["unlock_conditions"]
    assert parse(data) == rec


def test_partial_cannot_have_zero_or_three_generated_tiers():
    three = payload("recommended")
    three["status"] = "partial"
    invalid(three, "inconsistent")
    zero = payload("partial", generated_tiers=["economic"])
    zero["tiers"][0].update(
        {
            "status": "not_generated",
            "solution": None,
            "not_generated_reason": "档位未生成",
            "unlock_conditions": ["放宽约束"],
        }
    )
    invalid(zero, "inconsistent")


@pytest.mark.parametrize("status", ["no_suitable_solution", "blocked_by_hard_conflict"])
def test_no_solution_statuses_have_zero_generated_tiers_and_reason(status):
    rec = b.make_recommendation(status)
    assert all(tier.status.value == "not_generated" for tier in rec.tiers)
    assert all(tier.solution is None for tier in rec.tiers)
    assert all(tier.unlock_conditions for tier in rec.tiers)
    assert rec.no_solution is not None
    assert rec.no_solution.unlock_conditions
    assert rec.no_solution.reasons
    if status == "blocked_by_hard_conflict":
        assert rec.no_solution.blocking_conflict_codes == [
            "data_egress_public_api_conflict"
        ]
    else:
        assert rec.no_solution.blocking_conflict_codes == []


@pytest.mark.parametrize("status", ["no_suitable_solution", "blocked_by_hard_conflict"])
def test_no_solution_statuses_cannot_have_generated_tiers(status):
    data = payload(status)
    solution = payload("recommended")["tiers"][0]["solution"]
    data["tiers"][0].update(
        {
            "status": "generated",
            "solution": solution,
            "not_generated_reason": None,
            "unlock_conditions": [],
        }
    )
    invalid(data, "inconsistent")


@pytest.mark.parametrize("status", ["no_suitable_solution", "blocked_by_hard_conflict"])
def test_no_solution_block_is_required_for_zero_tier_statuses(status):
    data = payload(status)
    data["no_solution"] = None
    invalid(data, "requires no_solution")


@pytest.mark.parametrize("status", ["recommended", "partial"])
def test_no_solution_block_is_forbidden_when_a_tier_is_generated(status):
    data = payload(status)
    data["no_solution"] = b.no_solution_block(False)
    invalid(data, "no_solution must be null")


def test_blocked_requires_input_conflict_codes():
    data = payload("blocked_by_hard_conflict")
    data["no_solution"]["blocking_conflict_codes"] = []
    invalid(data, "blocking_conflict_codes")
    data = payload("blocked_by_hard_conflict")
    data["no_solution"]["blocking_conflict_codes"] = ["Data Egress"]  # bad code
    invalid(data)


def test_no_suitable_cannot_carry_blocking_conflict_codes():
    data = payload("no_suitable_solution")
    data["no_solution"]["blocking_conflict_codes"] = [
        "data_egress_public_api_conflict"
    ]
    invalid(data, "blocking_conflict_codes must be empty")


def test_no_solution_requires_summary_reasons_and_unlock_conditions():
    for field in ["summary", "reasons", "unmet_conditions", "unlock_conditions"]:
        data = payload("no_suitable_solution")
        del data["no_solution"][field]
        invalid(data)
    for field in ["reasons", "unmet_conditions", "unlock_conditions"]:
        data = payload("no_suitable_solution")
        data["no_solution"][field] = []
        invalid(data)
    data = payload("no_suitable_solution")
    data["no_solution"]["reasons"][0]["reason_code"] = "not_a_reason"
    invalid(data)


# ---------------------------------------------------------------------------
# Tier structure
# ---------------------------------------------------------------------------
def test_tiers_must_contain_each_tier_exactly_once():
    base = payload()
    two = copy.deepcopy(base)
    two["tiers"] = two["tiers"][:2]
    invalid(two)
    four = copy.deepcopy(base)
    four["tiers"].append(copy.deepcopy(four["tiers"][0]))
    invalid(four)
    duplicate = copy.deepcopy(base)
    duplicate["tiers"][1]["tier"] = "economic"
    invalid(duplicate)
    unknown = copy.deepcopy(base)
    unknown["tiers"][0]["tier"] = "ultra"
    invalid(unknown)


def test_generated_tier_requires_solution_and_forbids_reason_and_unlock():
    data = payload()
    sentinel = copy.deepcopy(data["tiers"][0]["solution"])
    del data["tiers"][0]["solution"]
    invalid(data)
    data = payload()
    data["tiers"][0]["solution"] = None
    invalid(data)
    data = payload()
    data["tiers"][0]["not_generated_reason"] = "不应该出现"
    invalid(data)
    data = payload()
    data["tiers"][0]["unlock_conditions"] = ["不应该出现"]
    invalid(data)
    assert sentinel is not None


def test_not_generated_tier_forbids_solution_and_requires_reason_and_unlock():
    data = payload("partial")
    data["tiers"][2]["solution"] = copy.deepcopy(data["tiers"][0]["solution"])
    invalid(data)
    data = payload("partial")
    data["tiers"][2]["not_generated_reason"] = None
    invalid(data)
    data = payload("partial")
    data["tiers"][2]["unlock_conditions"] = []
    invalid(data)
    data = payload("partial")
    data["tiers"][2]["status"] = "maybe"
    invalid(data)


def test_duplicate_generated_solution_payload_is_rejected():
    data = payload()
    # Same solution payload under another tier name would fill tiers without a
    # real alternative (plan 5.5.1).
    data["tiers"][1]["solution"] = copy.deepcopy(data["tiers"][0]["solution"])
    invalid(data, "must not repeat")


def test_generated_tiers_share_price_snapshot_currency_and_quality_gate():
    data = payload()
    data["tiers"][1]["solution"]["cost_estimate"]["price_snapshot_id"] = "other_price"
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


def test_generated_tier_quality_gate_must_pass():
    data = payload()
    data["tiers"][0]["solution"]["quality_gate"]["verdict"] = "failed"
    invalid(data)
    data = payload()
    del data["tiers"][0]["solution"]["quality_gate"]
    invalid(data)


# ---------------------------------------------------------------------------
# Cost estimate
# ---------------------------------------------------------------------------
def test_cost_estimate_unknown_forces_both_periods_unknown_with_null_bounds():
    data = b.cost_estimate("unknown")
    cost = CostEstimate.model_validate(data)
    assert cost.status.value == "unknown"
    assert cost.one_time.amount.value_status.value == "unknown"
    assert cost.monthly.amount.value_status.value == "unknown"
    for period in (cost.one_time.amount, cost.monthly.amount):
        assert period.lower is None and period.upper is None
        assert period.lower_inclusive is False and period.upper_inclusive is False
    assert cost.is_unknown is True
    dumped = json.dumps(cost.model_dump(mode="json"), ensure_ascii=False)
    assert '"lower": 0' not in dumped and '"upper": 0' not in dumped

    bad = b.cost_estimate("unknown")
    bad["one_time"]["amount"] = b.money_range(0.0, 100.0)
    cost_invalid(bad, "both one_time and monthly")
    bad = b.cost_estimate("unknown")
    bad["monthly"]["amount"] = b.money_range(0.0, 100.0)
    cost_invalid(bad, "both one_time and monthly")


def test_cost_estimate_known_status_needs_at_least_one_known_period():
    for status in ("estimated", "measured"):
        both_unknown = b.cost_estimate(status, one_time_known=False, monthly_known=False)
        cost_invalid(both_unknown, "at least one known")
        one_known = b.cost_estimate(status, one_time_known=False, monthly_known=True)
        cost = CostEstimate.model_validate(one_known)
        assert cost.one_time.amount.lower is None
        assert cost.monthly.amount.lower is not None


@pytest.mark.parametrize("amount", [-1.0, -0.01])
def test_cost_negative_amount_rejected(amount):
    bad = b.cost_estimate("estimated")
    bad["one_time"]["amount"]["lower"] = amount
    cost_invalid(bad)
    bad = b.cost_estimate("estimated")
    bad["monthly"]["amount"]["upper"] = amount
    bad["monthly"]["amount"]["lower"] = amount
    bad["monthly"]["amount"]["lower_inclusive"] = True
    cost_invalid(bad)


def test_cost_inverted_range_and_nan_rejected():
    bad = b.cost_estimate("estimated")
    bad["one_time"]["amount"]["lower"] = 200000.0
    bad["one_time"]["amount"]["upper"] = 100000.0
    cost_invalid(bad)
    bad = b.cost_estimate("estimated")
    bad["one_time"]["amount"]["lower"] = float("nan")
    cost_invalid(bad)
    bad = b.cost_estimate("estimated")
    bad["monthly"]["amount"]["upper"] = float("inf")
    cost_invalid(bad)
    bad = b.cost_estimate("estimated")
    bad["one_time"]["amount"]["lower"] = float("-inf")
    cost_invalid(bad)


def test_cost_amount_currency_must_match_cost_currency():
    bad = b.cost_estimate("estimated")
    bad["one_time"]["amount"]["currency"] = {"code": "USD"}
    cost_invalid(bad, "currency")
    bad = b.cost_estimate("estimated")
    bad["monthly"]["amount"]["currency"] = {"code": "USD"}
    cost_invalid(bad, "currency")
    other = b.cost_estimate("estimated")
    c = {"code": "OTHER", "other_text": "HKD"}
    other["currency"] = c
    for period in ("one_time", "monthly"):
        other[period]["amount"]["currency"] = c
    assert CostEstimate.model_validate(other).currency.code.value == "OTHER"
    bad = copy.deepcopy(other)
    bad["currency"] = {"code": "OTHER"}
    cost_invalid(bad)


def test_cost_unknown_is_not_summed_into_a_total():
    data = b.cost_estimate("estimated")
    data["total"] = {"value_status": "known", "lower": 1.0, "upper": 2.0}
    cost_invalid(data, "Extra inputs")
    cost_fields = set(CostEstimate.model_fields)
    assert "total" not in cost_fields


def test_cost_inclusion_flags_and_categories_required_and_disjoint():
    required = [
        "status",
        "currency",
        "one_time",
        "monthly",
        "price_snapshot_id",
        "formula_id",
        "formula_version",
        "region",
        "tax_basis",
        "includes_operations",
        "includes_monitoring",
        "includes_manual_review",
        "included_categories",
        "excluded_categories",
        "confidence",
        "assumptions",
        "notes",
    ]
    for field in required:
        bad = b.cost_estimate("estimated")
        del bad[field]
        cost_invalid(bad)
    bad = b.cost_estimate("estimated")
    bad["included_categories"].append("network")
    cost_invalid(bad, "both included and excluded")
    bad = b.cost_estimate("estimated")
    bad["included_categories"] = ["unknown_category"]
    cost_invalid(bad)
    bad = b.cost_estimate("estimated")
    bad["included_categories"] = ["generation_inference", "generation_inference"]
    cost_invalid(bad)


def test_cost_period_must_match_its_slot():
    bad = b.cost_estimate("estimated")
    bad["one_time"]["period"] = "monthly"
    cost_invalid(bad, "one_time.period")
    bad = b.cost_estimate("estimated")
    bad["monthly"]["period"] = "one_time"
    cost_invalid(bad, "monthly.period")
    bad = b.cost_estimate("estimated")
    bad["one_time"]["period"] = "yearly"
    cost_invalid(bad)


def test_cost_metadata_is_required_for_unknown_cost_too():
    bad = b.cost_estimate("unknown")
    bad["price_snapshot_id"] = ""
    cost_invalid(bad)
    bad = b.cost_estimate("unknown")
    bad["formula_version"] = ""
    cost_invalid(bad)
    bad = b.cost_estimate("unknown")
    bad["assumptions"] = []
    # An empty assumptions list is allowed structurally, but the field itself
    # must still be present.
    CostEstimate.model_validate(bad)
    del bad["assumptions"]
    cost_invalid(bad)


def test_cost_unknown_via_recommendation_serializes_null_bounds():
    rec = b.make_recommendation("recommended", cost_status="unknown")
    data = rec.model_dump(mode="json")
    for tier in data["tiers"]:
        cost = tier["solution"]["cost_estimate"]
        assert cost["status"] == "unknown"
        for period in ("one_time", "monthly"):
            amount = cost[period]["amount"]
            assert amount["value_status"] == "unknown"
            assert amount["lower"] is None and amount["upper"] is None


# ---------------------------------------------------------------------------
# Excluded options / risks / components
# ---------------------------------------------------------------------------
def test_excluded_option_requires_rule_id_and_version():
    base = b.excluded_option()
    assert ExcludedOption.model_validate(base).rule_id
    for field in ("rule_id", "rule_version", "reason_code", "message", "candidate"):
        bad = copy.deepcopy(base)
        del bad[field]
        with pytest.raises(ValidationError):
            ExcludedOption.model_validate(bad)
    bad = copy.deepcopy(base)
    del bad["rule_version"]
    with pytest.raises(ValidationError) as excinfo:
        ExcludedOption.model_validate(bad)
    assert "rule_version" in str(excinfo.value)
    bad = copy.deepcopy(base)
    bad["reason_code"] = "too_expensive"
    with pytest.raises(ValidationError):
        ExcludedOption.model_validate(bad)
    bad = copy.deepcopy(base)
    bad["message"] = "   "
    with pytest.raises(ValidationError):
        ExcludedOption.model_validate(bad)
    bad = copy.deepcopy(base)
    bad["rule_id"] = " bad id"
    with pytest.raises(ValidationError):
        ExcludedOption.model_validate(bad)


REQUIRED_RISK_CODES = [
    "ocr_quality",
    "data_boundary_unknown",
    "budget_unknown",
    "price_unknown",
    "capacity_unknown",
    "permission_enforcement",
    "realtime_dependency",
    "human_review_required",
    "audit_required",
    "low_confidence",
    "missing_information",
    "other",
]


@pytest.mark.parametrize("code", REQUIRED_RISK_CODES)
def test_required_risk_codes_are_accepted(code):
    data = b.risk(code, tier_scope=["balanced"])
    risk = Risk.model_validate(data)
    assert risk.risk_code.value == code
    assert risk.tier_scope[0].value == "balanced"


def test_risk_code_unknown_value_rejected():
    bad = b.risk()
    bad["risk_code"] = "not_a_code"
    with pytest.raises(ValidationError):
        Risk.model_validate(bad)
    bad = b.risk()
    del bad["risk_code"]
    with pytest.raises(ValidationError):
        Risk.model_validate(bad)


def test_risk_requires_mitigation_and_rule_reference_pair():
    base = b.risk()
    for field in (
        "risk_code",
        "summary",
        "description",
        "impact",
        "severity",
        "mitigation",
    ):
        bad = copy.deepcopy(base)
        del bad[field]
        with pytest.raises(ValidationError):
            Risk.model_validate(bad)
    bad = copy.deepcopy(base)
    bad["severity"] = "critical"
    with pytest.raises(ValidationError):
        Risk.model_validate(bad)
    bad = copy.deepcopy(base)
    bad["rule_refs"].append(copy.deepcopy(bad["rule_refs"][0]))
    with pytest.raises(ValidationError):
        Risk.model_validate(bad)
    bad = copy.deepcopy(base)
    bad["rule_refs"][0]["rule_version"] = ""
    with pytest.raises(ValidationError):
        Risk.model_validate(bad)
    bad = copy.deepcopy(base)
    bad["tier_scope"] = ["balanced", "balanced"]
    with pytest.raises(ValidationError):
        Risk.model_validate(bad)


def test_solution_component_configuration_is_finite_json_and_quantity_positive():
    base = {
        "component_id": "component_1",
        "component_name": "生成模型",
        "component_type": "generation_model",
        "role": "生成回答",
        "configuration": {"model": "test"},
        "quantity": 1,
    }
    assert SolutionComponent.model_validate(base).quantity == 1
    bad = copy.deepcopy(base)
    bad["configuration"] = {"temperature": float("nan")}
    with pytest.raises(ValidationError):
        SolutionComponent.model_validate(bad)
    bad = copy.deepcopy(base)
    bad["quantity"] = 0
    with pytest.raises(ValidationError):
        SolutionComponent.model_validate(bad)
    bad = copy.deepcopy(base)
    bad["component_type"] = "unknown_type"
    with pytest.raises(ValidationError):
        SolutionComponent.model_validate(bad)


def test_resource_requirement_unknown_stays_unknown_and_known_needs_value():
    base = b.resource_requirement()
    # The builder is an unknown resource with value=null.
    assert b.make_recommendation("recommended").tiers[0].solution.resource_requirements[
        0
    ].value_status.value == "unknown"
    bad = copy.deepcopy(base)
    bad["value"] = 0
    from app.schemas.recommendation import ResourceRequirement

    with pytest.raises(ValidationError):
        ResourceRequirement.model_validate(bad)
    bad = copy.deepcopy(base)
    bad["value_status"] = "known"
    with pytest.raises(ValidationError):
        ResourceRequirement.model_validate(bad)
    bad = copy.deepcopy(base)
    bad.update({"value_status": "known", "value": 12.0})
    assert ResourceRequirement.model_validate(bad).value == 12.0
    bad = copy.deepcopy(base)
    bad.update({"value_status": "known", "value": -1.0})
    with pytest.raises(ValidationError):
        ResourceRequirement.model_validate(bad)
    bad = copy.deepcopy(base)
    bad.update({"value_status": "known", "value": float("nan")})
    with pytest.raises(ValidationError):
        ResourceRequirement.model_validate(bad)


# ---------------------------------------------------------------------------
# Envelope, traceability and round-trip
# ---------------------------------------------------------------------------
def test_all_top_level_required_fields_are_enforced():
    required = set(Recommendation.model_json_schema()["required"])
    assert {
        "id",
        "schema_version",
        "created_at",
        "source_versions",
        "assumptions",
        "confidence",
        "trace_id",
        "references",
        "status",
        "tiers",
        "excluded_options",
        "risks",
        "required_confirmations",
        "missing_information",
        "warnings",
    } <= required
    for field in sorted(required):
        data = payload()
        del data[field]
        invalid(data)
    data = payload()
    data["extra_field"] = True
    invalid(data)
    data = payload()
    data["total_cost"] = 123
    invalid(data)


def test_envelope_values_are_strict_and_typed():
    data = payload()
    data["schema_version"] = "2.0.0"
    invalid(data)
    data = payload()
    data["trace_id"] = "bad trace id"
    invalid(data)
    data = payload()
    data["created_at"] = "2026-12-15T03:00:00"  # no timezone
    invalid(data)
    data = payload()
    data["confidence"] = "very_high"
    invalid(data)
    data = payload()
    data["assumptions"] = ["   "]
    invalid(data)
    data = payload()
    data["source_versions"] = {}
    invalid(data)
    data = payload()
    data["status"] = "unknown"
    invalid(data)


@pytest.mark.parametrize(
    "bad_id",
    ["", " bad", "bad/id", "bad id", "x" * 200],
)
def test_ids_must_be_url_safe(bad_id):
    data = payload()
    data["id"] = bad_id
    invalid(data)
    data = payload()
    data["excluded_options"] = [b.excluded_option()]
    data["excluded_options"][0]["candidate"]["candidate_id"] = bad_id
    invalid(data)


def test_references_must_trace_the_input_and_rules():
    data = payload()
    data["references"]["input_trace_id"] = "another-trace"
    invalid(data, "input_trace_id")
    for field in (
        "input_trace_id",
        "input_snapshot_id",
        "rule_snapshot_id",
        "catalog_snapshot_id",
        "calculation_snapshot_id",
        "rule_set_id",
        "rule_set_version",
    ):
        data = payload()
        del data["references"][field]
        invalid(data)
    data = payload()
    data["references"]["rule_set_version"] = "bad version with spaces"
    invalid(data)


def test_required_confirmations_use_the_common_issue_contract():
    data = payload("partial")
    data["required_confirmations"] = [
        {
            "code": "unknown_data_boundary_public_api_confirmation",
            "message": "数据出域边界未知，未确认前不得视作允许公共 API。",
            "field_paths": ["security.user_query_egress_allowed"],
            "suggestion": "请确认是否允许把用户问题发送到公共模型 API。",
        }
    ]
    rec = parse(data)
    assert rec.required_confirmations[0].code == (
        "unknown_data_boundary_public_api_confirmation"
    )
    Issue.model_validate(data["required_confirmations"][0])
    bad = copy.deepcopy(data)
    bad["required_confirmations"][0]["code"] = "BadCode"
    invalid(bad)
    bad = copy.deepcopy(data)
    bad["required_confirmations"][0]["field_paths"] = ["Security.User"]
    invalid(bad)


def test_round_trip_and_repeated_validation_are_stable():
    for status in (
        "recommended",
        "partial",
        "no_suitable_solution",
        "blocked_by_hard_conflict",
    ):
        rec = b.make_recommendation(status)
        dumped = rec.model_dump(mode="json")
        text = json.dumps(dumped, ensure_ascii=False, indent=2)
        reinterpreted = Recommendation.model_validate_json(text)
        assert reinterpreted == rec
        assert reinterpreted.model_dump(mode="json") == dumped
        assert Recommendation.model_validate(dumped) == rec
        assert rec.model_dump(mode="json") == Recommendation.model_validate(
            rec.model_dump(mode="json")
        ).model_dump(mode="json")
        assert canonical_json_digest(dumped) == canonical_json_digest(
            reinterpreted.model_dump(mode="json")
        )
        # Validating the same input twice gives the same result and does not
        # mutate the caller's data.
        input_copy = copy.deepcopy(dumped)
        again = Recommendation.model_validate(input_copy)
        assert again == rec
        assert input_copy == dumped


def test_recommendation_json_schema_accepts_all_valid_statuses():
    schema = export_recommendation_schema()
    validator = Draft202012Validator(schema)
    for status in (
        "recommended",
        "partial",
        "no_suitable_solution",
        "blocked_by_hard_conflict",
    ):
        data = payload(status)
        errors = list(validator.iter_errors(data))
        assert errors == [], [error.message for error in errors]
    unknown_cost = payload("recommended", cost_status="unknown")
    assert list(validator.iter_errors(unknown_cost)) == []
    for field in ("input_trace_id", "rule_set_version"):
        bad = payload()
        del bad["references"][field]
        assert list(validator.iter_errors(bad))
    bad = payload()
    bad["status"] = "maybe"
    assert list(validator.iter_errors(bad))
    bad = payload()
    bad["tiers"][0]["solution"]["cost_estimate"]["status"] = "rough"
    assert list(validator.iter_errors(bad))
    bad = payload()
    bad["extra"] = 1
    assert list(validator.iter_errors(bad))


def test_schema_metadata_lists_stable_code_vocabularies():
    schema = export_recommendation_schema()
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == RECOMMENDATION_SCHEMA_ID
    assert schema["x-schema-version"] == "1.0.0"
    assert set(REQUIRED_RISK_CODES) <= set(schema["x-risk-codes"])
    assert "forbidden_egress" in schema["x-reason-codes"]
    assert "budget_exceeded" in schema["x-reason-codes"]
    assert set(schema["x-tier-names"]) == {
        "economic",
        "balanced",
        "high_quality",
    }
    assert set(schema["x-cost-statuses"]) == {"unknown", "estimated", "measured"}
    assert "status" in schema["x-semantics"]
    assert "total" not in schema["properties"]
    # The schema is generated from the same models (single source of truth).
    assert schema == export_recommendation_schema()


def test_no_fabricated_cost_total_field():
    schema = export_recommendation_schema()
    cost_def = schema["$defs"]["CostEstimate"]
    assert "total" not in cost_def["properties"]
    assert "total_cost" not in schema["properties"]
    assert "total" not in schema["properties"]


def test_tier_result_directly_rejects_bad_state():
    base = b.generated_tier("economic")
    assert TierResult.model_validate(base).solution is not None
    bad = copy.deepcopy(base)
    bad["unlock_conditions"] = ["x"]
    with pytest.raises(ValidationError):
        TierResult.model_validate(bad)
