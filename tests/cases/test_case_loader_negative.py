"""Negative controls for the standard-case loader and contract (T6).

Every test mutates a temporary copy of ``cases/`` + ``rules/`` and asserts
that the loader rejects the malformed input with :class:`CaseLoadError`
(never silently accepting unknown fields, unknown enums, unknown ids/codes,
mismatched ids/versions/variants, duplicate cases, illegal tolerances or
missing files).
"""

from __future__ import annotations

import json
import shutil
from typing import Any

import pytest

from app.services.case_loader import (
    CaseLoadError,
    load_case_bundle,
    load_case_bundles,
)

from tests.cases.helpers import (
    CASE_01,
    CASE_02,
    CASE_03,
    CASE_10,
    CaseTree,
    hard_of,
    read_json,
    variant_of,
    write_json,
)


def _raw_edit(tree: CaseTree, side: str, case_id: str, updater) -> None:
    path = tree.path(side, case_id)
    data = read_json(path)
    updater(data)
    write_json(path, data)


# ---------------------------------------------------------------------------
# Unknown fields / enums
# ---------------------------------------------------------------------------


def test_unknown_top_level_field_is_rejected(case_tree: CaseTree) -> None:
    _raw_edit(case_tree, "definitions", CASE_01, lambda data: data.update({"bogus": 1}))
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_expected_top_level_field_is_rejected(case_tree: CaseTree) -> None:
    _raw_edit(case_tree, "expected", CASE_01, lambda data: data.update({"bogus": 1}))
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_field_inside_company_profile_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant_of(data)["input"]["project"]["mystery_field"] = "x"

    _raw_edit(case_tree, "definitions", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_enum_in_company_profile_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant_of(data)["input"]["project"]["industry"] = "space_mining"

    _raw_edit(case_tree, "definitions", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_scenario_enum_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant_of(data)["scenario"] = "not_a_scenario"

    _raw_edit(case_tree, "definitions", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_rule_evidence_channel_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data)["required_rule_triggers"] = [
            {
                "rule_id": "block_public_llm_for_private_data",
                "rule_version": "1.0.0",
                "evidence": ["somewhere_else"],
            }
        ]

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


# ---------------------------------------------------------------------------
# Unknown ids/codes for rule / architecture / component / capability / etc.
# ---------------------------------------------------------------------------


def test_unknown_architecture_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data)["forbidden_architectures"].append("mystery_architecture")

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_component_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data)["required_components"].append("quantum_oracle")

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_capability_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data)["required_capabilities"].append("ocr")

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_risk_code_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data).setdefault("required_risk_codes", []).append("hallucination_risk")

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_exclusion_reason_code_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data).setdefault("required_exclusion_reason_codes", []).append(
            "made_up_reason"
        )

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_rule_id_in_required_triggers_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data)["required_rule_triggers"] = [
            {
                "rule_id": "rule_that_does_not_exist",
                "rule_version": "1.0.0",
                "evidence": ["excluded_options"],
            }
        ]

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="does not exist in the rule catalogs"):
        load_case_bundles(root=case_tree.root)


def test_unknown_rule_id_in_forbidden_rules_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data)["forbidden_rule_ids"].append("rule_that_does_not_exist")

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="does not exist in the rule catalogs"):
        load_case_bundles(root=case_tree.root)


def test_rule_version_mismatch_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard = hard_of(data)
        hard["required_rule_triggers"] = [
            {
                "rule_id": "block_public_llm_for_private_data",
                "rule_version": "9.9.9",
                "evidence": ["excluded_options"],
            }
        ]

    _raw_edit(case_tree, "expected", CASE_02, mutate)
    with pytest.raises(CaseLoadError, match="declares version '9.9.9'"):
        load_case_bundles(root=case_tree.root)


def test_unknown_confirmation_code_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data)["required_confirmation_codes"] = ["not_a_real_confirmation"]

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="T2 confirmation catalogue"):
        load_case_bundles(root=case_tree.root)


# ---------------------------------------------------------------------------
# Rule catalog cross-check
# ---------------------------------------------------------------------------


def test_rule_catalog_version_change_breaks_trigger_reference(case_tree: CaseTree) -> None:
    case_tree.edit_rule_text(
        "constraints.yaml",
        lambda text: text.replace(
            'id: block_public_llm_for_private_data\n    version: "1.0.0"',
            'id: block_public_llm_for_private_data\n    version: "1.0.1"',
            1,
        ),
    )
    with pytest.raises(CaseLoadError, match="rule catalog has '1.0.1'"):
        load_case_bundles(root=case_tree.root)


def test_missing_rule_in_catalog_is_rejected(case_tree: CaseTree) -> None:
    case_tree.edit_rule_text(
        "constraints.yaml",
        lambda text: text.replace(
            "id: block_public_llm_for_private_data",
            "id: block_public_llm_for_private_data_removed",
            1,
        ),
    )
    with pytest.raises(CaseLoadError, match="does not exist in the rule catalogs"):
        load_case_bundles(root=case_tree.root)


# ---------------------------------------------------------------------------
# Definition/expected pairing: id, version, variant, description
# ---------------------------------------------------------------------------


def test_version_mismatch_between_definition_and_expected_is_rejected(
    case_tree: CaseTree,
) -> None:
    case_tree.edit("expected", CASE_01, lambda data: data.update({"version": "1.0.1"}))
    with pytest.raises(CaseLoadError, match="does not match expected version"):
        load_case_bundles(root=case_tree.root)


def test_case_id_mismatch_with_file_name_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["id"] = CASE_02

    _raw_edit(case_tree, "definitions", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="must match the file name"):
        load_case_bundles(root=case_tree.root)


def test_definition_and_expected_id_mismatch_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["id"] = CASE_02

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="must match the file name"):
        load_case_bundles(root=case_tree.root)


def test_variant_id_mismatch_between_sides_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["variants"][0]["variant_id"] = "other_variant"

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError):
        load_case_bundles(root=case_tree.root)


def test_variant_order_mismatch_on_case_10_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["variants"].reverse()

    _raw_edit(case_tree, "expected", CASE_10, mutate)
    with pytest.raises(CaseLoadError):
        load_case_bundles(root=case_tree.root)


def test_missing_variant_on_expected_side_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["variants"] = data["variants"][:1]

    _raw_edit(case_tree, "expected", CASE_10, mutate)
    with pytest.raises(CaseLoadError, match="must cover variants"):
        load_case_bundles(root=case_tree.root)


def test_variant_description_mismatch_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant_of(data)["description"] = variant_of(data)["description"] + "（已修改）"

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="description must match"):
        load_case_bundles(root=case_tree.root)


def test_case_description_mismatch_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["description"] = data["description"] + "（已修改）"

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="description and expected description must match"):
        load_case_bundles(root=case_tree.root)


def test_case_id_not_in_fixed_catalogue_is_rejected(case_tree: CaseTree) -> None:
    with pytest.raises(CaseLoadError, match="unknown case id"):
        load_case_bundle("case_99_not_a_case", root=case_tree.root)


# ---------------------------------------------------------------------------
# Duplicate / missing files
# ---------------------------------------------------------------------------


def test_missing_expected_file_is_rejected(case_tree: CaseTree) -> None:
    case_tree.path("expected", CASE_03).unlink()
    with pytest.raises(CaseLoadError, match="missing case files"):
        load_case_bundles(root=case_tree.root)


def test_missing_definition_file_is_rejected(case_tree: CaseTree) -> None:
    case_tree.path("definitions", CASE_03).unlink()
    with pytest.raises(CaseLoadError, match="missing case files"):
        load_case_bundles(root=case_tree.root)


def test_duplicate_variant_id_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        data["variants"].append(dict(data["variants"][0]))

    _raw_edit(case_tree, "definitions", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unexpected_extra_file_is_rejected(case_tree: CaseTree) -> None:
    shutil.copy2(
        case_tree.path("definitions", CASE_01),
        case_tree.path("definitions", CASE_01).with_name("extra_notes.json"),
    )
    with pytest.raises(CaseLoadError, match="unexpected case file"):
        load_case_bundles(root=case_tree.root)


def test_duplicate_case_file_names_are_rejected(case_tree: CaseTree) -> None:
    # A duplicate case definition under another fixed id is an unexpected case
    # file / duplicate for that id and must never be loaded as a second case.
    shutil.copy2(
        case_tree.path("definitions", CASE_01),
        case_tree.path("definitions", CASE_02),
    )
    with pytest.raises(CaseLoadError, match="must match the file name"):
        load_case_bundles(root=case_tree.root)


def test_duplicate_json_keys_are_rejected(case_tree: CaseTree) -> None:
    case_tree.edit_text(
        "definitions",
        CASE_01,
        lambda text: text.replace(
            '"version": "1.0.0",',
            '"version": "1.0.0",\n  "version": "1.0.0",',
            1,
        ),
    )
    with pytest.raises(CaseLoadError, match="duplicate JSON key"):
        load_case_bundles(root=case_tree.root)


# ---------------------------------------------------------------------------
# Illegal tolerances
# ---------------------------------------------------------------------------


def _tolerance(data: dict[str, Any], metric: str) -> dict[str, Any]:
    for rule in variant_of(data)["numeric_tolerance"]["rules"]:
        if rule["metric"] == metric:
            return rule
    raise AssertionError(f"tolerance metric {metric!r} not found")


def _edit_tolerance(case_tree: CaseTree, case_id: str, metric: str, updater) -> None:
    def mutate(data: dict[str, Any]) -> None:
        updater(_tolerance(data, metric))

    _raw_edit(case_tree, "expected", case_id, mutate)


def test_negative_absolute_tolerance_is_rejected(case_tree: CaseTree) -> None:
    _edit_tolerance(
        case_tree,
        CASE_01,
        "rank_position",
        lambda rule: rule.update({"absolute": -1.0}),
    )
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_relative_tolerance_above_one_is_rejected(case_tree: CaseTree) -> None:
    _edit_tolerance(
        case_tree,
        CASE_01,
        "weighted_score_points",
        lambda rule: rule.update({"relative": 1.5}),
    )
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_zero_zero_tolerance_is_rejected(case_tree: CaseTree) -> None:
    _edit_tolerance(
        case_tree,
        CASE_01,
        "rank_position",
        lambda rule: rule.update({"relative": 0.0, "absolute": 0.0}),
    )
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_tolerance_unit_mismatch_is_rejected(case_tree: CaseTree) -> None:
    _edit_tolerance(
        case_tree,
        CASE_01,
        "rank_position",
        lambda rule: rule.update({"unit": "ratio"}),
    )
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_tolerance_metric_is_rejected(case_tree: CaseTree) -> None:
    _edit_tolerance(
        case_tree,
        CASE_01,
        "rank_position",
        lambda rule: rule.update({"metric": "latency_ms", "unit": "score_points"}),
    )
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_duplicate_tolerance_metric_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        rules = variant_of(data)["numeric_tolerance"]["rules"]
        rules.append(dict(rules[0]))

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_non_finite_tolerance_json_token_is_rejected(case_tree: CaseTree) -> None:
    case_tree.edit_text(
        "expected",
        CASE_02,
        lambda text: text.replace('"absolute": 1.0', '"absolute": NaN', 1),
    )
    with pytest.raises(CaseLoadError, match="non-finite JSON number"):
        load_case_bundles(root=case_tree.root)


def test_tolerance_must_not_be_empty(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant_of(data)["numeric_tolerance"]["rules"] = []

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


# ---------------------------------------------------------------------------
# Consistency validators on case models
# ---------------------------------------------------------------------------


def test_soft_preferences_absent_without_reason_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant = variant_of(data, "hard_budget_no_candidate")
        assert variant["soft_preferences"] is None
        variant["soft_preferences_absent_reason"] = None

    _raw_edit(case_tree, "expected", CASE_10, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_soft_preferences_absent_reason_with_soft_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant_of(data)["soft_preferences_absent_reason"] = "不应同时存在"

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_soft_preferred_architecture_forbidden_by_hard_is_rejected(
    case_tree: CaseTree,
) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant_of(data)["soft_preferences"]["preferred_architecture_order"].append(
            "private_single_node"
        )

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="soft preferred architectures include forbidden"):
        load_case_bundles(root=case_tree.root)


def test_dimension_weights_must_sum_to_one(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant_of(data)["soft_preferences"]["dimension_weights"][0]["weight"] = 0.9

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_rule_both_required_and_forbidden_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data).setdefault("forbidden_rule_ids", []).append(
            "block_public_llm_for_private_data"
        )

    _raw_edit(case_tree, "expected", CASE_02, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_component_both_required_and_forbidden_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data).setdefault("forbidden_components", []).append("retrieval_service")

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unsatisfiable_required_architecture_group_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data)["required_architecture_any_of"] = [["private_single_node", "distributed"]]

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_empty_allowed_statuses_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard_of(data)["allowed_statuses"] = []

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_duplicate_required_rule_trigger_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        hard = hard_of(data)
        hard["required_rule_triggers"].append(dict(hard["required_rule_triggers"][0]))

    _raw_edit(case_tree, "expected", CASE_02, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)


def test_unknown_soft_tier_is_rejected(case_tree: CaseTree) -> None:
    def mutate(data: dict[str, Any]) -> None:
        variant_of(data)["soft_preferences"]["preferred_tier_order"].append("ultra_quality")

    _raw_edit(case_tree, "expected", CASE_01, mutate)
    with pytest.raises(CaseLoadError, match="case validation failed"):
        load_case_bundles(root=case_tree.root)
