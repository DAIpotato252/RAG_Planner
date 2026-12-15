"""Rule catalog declaration tests (T4).

Only the declared rule data and its structural validation are covered here;
condition evaluation, scoring and recommendation selection are out of scope.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.schemas.architectures import CapabilityId, ComponentId
from app.schemas.common import Confidence, ValueStatus
from app.schemas.rules import (
    PRECEDENCE_ORDER,
    TIER_OPTIMIZE_ORDER,
    AllCondition,
    AlwaysCondition,
    AnyCondition,
    ConditionType,
    ConfirmationCode,
    ConstraintCatalog,
    FieldComparison,
    FieldOperator,
    NotCondition,
    PrecedenceLevel,
    QualityFloorRule,
    RecommendationCatalog,
    RulesBundle,
    TierName,
    collect_rule_ids,
)
from app.services.catalog_loader import (
    CatalogLoadError,
    architecture_ids,
    capability_ids,
    component_ids,
    load_constraints,
    load_recommendations,
    load_rules,
    load_yaml_mapping,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SEMVER = r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$"

EXPECTED_CONSTRAINT_IDS = (
    "block_public_llm_for_private_data",
    "block_external_services_when_not_allowed",
    "fail_closed_on_unknown_data_boundary",
    "fail_closed_on_unknown_external_service_permission",
    "exclude_local_inference_without_gpu",
    "require_high_risk_safeguards",
    "require_acl_prefilter",
    "require_business_tool_for_realtime_order",
    "require_human_review_when_requested",
    "require_audit_when_requested",
    "require_citation_when_requested",
    "fail_closed_on_unknown_acl_requirement",
    "fail_closed_on_unknown_high_risk_safeguards",
    "fail_closed_on_unknown_realtime_integration",
    "require_budget_hard_cap_confirmation",
)
EXPECTED_RECOMMENDATION_IDS = (
    "tier_economic",
    "tier_balanced",
    "tier_high_quality",
    "quality_floor_default",
)
EXPECTED_RULE_FIELDS = {
    "security.raw_documents_egress_allowed",
    "security.user_query_egress_allowed",
    "security.retrieval_chunks_egress_allowed",
    "security.model_output_egress_allowed",
    "security.external_service_permission",
    "security.must_acl_prefilter",
    "security.acl_granularity",
    "security.must_human_review",
    "security.must_retain_audit",
    "security.must_provide_citation",
    "security.needs_realtime_business_systems",
    "project.query_types",
    "deployment.servers",
    "budget_preferences.budget_is_hard_cap",
}
EXPECTED_ELEMENT_FIELDS = {"gpu.mode"}
RULE_TOP_LEVEL_KEYS = {
    "id",
    "version",
    "priority",
    "kind",
    "category",
    "description",
    "reason",
    "source",
    "when",
    "action",
}
CONDITION_KEYS = {
    "always": {"type"},
    "all": {"type", "conditions"},
    "any": {"type", "conditions"},
    "not": {"type", "condition"},
    "compare": {"type", "field", "op", "value", "element"},
}
EXPRESSION_KEYS = {"expr", "expression", "eval", "script", "python", "formula", "lambda"}


@pytest.fixture(scope="module")
def bundle() -> RulesBundle:
    return load_rules(PROJECT_ROOT)


@pytest.fixture(scope="module")
def constraints():
    return load_constraints(PROJECT_ROOT)


@pytest.fixture(scope="module")
def recommendations():
    return load_recommendations(PROJECT_ROOT)


def _rule_documents() -> dict[str, dict[str, Any]]:
    directory = PROJECT_ROOT / "rules"
    return {
        "constraints": load_yaml_mapping(directory / "constraints.yaml"),
        "recommendations": load_yaml_mapping(directory / "recommendations.yaml"),
    }


def _write_rules(root: Path, documents: dict[str, dict[str, Any]]) -> None:
    directory = root / "rules"
    directory.mkdir(parents=True, exist_ok=True)
    for name, document in documents.items():
        (directory / f"{name}.yaml").write_text(
            yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )


def _raw_rule(documents: dict[str, dict[str, Any]], catalog: str, rule_id: str) -> dict[str, Any]:
    for rule in documents[catalog]["rules"]:
        if rule["id"] == rule_id:
            return rule
    raise AssertionError(f"rule not found: {rule_id}")


def _raw_rule_by_id(bundle: RulesBundle, rule_id: str):
    for rule in (
        *bundle.constraints.rules,
        *bundle.recommendations.rules,
    ):
        if rule.id == rule_id:
            return rule
    raise AssertionError(f"rule not found: {rule_id}")


def _enum_values(items: Any) -> list[str]:
    return [getattr(item, "value", item) for item in items]


def _comparisons(condition: Any) -> list[tuple[str, str, Any]]:
    """Flatten a condition tree into (field, op, value) comparison tuples."""
    if isinstance(condition, FieldComparison):
        value = condition.value
        if condition.element is not None:
            value = {
                "element_field": condition.element.field,
                "element_op": condition.element.op,
                "element_value": condition.element.value,
            }
        return [(condition.field, condition.op.value, value)]
    if isinstance(condition, (AllCondition, AnyCondition)):
        result: list[tuple[str, str, Any]] = []
        for child in condition.conditions:
            result.extend(_comparisons(child))
        return result
    if isinstance(condition, NotCondition):
        return _comparisons(condition.condition)
    if isinstance(condition, AlwaysCondition):
        return []
    raise AssertionError(f"unexpected condition node: {condition!r}")


def _assert_rules_error(
    documents: dict[str, dict[str, Any]], root: Path, loader=load_rules
) -> None:
    _write_rules(root, documents)
    with pytest.raises(CatalogLoadError):
        loader(root)


# ---------------------------------------------------------------------------
# Loading, ids, versions, provenance
# ---------------------------------------------------------------------------
class TestRulesCatalogLoading:
    def test_both_rule_catalogs_load(self, bundle: RulesBundle) -> None:
        assert isinstance(bundle, RulesBundle)
        assert isinstance(bundle.constraints, ConstraintCatalog)
        assert isinstance(bundle.recommendations, RecommendationCatalog)
        assert load_rules() == bundle
        assert load_constraints() == bundle.constraints
        assert load_recommendations() == bundle.recommendations
        assert load_rules(PROJECT_ROOT) == bundle

    def test_catalog_metadata(self, bundle: RulesBundle) -> None:
        assert bundle.constraints.schema_version == "1.0.0"
        assert bundle.constraints.catalog_type == "constraints"
        assert bundle.constraints.catalog_version == "1.0.0"
        assert bundle.recommendations.schema_version == "1.0.0"
        assert bundle.recommendations.catalog_type == "recommendations"
        assert bundle.recommendations.catalog_version == "1.0.0"
        for catalog in (bundle.constraints, bundle.recommendations):
            assert catalog.created_at.tzinfo is not None
            assert catalog.source_versions.root
            assert catalog.assumptions
            assert catalog.confidence is Confidence.MEDIUM

    def test_constraint_ids_versions_unique_and_ordered(self, bundle: RulesBundle) -> None:
        rules = bundle.constraints.rules
        assert tuple(rule.id for rule in rules) == EXPECTED_CONSTRAINT_IDS
        assert len(set(rule.id for rule in rules)) == len(rules)
        import re

        for rule in rules:
            assert re.match(SEMVER, rule.version), rule.version
            assert rule.version == "1.0.0"
            assert rule.kind == "hard_constraint"
            assert rule.description.strip()
            assert rule.reason.strip()
            assert rule.source.strip()
            assert 700 <= rule.priority <= 1000
        priorities = [rule.priority for rule in rules]
        assert priorities == sorted(priorities, reverse=True)
        assert len(set(priorities)) == len(priorities)

    def test_recommendation_ids_versions_unique(self, bundle: RulesBundle) -> None:
        rules = bundle.recommendations.rules
        assert tuple(rule.id for rule in rules) == EXPECTED_RECOMMENDATION_IDS
        for rule in rules:
            assert rule.version == "1.0.0"
            assert rule.description.strip()
            assert rule.reason.strip()
            assert rule.source.strip()
        assert collect_rule_ids(bundle) == EXPECTED_CONSTRAINT_IDS + EXPECTED_RECOMMENDATION_IDS
        ids = collect_rule_ids(bundle)
        assert len(ids) == len(set(ids))

    def test_priority_bands(self, bundle: RulesBundle) -> None:
        for rule in bundle.constraints.rules:
            has_exclusion = bool(
                rule.action.exclude_components or rule.action.exclude_architectures
            )
            if has_exclusion:
                assert 900 <= rule.priority <= 1000, rule.id
            else:
                assert 700 <= rule.priority <= 899, rule.id
        assert bundle.constraints.rules[0].priority == 1000
        tiers = [rule for rule in bundle.recommendations.rules if rule.kind == "tier_definition"]
        floors = [rule for rule in bundle.recommendations.rules if isinstance(rule, QualityFloorRule)]
        assert len(tiers) == 3
        assert len(floors) == 1
        for rule in tiers:
            assert 1 <= rule.priority <= 499
        for rule in floors:
            assert 500 <= rule.priority <= 699
        assert floors[0].id == "quality_floor_default"
        assert floors[0].priority == 600

    # -----------------------------------------------------------------------
    # Required hard-constraint semantics
    # -----------------------------------------------------------------------
    def test_data_egress_exclusion_and_unknown_fail_closed(
        self, bundle: RulesBundle
    ) -> None:
        blocked = _raw_rule_by_id(bundle, "block_public_llm_for_private_data")
        assert _enum_values(blocked.action.exclude_components) == ["public_llm_api"]
        assert _enum_values(blocked.action.exclude_architectures) == []
        assert blocked.action.require_confirmations == []
        comparisons = _comparisons(blocked.when)
        assert len(comparisons) == 4
        assert {field for field, _, _ in comparisons} == {
            "security.raw_documents_egress_allowed",
            "security.user_query_egress_allowed",
            "security.retrieval_chunks_egress_allowed",
            "security.model_output_egress_allowed",
        }
        assert {op for _, op, _ in comparisons} == {"is_false"}
        assert all(value is None for _, _, value in comparisons)

        fail_closed = _raw_rule_by_id(bundle, "fail_closed_on_unknown_data_boundary")
        assert _enum_values(fail_closed.action.exclude_components) == ["public_llm_api"]
        assert _enum_values(fail_closed.action.require_confirmations) == [
            ConfirmationCode.DATA_BOUNDARY_CONFIRMATION.value
        ]
        unknown_comparisons = _comparisons(fail_closed.when)
        assert {field for field, _, _ in unknown_comparisons} == {
            "security.raw_documents_egress_allowed",
            "security.user_query_egress_allowed",
            "security.retrieval_chunks_egress_allowed",
            "security.model_output_egress_allowed",
        }
        assert {op for _, op, _ in unknown_comparisons} == {"is_unknown"}

    def test_external_service_permission_semantics(self, bundle: RulesBundle) -> None:
        disallowed = _raw_rule_by_id(bundle, "block_external_services_when_not_allowed")
        assert _enum_values(disallowed.action.exclude_components) == ["public_llm_api"]
        assert _enum_values(disallowed.action.exclude_architectures) == [
            "lightweight_api",
            "hybrid",
        ]
        assert _comparisons(disallowed.when) == [
            ("security.external_service_permission", "equals", "not_allowed")
        ]

        unknown = _raw_rule_by_id(
            bundle, "fail_closed_on_unknown_external_service_permission"
        )
        assert _enum_values(unknown.action.exclude_components) == ["public_llm_api"]
        assert _enum_values(unknown.action.require_confirmations) == [
            ConfirmationCode.EXTERNAL_SERVICE_CONFIRMATION.value
        ]
        assert _comparisons(unknown.when) == [
            ("security.external_service_permission", "equals", "unknown")
        ]

    def test_acl_and_realtime_and_high_risk_semantics(self, bundle: RulesBundle) -> None:
        acl = _raw_rule_by_id(bundle, "require_acl_prefilter")
        assert _enum_values(acl.action.require_capabilities) == ["acl_prefilter"]
        acl_comparisons = _comparisons(acl.when)
        assert ("security.must_acl_prefilter", "is_true", None) in acl_comparisons
        assert (
            "security.acl_granularity",
            "in",
            ["department", "role", "document_or_individual"],
        ) in acl_comparisons

        realtime = _raw_rule_by_id(bundle, "require_business_tool_for_realtime_order")
        assert _enum_values(realtime.action.require_components) == ["business_api_tool"]
        realtime_comparisons = _comparisons(realtime.when)
        assert ("project.query_types", "contains", "realtime_business_query") in realtime_comparisons
        assert (
            "security.needs_realtime_business_systems",
            "is_true",
            None,
        ) in realtime_comparisons

        high_risk = _raw_rule_by_id(bundle, "require_high_risk_safeguards")
        assert _enum_values(high_risk.action.require_capabilities) == [
            "citation",
            "audit",
            "human_review",
        ]
        assert _comparisons(high_risk.when) == [
            ("project.query_types", "contains", "high_risk_decision_support")
        ]

    def test_explicit_safeguard_requirements(self, bundle: RulesBundle) -> None:
        human = _raw_rule_by_id(bundle, "require_human_review_when_requested")
        assert _comparisons(human.when) == [
            ("security.must_human_review", "is_true", None)
        ]
        assert _enum_values(human.action.require_capabilities) == ["human_review"]

        audit = _raw_rule_by_id(bundle, "require_audit_when_requested")
        assert _comparisons(audit.when) == [("security.must_retain_audit", "is_true", None)]
        assert _enum_values(audit.action.require_capabilities) == ["audit"]

        citation = _raw_rule_by_id(bundle, "require_citation_when_requested")
        assert _comparisons(citation.when) == [
            ("security.must_provide_citation", "is_true", None)
        ]
        assert _enum_values(citation.action.require_capabilities) == ["citation"]

    def test_unknown_fail_closed_safeguards(self, bundle: RulesBundle) -> None:
        acl_unknown = _raw_rule_by_id(bundle, "fail_closed_on_unknown_acl_requirement")
        assert _enum_values(acl_unknown.action.require_capabilities) == ["acl_prefilter"]
        assert _enum_values(acl_unknown.action.require_confirmations) == [
            ConfirmationCode.ACL_REQUIREMENT_CONFIRMATION.value
        ]
        acl_comparisons = _comparisons(acl_unknown.when)
        assert ("security.acl_granularity", "equals", "unknown") in acl_comparisons
        assert ("security.must_acl_prefilter", "is_unknown", None) in acl_comparisons

        high_risk_unknown = _raw_rule_by_id(
            bundle, "fail_closed_on_unknown_high_risk_safeguards"
        )
        assert isinstance(high_risk_unknown.when, AllCondition)
        assert _enum_values(high_risk_unknown.action.require_capabilities) == [
            "citation",
            "audit",
            "human_review",
        ]
        assert _enum_values(high_risk_unknown.action.require_confirmations) == [
            ConfirmationCode.HIGH_RISK_SAFEGUARDS_CONFIRMATION.value
        ]
        high_comparisons = _comparisons(high_risk_unknown.when)
        assert ("project.query_types", "contains", "high_risk_decision_support") in high_comparisons
        assert {op for field, op, _ in high_comparisons if field != "project.query_types"} == {
            "is_unknown"
        }

        realtime_unknown = _raw_rule_by_id(
            bundle, "fail_closed_on_unknown_realtime_integration"
        )
        assert _comparisons(realtime_unknown.when) == [
            ("security.needs_realtime_business_systems", "is_unknown", None)
        ]
        assert _enum_values(realtime_unknown.action.require_confirmations) == [
            ConfirmationCode.REALTIME_INTEGRATION_CONFIRMATION.value
        ]

        budget_unknown = _raw_rule_by_id(bundle, "require_budget_hard_cap_confirmation")
        assert _comparisons(budget_unknown.when) == [
            ("budget_preferences.budget_is_hard_cap", "is_unknown", None)
        ]
        assert _enum_values(budget_unknown.action.require_confirmations) == [
            ConfirmationCode.BUDGET_CAP_CONFIRMATION.value
        ]

    def test_gpu_exclusion_rule(self, bundle: RulesBundle) -> None:
        rule = _raw_rule_by_id(bundle, "exclude_local_inference_without_gpu")
        assert rule.category.value == "resource_feasibility"
        assert _enum_values(rule.action.exclude_components) == ["local_llm_inference"]
        assert _enum_values(rule.action.exclude_architectures) == [
            "private_single_node",
            "distributed",
        ]
        assert isinstance(rule.when, AllCondition)
        comparisons = _comparisons(rule.when)
        assert comparisons[0] == ("deployment.servers", "not_null", None)
        assert comparisons[1] == (
            "deployment.servers",
            "none_match",
            {
                "element_field": "gpu.mode",
                "element_op": "in",
                "element_value": ["catalog", "custom"],
            },
        )

    # -----------------------------------------------------------------------
    # Declarative structure (no arbitrary expressions), vocabulary reuse
    # -----------------------------------------------------------------------
    def test_conditions_are_declarative_data(self) -> None:
        documents = _rule_documents()
        fields: set[str] = set()
        element_fields: set[str] = set()
        ops: set[str] = set()
        type_values = {item.value for item in ConditionType}
        op_values = {item.value for item in FieldOperator}

        def walk(node: Any, context: str) -> None:
            assert isinstance(node, dict), f"{context}: condition must be a mapping"
            node_type = node.get("type")
            assert node_type in type_values, f"{context}: invalid condition type {node_type!r}"
            assert set(node) <= CONDITION_KEYS[node_type], (
                f"{context}: unexpected condition keys {sorted(set(node) - CONDITION_KEYS[node_type])}"
            )
            assert not (set(node) & EXPRESSION_KEYS), context
            if node_type in ("all", "any"):
                assert isinstance(node["conditions"], list)
                assert len(node["conditions"]) >= 1
                for child in node["conditions"]:
                    walk(child, context)
            elif node_type == "not":
                walk(node["condition"], context)
            elif node_type == "compare":
                assert isinstance(node["field"], str) and node["field"]
                assert node["op"] in op_values, context
                fields.add(node["field"])
                ops.add(node["op"])
                if "element" in node:
                    element = node["element"]
                    assert set(element) <= {"field", "op", "value"}
                    assert isinstance(element["field"], str) and element["field"]
                    element_fields.add(element["field"])

        for catalog_name, catalog_doc in documents.items():
            assert not (set(catalog_doc) & EXPRESSION_KEYS)
            for rule in catalog_doc["rules"]:
                context = f"{catalog_name}/{rule.get('id')}"
                assert set(rule) == RULE_TOP_LEVEL_KEYS, context
                assert not (set(rule) & EXPRESSION_KEYS), context
                walk(rule["when"], context)

        assert fields == EXPECTED_RULE_FIELDS
        assert element_fields == EXPECTED_ELEMENT_FIELDS
        assert {"is_true", "is_false", "is_unknown", "equals", "contains", "not_null", "none_match", "in"} <= ops

    def test_actions_use_stable_vocabulary_only(self, bundle: RulesBundle) -> None:
        components = set(component_ids())
        architectures = set(architecture_ids())
        capabilities = set(capability_ids())
        confirmations = {item.value for item in ConfirmationCode}
        assert components  # vocabulary is populated by the four templates
        for rule in bundle.constraints.rules:
            action = rule.action
            effects = (
                action.exclude_components
                + action.exclude_architectures
                + action.require_components
                + action.require_capabilities
                + action.require_confirmations
            )
            assert effects, rule.id
            for component in action.exclude_components + action.require_components:
                assert component.value in components, rule.id
            for architecture in action.exclude_architectures:
                assert architecture.value in architectures, rule.id
            for capability in action.require_capabilities:
                assert capability.value in capabilities, rule.id
            for confirmation in action.require_confirmations:
                assert confirmation.value in confirmations, rule.id
            assert len(action.exclude_components) == len(set(action.exclude_components)), rule.id
        assert set(architecture_ids()) == {
            "lightweight_api",
            "private_single_node",
            "hybrid",
            "distributed",
        }
        assert ComponentId.PUBLIC_LLM_API.value in components
        assert ComponentId.LOCAL_LLM_INFERENCE.value in components
        assert CapabilityId.ACL_PREFILTER.value in capabilities

    def test_no_unsourced_numeric_rule_values(self) -> None:
        documents = _rule_documents()

        def numeric_paths(value: Any, path: tuple[Any, ...] = ()):
            if isinstance(value, dict):
                for key, item in value.items():
                    yield from numeric_paths(item, (*path, key))
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    yield from numeric_paths(item, (*path, index))
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                yield path, value

        for catalog_name, catalog_doc in documents.items():
            numeric = list(numeric_paths(catalog_doc))
            for path, value in numeric:
                assert path[-1] == "priority", (
                    f"{catalog_name}: unsourced numeric value {value} at {path[:-1]}"
                )

    # -----------------------------------------------------------------------
    # Tier and quality floor declaration semantics
    # -----------------------------------------------------------------------
    def test_three_tiers_and_quality_floor_declared(
        self, bundle: RulesBundle
    ) -> None:
        rec = bundle.recommendations
        tiers = [rule for rule in rec.rules if rule.kind == "tier_definition"]
        floors = [rule for rule in rec.rules if isinstance(rule, QualityFloorRule)]
        assert len(tiers) == 3
        assert len(floors) == 1

        by_id = {rule.id: rule for rule in rec.rules}
        expected_tier_by_id = {
            "tier_economic": TierName.ECONOMIC,
            "tier_balanced": TierName.BALANCED,
            "tier_high_quality": TierName.HIGH_QUALITY,
        }
        for rule_id, tier in expected_tier_by_id.items():
            rule = by_id[rule_id]
            assert rule.kind == "tier_definition"
            assert rule.category == "tier"
            assert isinstance(rule.when, AlwaysCondition)
            assert rule.action.tier is tier
            assert _enum_values(rule.action.precedence) == [
                level.value for level in PRECEDENCE_ORDER
            ]
            assert (
                tuple(rule.action.optimize_order)
                == TIER_OPTIMIZE_ORDER[tier]
            )
            assert rule.action.is_default is (tier is TierName.BALANCED)

        floor = by_id["quality_floor_default"]
        assert floor.kind == "quality_floor"
        assert floor.category == "quality_floor"
        assert isinstance(floor.when, AlwaysCondition)
        action = floor.action
        assert _enum_values(action.precedence) == ["hard_constraints", "quality_floor", "cost_and_preferences"]
        assert set(_enum_values(action.mandatory_capabilities)) == {
            "acl_prefilter",
            "citation",
            "audit",
            "human_review",
        }
        assert action.quantitative_thresholds.status is ValueStatus.UNKNOWN
        assert action.quantitative_thresholds.value is None
        assert action.on_violation == "exclude_candidate"

    def test_cost_contract_is_explicitly_unknown(self, bundle: RulesBundle) -> None:
        contract = bundle.recommendations.cost_contract
        assert contract.cost_module_status == "not_implemented"
        assert contract.amount_status == "unknown"
        assert contract.amounts is None
        assert contract.notes.strip()
        payload = bundle.recommendations.model_dump(mode="json")
        cost_contract = payload["cost_contract"]
        assert cost_contract["amount_status"] == "unknown"
        assert cost_contract["amounts"] is None

    def test_precedence_puts_cost_last_everywhere(self, bundle: RulesBundle) -> None:
        expected = [level.value for level in PRECEDENCE_ORDER]
        assert expected == ["hard_constraints", "quality_floor", "cost_and_preferences"]
        for rule in bundle.recommendations.rules:
            assert _enum_values(rule.action.precedence) == expected, rule.id
        floor = _raw_rule_by_id(bundle, "quality_floor_default")
        assert set(_enum_values(floor.action.mandatory_capabilities)) >= {
            "acl_prefilter",
            "citation",
            "audit",
            "human_review",
        }
        for capability in floor.action.mandatory_capabilities:
            assert capability.value in set(capability_ids())

    # -----------------------------------------------------------------------
    # Serialization round-trips
    # -----------------------------------------------------------------------
    def test_rules_serialization_roundtrip_in_process(self, bundle: RulesBundle) -> None:
        for catalog in (bundle.constraints, bundle.recommendations):
            assert type(catalog).model_validate_json(catalog.model_dump_json()) == catalog
        assert RulesBundle.model_validate_json(bundle.model_dump_json()) == bundle

    def test_rules_serialization_roundtrip_through_loader(
        self, bundle: RulesBundle, tmp_path: Path
    ) -> None:
        documents = {
            "constraints": bundle.constraints.model_dump(mode="json"),
            "recommendations": bundle.recommendations.model_dump(mode="json"),
        }
        _write_rules(tmp_path, documents)
        reloaded = load_rules(tmp_path)
        assert reloaded == bundle
        assert collect_rule_ids(reloaded) == collect_rule_ids(bundle)
        assert reloaded.constraints.model_dump_json() == bundle.constraints.model_dump_json()
        assert (
            reloaded.recommendations.model_dump_json()
            == bundle.recommendations.model_dump_json()
        )


# ---------------------------------------------------------------------------
# Loader negative controls
# ---------------------------------------------------------------------------
class TestRulesLoaderNegativeControls:
    def test_duplicate_constraint_rule_id_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        rules = documents["constraints"]["rules"]
        rules.append(copy.deepcopy(rules[0]))
        _assert_rules_error(documents, tmp_path, load_constraints)

    def test_duplicate_recommendation_rule_id_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        rules = documents["recommendations"]["rules"]
        rules.append(copy.deepcopy(rules[0]))
        _assert_rules_error(documents, tmp_path, load_recommendations)

    def test_duplicate_rule_id_across_catalogs_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        duplicate = copy.deepcopy(
            _raw_rule(documents, "recommendations", "quality_floor_default")
        )
        duplicate["id"] = "block_public_llm_for_private_data"
        documents["recommendations"]["rules"].append(duplicate)
        _write_rules(tmp_path, documents)
        load_constraints(tmp_path)
        load_recommendations(tmp_path)
        with pytest.raises(CatalogLoadError):
            load_rules(tmp_path)

    def test_unknown_rule_or_catalog_field_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        documents["constraints"]["rules"][0]["qps"] = 5
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        documents["constraints"]["unexpected_section"] = {}
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        documents["recommendations"]["rules"][0]["expression"] = "cost < 10"
        _assert_rules_error(documents, tmp_path, load_recommendations)

    def test_invalid_rule_enums_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        documents["constraints"]["rules"][0]["category"] = "made_up_category"
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "require_high_risk_safeguards")
        rule["action"]["require_capabilities"].append("quantum_capability")
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "fail_closed_on_unknown_data_boundary")
        rule["action"]["require_confirmations"] = ["unknown_confirmation"]
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "require_acl_prefilter")
        rule["action"]["exclude_components"] = ["quantum_llm_component"]
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "block_external_services_when_not_allowed")
        rule["action"]["exclude_architectures"] = ["quantum_architecture"]
        _assert_rules_error(documents, tmp_path, load_constraints)

    def test_invalid_condition_field_op_or_value_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "require_acl_prefilter")
        rule["when"]["conditions"][0]["field"] = "security.not_a_real_field"
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "require_acl_prefilter")
        rule["when"]["conditions"][0]["op"] = "regex"
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "require_acl_prefilter")
        rule["when"]["conditions"][1]["value"].append("planet")
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "block_external_services_when_not_allowed")
        rule["when"]["value"] = "maybe"
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "exclude_local_inference_without_gpu")
        rule["when"]["conditions"][1]["element"]["value"].append("borrowed")
        _assert_rules_error(documents, tmp_path, load_constraints)

    def test_arbitrary_expression_or_malformed_condition_rejected(
        self, tmp_path: Path
    ) -> None:
        documents = _rule_documents()
        _raw_rule(documents, "constraints", "block_public_llm_for_private_data")["when"] = (
            "security.raw_documents_egress_allowed == false"
        )
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "block_public_llm_for_private_data")
        rule["when"]["conditions"][0].pop("op")
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "require_acl_prefilter")
        rule["when"]["unexpected"] = True
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "require_acl_prefilter")
        rule["when"]["conditions"][0]["value"] = True
        _assert_rules_error(documents, tmp_path, load_constraints)

    def test_nested_all_condition_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "exclude_local_inference_without_gpu")
        rule["when"]["conditions"][0] = {
            "type": "all",
            "conditions": [rule["when"]["conditions"][0]],
        }
        _assert_rules_error(documents, tmp_path, load_constraints)

    def test_empty_or_unknown_action_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        _raw_rule(documents, "constraints", "block_public_llm_for_private_data")["action"] = {}
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        rule = _raw_rule(documents, "constraints", "block_public_llm_for_private_data")
        rule["action"]["eval"] = "drop(public_llm_api)"
        _assert_rules_error(documents, tmp_path, load_constraints)

    def test_invalid_priority_bands_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        _raw_rule(documents, "constraints", "block_public_llm_for_private_data")["priority"] = 650
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        _raw_rule(documents, "constraints", "require_acl_prefilter")["priority"] = 950
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        _raw_rule(documents, "recommendations", "tier_economic")["priority"] = 500
        _assert_rules_error(documents, tmp_path, load_recommendations)

        documents = _rule_documents()
        _raw_rule(documents, "recommendations", "quality_floor_default")["priority"] = 100
        _assert_rules_error(documents, tmp_path, load_recommendations)

    def test_invalid_rule_or_catalog_version_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        documents["constraints"]["rules"][0]["version"] = "1.0"
        _assert_rules_error(documents, tmp_path, load_constraints)

        documents = _rule_documents()
        documents["recommendations"]["catalog_version"] = "v1"
        _assert_rules_error(documents, tmp_path, load_recommendations)

        documents = _rule_documents()
        documents["constraints"]["schema_version"] = "2.0.0"
        _assert_rules_error(documents, tmp_path, load_constraints)

    def test_tier_semantics_negative_controls(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        _raw_rule(documents, "recommendations", "tier_economic")["action"]["is_default"] = True
        _assert_rules_error(documents, tmp_path, load_recommendations)

        documents = _rule_documents()
        _raw_rule(documents, "recommendations", "tier_balanced")["action"]["is_default"] = False
        _assert_rules_error(documents, tmp_path, load_recommendations)

        documents = _rule_documents()
        _raw_rule(documents, "recommendations", "tier_economic")["action"]["precedence"] = [
            "quality_floor",
            "hard_constraints",
            "cost_and_preferences",
        ]
        _assert_rules_error(documents, tmp_path, load_recommendations)

        documents = _rule_documents()
        _raw_rule(documents, "recommendations", "tier_economic")["action"]["optimize_order"] = [
            "minimize_monthly_cost"
        ]
        _assert_rules_error(documents, tmp_path, load_recommendations)

        documents = _rule_documents()
        _raw_rule(documents, "recommendations", "tier_high_quality")["action"]["tier"] = "economic"
        _assert_rules_error(documents, tmp_path, load_recommendations)

    def test_quality_floor_negative_controls(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        rule = _raw_rule(documents, "recommendations", "quality_floor_default")
        rule["action"]["mandatory_capabilities"].remove("acl_prefilter")
        _assert_rules_error(documents, tmp_path, load_recommendations)

        documents = _rule_documents()
        rule = _raw_rule(documents, "recommendations", "quality_floor_default")
        rule["action"]["quantitative_thresholds"] = {"status": "known", "value": "score >= 0.9"}
        _assert_rules_error(documents, tmp_path, load_recommendations)

        documents = _rule_documents()
        rule = _raw_rule(documents, "recommendations", "quality_floor_default")
        rule["action"]["on_violation"] = "warn"
        _assert_rules_error(documents, tmp_path, load_recommendations)

        documents = _rule_documents()
        rule = _raw_rule(documents, "recommendations", "quality_floor_default")
        rule["action"]["precedence"] = [
            "hard_constraints",
            "cost_and_preferences",
            "quality_floor",
        ]
        _assert_rules_error(documents, tmp_path, load_recommendations)

    def test_duplicate_yaml_key_in_rules_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        _write_rules(tmp_path, documents)
        target = tmp_path / "rules" / "constraints.yaml"
        target.write_text(
            'schema_version: "1.0.0"\nschema_version: "1.0.0"\n', encoding="utf-8"
        )
        with pytest.raises(CatalogLoadError):
            load_constraints(tmp_path)

    def test_missing_or_non_mapping_rules_file_rejected(self, tmp_path: Path) -> None:
        documents = _rule_documents()
        documents.pop("recommendations")
        _write_rules(tmp_path, documents)
        with pytest.raises(CatalogLoadError):
            load_recommendations(tmp_path)
        with pytest.raises(CatalogLoadError):
            load_rules(tmp_path)

        other = tmp_path / "non_mapping"
        rules_dir = other / "rules"
        rules_dir.mkdir(parents=True)
        (rules_dir / "constraints.yaml").write_text("- a\n- b\n", encoding="utf-8")
        with pytest.raises(CatalogLoadError):
            load_constraints(other)
