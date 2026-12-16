"""Phase 3 strategy policy catalog tests (T5).

Covers loading/validation of ``rules/policies.yaml``, the traceable policy
semantics (zero hard budget cap, high concurrency/scalability, local
infrastructure + GPU precondition) and strict-schema negative controls.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.schemas.common import Confidence
from app.schemas.policy_rules import (
    POLICY_RULE_KIND,
    PolicyAllCondition,
    PolicyAnyCondition,
    PolicyCatalog,
    PolicyCategory,
    PolicyNotCondition,
    RangeBound,
    RangeBoundCondition,
    RangeField,
    RangeOperator,
    RuleCatalogSet,
)
from app.schemas.rules import (
    AllCondition,
    AnyCondition,
    FieldComparison,
    FieldOperator,
    NotCondition,
)
from app.services.catalog_loader import (
    CatalogLoadError,
    load_constraints,
    load_policies,
    load_recommendations,
    load_rule_catalogs,
    load_rules,
    load_yaml_mapping,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_POLICY_IDS = (
    "zero_hard_budget_cap",
    "local_infrastructure_gpu_precondition",
    "high_concurrency_requires_scalable_architecture",
)


@pytest.fixture(scope="module")
def policies() -> PolicyCatalog:
    return load_policies(PROJECT_ROOT)


@pytest.fixture(scope="module")
def rule_set() -> RuleCatalogSet:
    return load_rule_catalogs(PROJECT_ROOT)


def _documents() -> dict[str, dict[str, Any]]:
    directory = PROJECT_ROOT / "rules"
    return {
        name: load_yaml_mapping(directory / f"{name}.yaml")
        for name in ("constraints", "recommendations", "policies")
    }


def _write_rules(root: Path, documents: dict[str, dict[str, Any]]) -> None:
    directory = root / "rules"
    directory.mkdir(parents=True, exist_ok=True)
    for name, document in documents.items():
        (directory / f"{name}.yaml").write_text(
            yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )


def _raw_rule(
    documents: dict[str, dict[str, Any]], rule_id: str
) -> dict[str, Any]:
    for rule in documents["policies"]["rules"]:
        if rule["id"] == rule_id:
            return rule
    raise AssertionError(f"policy rule not found: {rule_id}")


def _comparisons(condition: Any) -> list[FieldComparison | RangeBoundCondition]:
    if isinstance(condition, (FieldComparison, RangeBoundCondition)):
        return [condition]
    if isinstance(
        condition, (AllCondition, AnyCondition, PolicyAllCondition, PolicyAnyCondition)
    ):
        result: list[FieldComparison | RangeBoundCondition] = []
        for child in condition.conditions:
            result.extend(_comparisons(child))
        return result
    if isinstance(condition, NotCondition):
        return _comparisons(condition.condition)
    return []


def _enum_values(items: Any) -> list[str]:
    return [getattr(item, "value", item) for item in items]


# ---------------------------------------------------------------------------
# Loading / metadata / ids / versions
# ---------------------------------------------------------------------------
class TestPolicyCatalogLoading:
    def test_policies_load_and_align_with_rule_set(
        self, policies: PolicyCatalog, rule_set: RuleCatalogSet
    ) -> None:
        assert isinstance(policies, PolicyCatalog)
        assert load_policies() == policies
        assert load_policies(PROJECT_ROOT) == policies
        assert load_rule_catalogs() == rule_set
        assert rule_set.policies == policies

    def test_catalog_metadata(self, policies: PolicyCatalog) -> None:
        assert policies.schema_version == "1.0.0"
        assert policies.catalog_type == "policies"
        assert policies.catalog_version == "1.0.0"
        assert policies.created_at.tzinfo is not None
        assert policies.source_versions.root
        assert policies.assumptions
        assert policies.confidence is Confidence.MEDIUM
        assert policies.rules

    def test_policy_ids_versions_kinds_categories(self, policies: PolicyCatalog) -> None:
        rules = policies.rules
        assert tuple(rule.id for rule in rules) == EXPECTED_POLICY_IDS
        assert len(set(rule.id for rule in rules)) == len(rules)
        assert [rule.category for rule in rules] == [
            PolicyCategory.BUDGET,
            PolicyCategory.INFRASTRUCTURE,
            PolicyCategory.SCALABILITY,
        ]
        assert {rule.category for rule in rules} == set(PolicyCategory)
        for rule in rules:
            assert rule.kind == POLICY_RULE_KIND == "strategy_policy"
            assert rule.version == "1.0.0"
            assert rule.description.strip()
            assert rule.reason.strip()
            assert rule.source.strip()
            assert 1 <= rule.priority <= 1000
            assert rule.action.reason_code.value
            assert rule.action.unlock_conditions

    def test_all_policy_rule_ids_are_traceable_in_catalog_set(
        self, rule_set: RuleCatalogSet
    ) -> None:
        assert rule_set.catalog_versions == {
            "constraints": "1.0.0",
            "recommendations": "1.0.0",
            "policies": "1.0.0",
        }
        for rule_id in EXPECTED_POLICY_IDS:
            assert rule_set.rule_versions[rule_id] == "1.0.0"
            assert rule_id in rule_set.rule_ids
        # No id collision with the phase 1/2 catalogs.
        constraint_ids = {rule.id for rule in rule_set.constraints.rules}
        recommendation_ids = {rule.id for rule in rule_set.recommendations.rules}
        assert not (set(EXPECTED_POLICY_IDS) & constraint_ids)
        assert not (set(EXPECTED_POLICY_IDS) & recommendation_ids)
        # The phase 1/2 loaders remain untouched by the new catalog file.
        rules = load_rules(PROJECT_ROOT)
        assert rules.constraints == rule_set.constraints
        assert rules.recommendations == rule_set.recommendations
        assert load_constraints(PROJECT_ROOT) == rule_set.constraints
        assert load_recommendations(PROJECT_ROOT) == rule_set.recommendations

    def test_policy_rule_order_is_priority_descending(self, policies: PolicyCatalog) -> None:
        priorities = [rule.priority for rule in policies.rules]
        assert priorities == sorted(priorities, reverse=True)
        assert len(set(priorities)) == len(priorities)

    def test_serialization_roundtrip(self, policies: PolicyCatalog) -> None:
        assert PolicyCatalog.model_validate_json(policies.model_dump_json()) == policies


# ---------------------------------------------------------------------------
# Declared policy semantics
# ---------------------------------------------------------------------------
class TestPolicySemantics:
    def test_zero_hard_budget_policy(self, policies: PolicyCatalog) -> None:
        rule = next(rule for rule in policies.rules if rule.id == "zero_hard_budget_cap")
        assert rule.category is PolicyCategory.BUDGET
        assert rule.priority == 1000
        assert rule.action.reason_code.value == "budget_exceeded"
        assert _enum_values(rule.action.exclude_components) == [
            "public_llm_api",
            "local_llm_inference",
        ]
        assert _enum_values(rule.action.exclude_architectures) == [
            "lightweight_api",
            "private_single_node",
            "hybrid",
            "distributed",
        ]
        assert _enum_values(rule.action.require_capabilities) == []
        assert _enum_values(rule.action.require_confirmations) == []
        assert rule.action.unlock_conditions

        assert isinstance(rule.when, PolicyAllCondition)
        conditions = rule.when.conditions
        assert isinstance(conditions[0], FieldComparison)
        assert conditions[0].field == "budget_preferences.budget_is_hard_cap"
        assert conditions[0].op is FieldOperator.IS_TRUE
        one_time, monthly = conditions[1], conditions[2]
        assert isinstance(one_time, RangeBoundCondition)
        assert one_time.field is RangeField.ONE_TIME_BUDGET
        assert one_time.bound is RangeBound.UPPER
        assert one_time.op is RangeOperator.LESS_OR_EQUAL
        assert one_time.value == 0
        assert isinstance(monthly, RangeBoundCondition)
        assert monthly.field is RangeField.MONTHLY_BUDGET
        assert monthly.bound is RangeBound.UPPER
        assert monthly.op is RangeOperator.LESS_OR_EQUAL
        assert monthly.value == 0
        assert isinstance(conditions[3], PolicyNotCondition)
        assert isinstance(conditions[3].condition, FieldComparison)
        assert conditions[3].condition.field == "deployment.device_path"
        assert conditions[3].condition.op is FieldOperator.EQUALS
        assert conditions[3].condition.value == "existing"

    def test_high_concurrency_scalability_policy(self, policies: PolicyCatalog) -> None:
        rule = next(
            rule
            for rule in policies.rules
            if rule.id == "high_concurrency_requires_scalable_architecture"
        )
        assert rule.category is PolicyCategory.SCALABILITY
        assert _enum_values(rule.action.exclude_architectures) == [
            "lightweight_api",
            "private_single_node",
            "hybrid",
        ]
        assert _enum_values(rule.action.require_capabilities) == [
            "horizontal_scaling",
            "independent_component_scaling",
        ]
        assert _enum_values(rule.action.exclude_components) == []
        assert isinstance(rule.when, PolicyAnyCondition)
        conditions = rule.when.conditions
        assert isinstance(conditions[0], FieldComparison)
        assert conditions[0].field == "workload.request_concentration"
        assert conditions[0].op is FieldOperator.EQUALS
        assert conditions[0].value == "high"
        dau, qpu = conditions[1], conditions[2]
        assert isinstance(dau, RangeBoundCondition)
        assert dau.field is RangeField.DAILY_ACTIVE_USERS
        assert dau.bound is RangeBound.LOWER
        assert dau.op is RangeOperator.GREATER_OR_EQUAL
        assert dau.value == 1001
        assert isinstance(qpu, RangeBoundCondition)
        assert qpu.field is RangeField.QUESTIONS_PER_USER_PER_DAY
        assert qpu.bound is RangeBound.LOWER
        assert qpu.op is RangeOperator.GREATER_OR_EQUAL

    def test_local_infrastructure_gpu_precondition_policy(
        self, policies: PolicyCatalog
    ) -> None:
        rule = next(
            rule
            for rule in policies.rules
            if rule.id == "local_infrastructure_gpu_precondition"
        )
        assert rule.category is PolicyCategory.INFRASTRUCTURE
        assert rule.action.reason_code.value == "gpu_unavailable"
        assert _enum_values(rule.action.exclude_components) == ["local_llm_inference"]
        assert _enum_values(rule.action.exclude_architectures) == [
            "private_single_node",
            "distributed",
        ]
        assert isinstance(rule.when, PolicyAllCondition)
        conditions = rule.when.conditions
        assert isinstance(conditions[0], FieldComparison)
        assert conditions[0].field == "deployment.deployment_mode"
        assert conditions[0].op is FieldOperator.IN
        assert conditions[0].value == ["enterprise_local", "private_cloud"]
        assert isinstance(conditions[1], FieldComparison)
        assert conditions[1].field == "deployment.device_path"
        assert conditions[1].op is FieldOperator.EQUALS
        assert conditions[1].value == "existing"
        server_not_null, server_none_match = conditions[2], conditions[3]
        assert isinstance(server_not_null, FieldComparison)
        assert server_not_null.field == "deployment.servers"
        assert server_not_null.op is FieldOperator.NOT_NULL
        assert isinstance(server_none_match, FieldComparison)
        assert server_none_match.field == "deployment.servers"
        assert server_none_match.op is FieldOperator.NONE_MATCH
        element = server_none_match.element
        assert element is not None
        assert element.field == "gpu.mode"
        assert element.op == "in"
        assert element.value == ["catalog", "custom"]

    def test_policies_never_use_arbitrary_expressions(self) -> None:
        document = _documents()["policies"]
        assert "expression" not in document
        forbidden = {"expr", "expression", "eval", "script", "python", "formula"}

        def walk(node: Any) -> None:
            assert isinstance(node, dict)
            assert not (set(node) & forbidden)
            if "conditions" in node:
                for child in node["conditions"]:
                    walk(child)
            if "condition" in node:
                walk(node["condition"])

        for rule in document["rules"]:
            assert not (set(rule) & forbidden)
            walk(rule["when"])
            assert rule["kind"] == "strategy_policy"


# ---------------------------------------------------------------------------
# Strict schema / loader negative controls
# ---------------------------------------------------------------------------
class TestPolicyLoaderNegativeControls:
    def _assert_error(
        self, documents: dict[str, dict[str, Any]], root: Path, loader=load_policies
    ) -> None:
        _write_rules(root, documents)
        with pytest.raises(CatalogLoadError):
            loader(root)

    def test_unknown_fields_rejected(self, tmp_path: Path) -> None:
        documents = _documents()
        documents["policies"]["unexpected_section"] = {}
        self._assert_error(documents, tmp_path)

        documents = _documents()
        documents["policies"]["rules"][0]["qps"] = 5
        self._assert_error(documents, tmp_path)

        documents = _documents()
        _raw_rule(documents, "zero_hard_budget_cap")["action"]["eval"] = "drop()"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "high_concurrency_requires_scalable_architecture")
        rule["when"]["conditions"][0]["unknown_key"] = True
        self._assert_error(documents, tmp_path)

    def test_invalid_enums_operators_and_fields_rejected(self, tmp_path: Path) -> None:
        documents = _documents()
        documents["policies"]["rules"][0]["category"] = "made_up_category"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["when"]["conditions"][0]["op"] = "contains"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["when"]["conditions"][1]["field"] = "security.raw_documents_egress_allowed"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["when"]["conditions"][1]["op"] = "between"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["when"]["conditions"][1]["bound"] = "middle"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["when"]["conditions"][1]["value"] = -1
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "high_concurrency_requires_scalable_architecture")
        rule["action"]["require_capabilities"] = ["quantum_scaling"]
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "local_infrastructure_gpu_precondition")
        rule["when"]["conditions"][3]["element"]["op"] = "contains"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "local_infrastructure_gpu_precondition")
        rule["when"]["conditions"][3]["element"]["field"] = "gpu.not_real"
        self._assert_error(documents, tmp_path)

    def test_action_and_rule_shape_negatives(self, tmp_path: Path) -> None:
        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        for key in (
            "exclude_components",
            "exclude_architectures",
            "require_components",
            "require_capabilities",
            "require_confirmations",
        ):
            rule["action"].pop(key, None)
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["action"]["exclude_architectures"].append("lightweight_api")
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["action"]["reason_code"] = "not_a_reason"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["priority"] = 0
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["version"] = "1.0"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule.pop("id")
        self._assert_error(documents, tmp_path)

        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["kind"] = "hard_constraint"
        self._assert_error(documents, tmp_path)

    def test_duplicate_ids_and_missing_category_rule_rejected(self, tmp_path: Path) -> None:
        documents = _documents()
        rules = documents["policies"]["rules"]
        rules.append(copy.deepcopy(rules[0]))
        self._assert_error(documents, tmp_path)

        documents = _documents()
        documents["policies"]["rules"] = [
            rule
            for rule in documents["policies"]["rules"]
            if rule["category"] != "scalability"
        ]
        self._assert_error(documents, tmp_path)

        documents = _documents()
        documents["policies"]["rules"] = []
        self._assert_error(documents, tmp_path)

    def test_schema_version_and_catalog_version_rejected(self, tmp_path: Path) -> None:
        documents = _documents()
        documents["policies"]["schema_version"] = "2.0.0"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        documents["policies"]["catalog_version"] = "v1"
        self._assert_error(documents, tmp_path)

        documents = _documents()
        documents["policies"]["catalog_type"] = "constraints"
        self._assert_error(documents, tmp_path)

    def test_cross_catalog_id_collision_rejected(self, tmp_path: Path) -> None:
        documents = _documents()
        constraint_id = documents["constraints"]["rules"][0]["id"]
        _raw_rule(documents, "zero_hard_budget_cap")["id"] = constraint_id
        _write_rules(tmp_path, documents)
        load_constraints(tmp_path)
        load_recommendations(tmp_path)
        load_policies(tmp_path)
        with pytest.raises(CatalogLoadError):
            load_rule_catalogs(tmp_path)

    def test_missing_policies_file_rejected(self, tmp_path: Path) -> None:
        documents = _documents()
        documents.pop("policies")
        _write_rules(tmp_path, documents)
        with pytest.raises(CatalogLoadError):
            load_policies(tmp_path)
        with pytest.raises(CatalogLoadError):
            load_rule_catalogs(tmp_path)
        # Existing phase 1/2 loader still works without the phase 3 file.
        assert load_rules(tmp_path) == load_rules(PROJECT_ROOT)

    def test_duplicate_yaml_key_and_non_mapping_rejected(self, tmp_path: Path) -> None:
        documents = _documents()
        _write_rules(tmp_path, documents)
        target = tmp_path / "rules" / "policies.yaml"
        target.write_text(
            'schema_version: "1.0.0"\nschema_version: "1.0.0"\n', encoding="utf-8"
        )
        with pytest.raises(CatalogLoadError):
            load_policies(tmp_path)

        other = tmp_path / "non_mapping"
        directory = other / "rules"
        directory.mkdir(parents=True)
        (directory / "policies.yaml").write_text("- a\n- b\n", encoding="utf-8")
        with pytest.raises(CatalogLoadError):
            load_policies(other)

    def test_unknown_condition_type_rejected(self, tmp_path: Path) -> None:
        documents = _documents()
        rule = _raw_rule(documents, "zero_hard_budget_cap")
        rule["when"]["conditions"][0] = {
            "type": "expr",
            "expr": "budget <= 0",
        }
        self._assert_error(documents, tmp_path)
