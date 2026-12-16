"""Unit tests for the declarative case contract models (app/schemas/cases.py, T6).

These tests exercise the Pydantic models directly (no loader, no file
mutation): catalogue constants, hard-assertion consistency rules, soft
preference and tolerance validation, and the bundle invariants.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.cases import (
    CASE_IDS,
    CASE_VARIANT_IDS,
    CASE_VARIANT_SCENARIOS,
    TOLERANCE_METRIC_UNITS,
    CaseBundle,
    CaseDefinition,
    CaseExpected,
    CaseScenarioCode,
    CaseVariantDefinition,
    CaseVariantExpectation,
    DimensionWeight,
    HardAssertions,
    NumericTolerance,
    NumericToleranceRule,
    RequiredRuleTrigger,
    ResolvedCaseVariant,
    RuleEvidenceChannel,
    SoftPreferences,
    ToleranceMetric,
    ToleranceUnit,
)

from tests.cases.helpers import (
    CASE_01,
    CASE_02,
    CASE_10,
    RULES_DIR,
    read_json,
)


def _definition(case_id: str = CASE_01) -> CaseDefinition:
    return CaseDefinition.model_validate(read_json(RULES_DIR.parent / "cases" / "definitions" / f"{case_id}.json"))


def _expected(case_id: str = CASE_01) -> CaseExpected:
    return CaseExpected.model_validate(read_json(RULES_DIR.parent / "cases" / "expected" / f"{case_id}.json"))


def _hard() -> HardAssertions:
    return HardAssertions.model_validate(
        {
            "allowed_statuses": ["recommended", "partial"],
            "forbidden_architectures": ["private_single_node"],
            "forbidden_components": ["public_llm_api"],
            "required_architecture_any_of": [["lightweight_api", "hybrid"]],
            "required_capabilities": ["external_model_api"],
            "required_components": ["retrieval_service"],
            "required_rule_triggers": [
                {
                    "rule_id": "require_acl_prefilter",
                    "rule_version": "1.0.0",
                    "evidence": ["excluded_options"],
                }
            ],
            "forbidden_rule_ids": ["block_public_llm_for_private_data"],
            "required_confirmation_codes": [],
            "required_risk_codes": ["ocr_quality"],
            "required_exclusion_reason_codes": ["forbidden_egress"],
        }
    )


# ---------------------------------------------------------------------------
# Catalogue constants
# ---------------------------------------------------------------------------


def test_fixed_catalogue_has_ten_cases_and_eleven_variants() -> None:
    assert len(CASE_IDS) == 10
    assert len(set(CASE_IDS)) == 10
    assert tuple(CASE_VARIANT_IDS) == CASE_IDS
    assert sum(len(v) for v in CASE_VARIANT_IDS.values()) == 11
    assert CASE_VARIANT_IDS[CASE_10] == ("hard_budget_no_candidate", "severe_missing_information")
    for case_id in CASE_IDS:
        if case_id != CASE_10:
            assert CASE_VARIANT_IDS[case_id] == ("default",)


def test_scenario_codes_cover_all_eleven_variants() -> None:
    assert len(CaseScenarioCode) == 11
    mapped = [
        scenario
        for variants in CASE_VARIANT_SCENARIOS.values()
        for scenario in variants.values()
    ]
    assert len(mapped) == 11
    assert set(mapped) == set(CaseScenarioCode)
    assert set(CASE_VARIANT_SCENARIOS) == set(CASE_IDS)
    for case_id, variants in CASE_VARIANT_SCENARIOS.items():
        assert tuple(variants) == CASE_VARIANT_IDS[case_id]


def test_rule_evidence_channels_are_the_three_output_channels() -> None:
    assert {channel.value for channel in RuleEvidenceChannel} == {
        "excluded_options",
        "no_solution_reasons",
        "risk_rule_refs",
    }


def test_tolerance_metric_units_are_declared_for_every_metric() -> None:
    assert set(TOLERANCE_METRIC_UNITS) == set(ToleranceMetric)
    assert TOLERANCE_METRIC_UNITS[ToleranceMetric.RANK_POSITION] is ToleranceUnit.RANK_POSITIONS
    assert (
        TOLERANCE_METRIC_UNITS[ToleranceMetric.DIMENSION_WEIGHT_RATIO] is ToleranceUnit.RATIO
    )


# ---------------------------------------------------------------------------
# Definition / expected models
# ---------------------------------------------------------------------------


def test_definition_parses_and_has_one_variant_by_default() -> None:
    definition = _definition(CASE_01)
    assert definition.id == CASE_01
    assert definition.version == "1.0.0"
    assert definition.schema_version == "1.0.0"
    assert len(definition.variants) == 1
    assert definition.variants[0].variant_id == "default"
    assert definition.variants[0].scenario.value == "low_risk_low_load_low_budget"


def test_case_10_definition_has_two_variants_in_declared_order() -> None:
    definition = _definition(CASE_10)
    assert [v.variant_id for v in definition.variants] == list(CASE_VARIANT_IDS[CASE_10])
    assert [v.scenario.value for v in definition.variants] == [
        "hard_budget_no_candidate",
        "severe_missing_information",
    ]


def test_definition_rejects_duplicate_variant_ids() -> None:
    definition = _definition(CASE_01)
    payload = definition.model_dump(mode="json")
    payload["variants"].append(copy.deepcopy(payload["variants"][0]))
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        CaseDefinition.model_validate(payload)


def test_definition_rejects_unknown_top_level_field() -> None:
    payload = _definition(CASE_01).model_dump(mode="json")
    payload["unknown"] = True
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        CaseDefinition.model_validate(payload)


def test_definition_rejects_empty_variant_list() -> None:
    payload = _definition(CASE_01).model_dump(mode="json")
    payload["variants"] = []
    with pytest.raises(ValidationError):
        CaseDefinition.model_validate(payload)


def test_definition_rejects_bad_case_id_pattern() -> None:
    payload = _definition(CASE_01).model_dump(mode="json")
    payload["id"] = "Case_01_Bad"
    with pytest.raises(ValidationError):
        CaseDefinition.model_validate(payload)


def test_definition_rejects_invalid_input_profile() -> None:
    payload = _definition(CASE_01).model_dump(mode="json")
    del payload["variants"][0]["input"]["project"]
    with pytest.raises(ValidationError):
        CaseDefinition.model_validate(payload)


def test_expected_parses_and_has_required_variant_fields() -> None:
    expected = _expected(CASE_01)
    variant = expected.variants[0]
    assert isinstance(variant, CaseVariantExpectation)
    assert variant.hard_assertions is not None
    assert variant.numeric_tolerance.rules
    assert variant.hard_assertions.allowed_statuses


def test_case_10_expected_has_both_variants_in_declared_order() -> None:
    expected = _expected(CASE_10)
    assert [v.variant_id for v in expected.variants] == list(CASE_VARIANT_IDS[CASE_10])


def test_expected_rejects_unknown_field() -> None:
    payload = _expected(CASE_01).model_dump(mode="json")
    payload["extra"] = 1
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        CaseExpected.model_validate(payload)


def test_expected_rejects_duplicate_variant_ids() -> None:
    payload = _expected(CASE_01).model_dump(mode="json")
    payload["variants"].append(copy.deepcopy(payload["variants"][0]))
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        CaseExpected.model_validate(payload)


def test_soft_preferences_null_requires_absent_reason() -> None:
    payload = _expected(CASE_02).model_dump(mode="json")
    assert payload["variants"][0]["soft_preferences"] is None
    payload["variants"][0]["soft_preferences_absent_reason"] = None
    with pytest.raises(ValidationError, match="soft_preferences_absent_reason is required"):
        CaseExpected.model_validate(payload)


def test_soft_preferences_present_forbids_absent_reason() -> None:
    payload = _expected(CASE_01).model_dump(mode="json")
    payload["variants"][0]["soft_preferences_absent_reason"] = "不应出现"
    with pytest.raises(ValidationError, match="must be null when soft_preferences is present"):
        CaseExpected.model_validate(payload)


# ---------------------------------------------------------------------------
# HardAssertions consistency
# ---------------------------------------------------------------------------


def test_hard_assertions_valid_sample_parses() -> None:
    hard = _hard()
    assert set(hard.model_dump(mode="json")) >= {
        "allowed_statuses",
        "required_rule_triggers",
        "forbidden_rule_ids",
        "max_confidence",
        "cost_unknown_required",
    }


def test_hard_assertions_requires_allowed_statuses() -> None:
    payload = _hard().model_dump(mode="json")
    payload["allowed_statuses"] = []
    with pytest.raises(ValidationError):
        HardAssertions.model_validate(payload)


def test_hard_assertions_rejects_duplicate_statuses() -> None:
    payload = _hard().model_dump(mode="json")
    payload["allowed_statuses"] = ["recommended", "recommended"]
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        HardAssertions.model_validate(payload)


@pytest.mark.parametrize(
    "field_name,value",
    [
        ("forbidden_architectures", ["private_single_node", "private_single_node"]),
        ("forbidden_components", ["public_llm_api", "public_llm_api"]),
        ("required_capabilities", ["citation", "citation"]),
        ("required_components", ["retrieval_service", "retrieval_service"]),
        ("forbidden_rule_ids", ["require_acl_prefilter", "require_acl_prefilter"]),
        ("required_risk_codes", ["ocr_quality", "ocr_quality"]),
        ("required_exclusion_reason_codes", ["other", "other"]),
    ],
)
def test_hard_assertions_rejects_duplicate_entries(field_name: str, value: list[str]) -> None:
    payload = _hard().model_dump(mode="json")
    payload[field_name] = value
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        HardAssertions.model_validate(payload)


def test_hard_assertions_rejects_empty_architecture_group() -> None:
    payload = _hard().model_dump(mode="json")
    payload["required_architecture_any_of"] = [[]]
    with pytest.raises(ValidationError, match="must be non-empty"):
        HardAssertions.model_validate(payload)


def test_hard_assertions_rejects_unsatisfiable_architecture_group() -> None:
    payload = _hard().model_dump(mode="json")
    payload["forbidden_architectures"] = ["lightweight_api", "hybrid"]
    with pytest.raises(ValidationError, match="unsatisfiable"):
        HardAssertions.model_validate(payload)


def test_hard_assertions_rejects_empty_capability_group() -> None:
    payload = _hard().model_dump(mode="json")
    payload["required_capability_any_of"] = [[]]
    with pytest.raises(ValidationError, match="must be non-empty"):
        HardAssertions.model_validate(payload)


def test_hard_assertions_rejects_duplicate_trigger_rule() -> None:
    payload = _hard().model_dump(mode="json")
    payload["required_rule_triggers"].append(copy.deepcopy(payload["required_rule_triggers"][0]))
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        HardAssertions.model_validate(payload)


def test_hard_assertions_rejects_rule_both_required_and_forbidden() -> None:
    payload = _hard().model_dump(mode="json")
    payload["forbidden_rule_ids"] = ["require_acl_prefilter"]
    with pytest.raises(ValidationError, match="cannot be both required and forbidden"):
        HardAssertions.model_validate(payload)


def test_hard_assertions_rejects_component_both_required_and_forbidden() -> None:
    payload = _hard().model_dump(mode="json")
    payload["forbidden_components"] = ["retrieval_service"]
    with pytest.raises(ValidationError, match="component cannot be both required and forbidden"):
        HardAssertions.model_validate(payload)


def test_hard_assertions_rejects_unknown_enum_codes() -> None:
    payload = _hard().model_dump(mode="json")
    payload["required_risk_codes"] = ["not_a_risk_code"]
    with pytest.raises(ValidationError):
        HardAssertions.model_validate(payload)

    payload = _hard().model_dump(mode="json")
    payload["forbidden_architectures"] = ["not_an_architecture"]
    with pytest.raises(ValidationError):
        HardAssertions.model_validate(payload)

    payload = _hard().model_dump(mode="json")
    payload["required_capabilities"] = ["not_a_capability"]
    with pytest.raises(ValidationError):
        HardAssertions.model_validate(payload)


def test_required_rule_trigger_rejects_duplicate_evidence() -> None:
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        RequiredRuleTrigger.model_validate(
            {
                "rule_id": "require_acl_prefilter",
                "rule_version": "1.0.0",
                "evidence": ["excluded_options", "excluded_options"],
            }
        )


def test_required_rule_trigger_rejects_unknown_evidence_channel() -> None:
    with pytest.raises(ValidationError):
        RequiredRuleTrigger.model_validate(
            {
                "rule_id": "require_acl_prefilter",
                "rule_version": "1.0.0",
                "evidence": ["somewhere"],
            }
        )


def test_required_rule_trigger_rejects_invalid_rule_id_and_version() -> None:
    with pytest.raises(ValidationError):
        RequiredRuleTrigger.model_validate(
            {"rule_id": "Bad Rule Id", "rule_version": "1.0.0"}
        )
    with pytest.raises(ValidationError):
        RequiredRuleTrigger.model_validate(
            {"rule_id": "require_acl_prefilter", "rule_version": "v1"}
        )


# ---------------------------------------------------------------------------
# Soft preferences
# ---------------------------------------------------------------------------


def _soft() -> dict[str, Any]:
    return {
        "rationale": "成本与运维简单性优先。",
        "preferred_tier_order": ["economic", "balanced", "high_quality"],
        "preferred_architecture_order": ["lightweight_api"],
        "dimension_weights": [
            {"dimension": "cost", "weight": 0.5},
            {"dimension": "ops_simplicity", "weight": 0.3},
            {"dimension": "latency", "weight": 0.1},
            {"dimension": "quality", "weight": 0.1},
        ],
    }


def test_soft_preferences_valid_sample() -> None:
    soft = SoftPreferences.model_validate(_soft())
    assert len(soft.dimension_weights) == 4
    assert sum(w.weight for w in soft.dimension_weights) == pytest.approx(1.0)


def test_soft_preferences_requires_at_least_one_ordering() -> None:
    payload = _soft()
    payload["preferred_tier_order"] = []
    payload["preferred_architecture_order"] = []
    payload["dimension_weights"] = []
    with pytest.raises(ValidationError, match="at least one of"):
        SoftPreferences.model_validate(payload)


def test_soft_preferences_weights_must_sum_to_one() -> None:
    payload = _soft()
    payload["dimension_weights"][0]["weight"] = 0.8
    with pytest.raises(ValidationError, match="must sum to 1.0"):
        SoftPreferences.model_validate(payload)


@pytest.mark.parametrize("weight", [-0.1, 1.1, 2.0])
def test_soft_preferences_weight_range(weight: float) -> None:
    with pytest.raises(ValidationError, match="within"):
        DimensionWeight.model_validate({"dimension": "cost", "weight": weight})


def test_soft_preferences_rejects_duplicate_dimensions() -> None:
    payload = _soft()
    payload["dimension_weights"] = [
        {"dimension": "cost", "weight": 0.5},
        {"dimension": "cost", "weight": 0.5},
    ]
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        SoftPreferences.model_validate(payload)


def test_soft_preferences_rejects_duplicate_tiers() -> None:
    payload = _soft()
    payload["preferred_tier_order"] = ["balanced", "balanced"]
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        SoftPreferences.model_validate(payload)


def test_soft_preferences_rejects_unknown_architecture() -> None:
    payload = _soft()
    payload["preferred_architecture_order"] = ["mystery_architecture"]
    with pytest.raises(ValidationError):
        SoftPreferences.model_validate(payload)


def test_soft_preferences_rejects_unknown_dimension() -> None:
    payload = _soft()
    payload["dimension_weights"][0]["dimension"] = "security"
    with pytest.raises(ValidationError):
        SoftPreferences.model_validate(payload)


def test_soft_preferences_rejects_blank_rationale() -> None:
    payload = _soft()
    payload["rationale"] = "   "
    with pytest.raises(ValidationError):
        SoftPreferences.model_validate(payload)


# ---------------------------------------------------------------------------
# Numeric tolerance
# ---------------------------------------------------------------------------


def _tolerance_rule(**overrides: Any) -> dict[str, Any]:
    rule: dict[str, Any] = {
        "metric": "weighted_score_points",
        "unit": "score_points",
        "relative": 0.1,
        "absolute": 2.0,
    }
    rule.update(overrides)
    return rule


def test_numeric_tolerance_defaults_semantics() -> None:
    tolerance = NumericTolerance.model_validate({"rules": [_tolerance_rule()]})
    assert tolerance.semantics == "abs_diff_le_max_absolute_or_relative_times_expected"


def test_numeric_tolerance_rejects_empty_rules() -> None:
    with pytest.raises(ValidationError):
        NumericTolerance.model_validate({"rules": []})


def test_numeric_tolerance_rejects_bad_semantics_override() -> None:
    with pytest.raises(ValidationError):
        NumericTolerance.model_validate(
            {"semantics": "something_else", "rules": [_tolerance_rule()]}
        )


def test_numeric_tolerance_rejects_duplicate_metric() -> None:
    with pytest.raises(ValidationError, match="must not contain duplicates"):
        NumericTolerance.model_validate(
            {"rules": [_tolerance_rule(), _tolerance_rule(absolute=3.0)]}
        )


def test_numeric_tolerance_rule_requires_matching_unit() -> None:
    with pytest.raises(ValidationError, match="is not valid for metric"):
        NumericToleranceRule.model_validate(_tolerance_rule(unit="ratio"))
    with pytest.raises(ValidationError, match="is not valid for metric"):
        NumericToleranceRule.model_validate(
            _tolerance_rule(metric="rank_position", unit="score_points")
        )


@pytest.mark.parametrize(
    "overrides,match",
    [
        ({"relative": -0.01}, "relative tolerance must be within"),
        ({"relative": 1.01}, "relative tolerance must be within"),
        ({"absolute": -1.0}, "absolute tolerance must be non-negative"),
        ({"relative": 0.0, "absolute": 0.0}, "must not both be zero"),
    ],
)
def test_numeric_tolerance_rule_rejects_illegal_values(
    overrides: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        NumericToleranceRule.model_validate(_tolerance_rule(**overrides))


def test_numeric_tolerance_rule_rejects_non_finite_and_bool() -> None:
    payload = _tolerance_rule(relative=float("inf"))
    with pytest.raises(ValidationError):
        NumericToleranceRule.model_validate(payload)
    payload = _tolerance_rule(absolute="2.0")
    with pytest.raises(ValidationError):
        NumericToleranceRule.model_validate(payload)
    payload = _tolerance_rule(absolute=True)
    with pytest.raises(ValidationError):
        NumericToleranceRule.model_validate(payload)


def test_numeric_tolerance_zero_relative_with_positive_absolute_is_valid() -> None:
    rule = NumericToleranceRule.model_validate(_tolerance_rule(relative=0.0, absolute=1.0))
    assert rule.relative == 0.0


# ---------------------------------------------------------------------------
# CaseBundle invariants and loader helpers
# ---------------------------------------------------------------------------


def _bundle() -> CaseBundle:
    return CaseBundle(
        case_id=CASE_01,
        definition=_definition(CASE_01),
        expected=_expected(CASE_01),
        variants=[
            ResolvedCaseVariant(
                variant_id="default",
                scenario=CaseScenarioCode.LOW_RISK_LOW_LOAD_LOW_BUDGET,
                description=_definition(CASE_01).variants[0].description,
                input=_definition(CASE_01).variants[0].input,
                hard_assertions=_expected(CASE_01).variants[0].hard_assertions,
                soft_preferences=_expected(CASE_01).variants[0].soft_preferences,
                numeric_tolerance=_expected(CASE_01).variants[0].numeric_tolerance,
            )
        ],
    )


def test_case_bundle_valid_and_variant_lookup() -> None:
    bundle = _bundle()
    assert bundle.variant().variant_id == "default"
    with pytest.raises(KeyError):
        bundle.variant("other")


def test_case_bundle_rejects_id_mismatch() -> None:
    bundle = _bundle()
    payload = bundle.model_dump(mode="json")
    payload["case_id"] = CASE_02
    with pytest.raises(ValidationError, match="bundle case_id must equal"):
        CaseBundle.model_validate(payload)


def test_case_bundle_rejects_version_mismatch() -> None:
    bundle = _bundle()
    payload = bundle.model_dump(mode="json")
    payload["expected"]["version"] = "1.0.1"
    with pytest.raises(ValidationError, match="definition.version and expected.version must match"):
        CaseBundle.model_validate(payload)


def test_case_bundle_rejects_variant_order_mismatch() -> None:
    bundle = _bundle()
    payload = bundle.model_dump(mode="json")
    payload["expected"]["variants"][0]["variant_id"] = "other_variant"
    with pytest.raises(ValidationError, match="variant ids must match in the same order"):
        CaseBundle.model_validate(payload)


def test_case_bundle_rejects_resolved_variant_mismatch() -> None:
    bundle = _bundle()
    payload = bundle.model_dump(mode="json")
    payload["variants"] = []
    with pytest.raises(ValidationError):
        CaseBundle.model_validate(payload)


def test_case_variant_expectation_requires_tolerance() -> None:
    payload = _expected(CASE_01).model_dump(mode="json")["variants"][0]
    del payload["numeric_tolerance"]
    with pytest.raises(ValidationError):
        CaseVariantExpectation.model_validate(payload)


def test_case_variant_definition_rejects_unknown_scenario() -> None:
    payload = _definition(CASE_01).model_dump(mode="json")["variants"][0]
    payload["scenario"] = "unknown_scenario"
    with pytest.raises(ValidationError):
        CaseVariantDefinition.model_validate(payload)


def test_models_are_json_roundtrippable() -> None:
    """The whole contract round-trips through JSON without loss."""

    definition = _definition(CASE_10)
    expected = _expected(CASE_10)
    assert CaseDefinition.model_validate(json.loads(definition.model_dump_json())) == definition
    assert CaseExpected.model_validate(json.loads(expected.model_dump_json())) == expected
