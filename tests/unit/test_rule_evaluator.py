"""Deterministic rule evaluator tests (T5).

The evaluator must be pure and local: no LLM, no document analysis, no cost
data.  These tests cover the three catalogs, every declarative condition type
and field operator, Kleene three-valued semantics (including negative controls
proving ``unknown`` never counts as allowed), all five constraint actions,
traceable hits and fail-closed error paths.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.schemas.common import ValueStatus
from app.schemas.company_profile import CompanyProfile
from app.schemas.policy_rules import (
    RangeBound,
    RangeBoundCondition,
    RangeField,
    RangeOperator,
    RuleEvaluationResult,
    TruthValue,
)
from app.schemas.rules import (
    AllCondition,
    AlwaysCondition,
    AnyCondition,
    ElementPredicate,
    FieldComparison,
    FieldOperator,
    NotCondition,
)
from app.services.case_loader import load_case_bundle
from app.services.rule_evaluator import (
    RuleCatalogLoadError,
    RuleConditionError,
    RuleEvaluationError,
    RuleEvaluator,
    RuleFieldNotFoundError,
    RuleOperatorError,
    RuleValueTypeError,
    evaluate_condition,
    evaluate_rules,
    kleene_all,
    kleene_any,
    kleene_not,
    load_rule_set,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MINIMAL_PROFILE = PROJECT_ROOT / "tests" / "fixtures" / "profiles" / "minimal.json"


def _minimal() -> CompanyProfile:
    return CompanyProfile.model_validate_json(
        MINIMAL_PROFILE.read_text(encoding="utf-8-sig")
    )


def _profile(*, updates: dict[str, dict[str, Any]]) -> CompanyProfile:
    base = _minimal()
    group_updates: dict[str, Any] = {}
    for group, changes in updates.items():
        group_updates[group] = getattr(base, group).model_copy(update=changes)
    return base.model_copy(update=group_updates)


def _case_variant(case_id: str, variant_id: str = "default") -> CompanyProfile:
    bundle = load_case_bundle(case_id)
    for variant in bundle.variants:
        if variant.variant_id == variant_id:
            return variant.input
    raise AssertionError(f"variant not found: {case_id}/{variant_id}")


def _cmp(
    field: str,
    op: FieldOperator,
    value: Any = None,
    element: ElementPredicate | None = None,
) -> FieldComparison:
    return FieldComparison(
        type="compare", field=field, op=op, value=value, element=element
    )


def _unknown_range(base: Any) -> Any:
    return base.model_copy(
        update={"value_status": ValueStatus.UNKNOWN, "lower": None, "upper": None}
    )


@pytest.fixture(scope="module")
def evaluator() -> RuleEvaluator:
    return RuleEvaluator()


# ---------------------------------------------------------------------------
# Catalog loading / traceability / determinism
# ---------------------------------------------------------------------------
class TestCatalogLoadingAndTraceability:
    def test_three_catalogs_loaded_with_versions(self, evaluator: RuleEvaluator) -> None:
        catalogs = evaluator.catalogs
        assert evaluator.catalog_versions == {
            "constraints": "1.0.0",
            "recommendations": "1.0.0",
            "policies": "1.0.0",
        }
        assert len(catalogs.constraints.rules) == 15
        assert len(catalogs.recommendations.rules) == 4
        assert len(catalogs.policies.rules) == 3
        assert catalogs.rule_versions["block_public_llm_for_private_data"] == "1.0.0"
        assert catalogs.rule_versions["zero_hard_budget_cap"] == "1.0.0"
        assert set(catalogs.rule_ids) == set(catalogs.rule_versions)
        assert evaluator.rule_versions == catalogs.rule_versions
        assert evaluator.rule_ids == catalogs.rule_ids

    def test_loader_helpers_match_direct_construction(self, evaluator: RuleEvaluator) -> None:
        rule_set = load_rule_set(PROJECT_ROOT)
        assert rule_set == evaluator.catalogs
        assert RuleEvaluator(rule_set).evaluate(_minimal()) == evaluator.evaluate(_minimal())
        assert RuleEvaluator().catalogs == evaluator.catalogs
        assert evaluate_rules(_minimal()) == evaluator.evaluate(_minimal())

    def test_every_rule_is_evaluated_with_version_provenance(
        self, evaluator: RuleEvaluator
    ) -> None:
        profile = _case_variant("case_09_unknown_boundary_public_api")
        result = evaluator.evaluate(profile)
        assert isinstance(result, RuleEvaluationResult)
        expected_ids = (
            tuple(rule.id for rule in evaluator.catalogs.constraints.rules)
            + tuple(rule.id for rule in evaluator.catalogs.policies.rules)
        )
        assert tuple(item.rule_id for item in result.evaluations) == expected_ids
        assert result.catalog_versions == evaluator.catalog_versions
        assert result.rule_versions == evaluator.rule_versions
        for evaluation in result.evaluations:
            assert evaluation.rule_version == evaluator.rule_versions[evaluation.rule_id]
            assert evaluation.truth in set(TruthValue)
            assert evaluation.triggered is (evaluation.truth is TruthValue.TRUE)
            assert evaluation.reason.strip()
            assert evaluation.source.strip()
            assert evaluation.priority >= 1
        for hit in result.hits:
            assert hit.rule_version == evaluator.rule_versions[hit.rule_id]
            assert hit.reason.strip()
            assert hit.source.strip()

    def test_hits_are_sorted_by_priority_and_always_traceable(
        self, evaluator: RuleEvaluator
    ) -> None:
        for case_id in (
            "case_02_no_egress_no_gpu",
            "case_06_high_concurrency_service",
            "case_09_unknown_boundary_public_api",
            "case_10_hard_budget_or_missing_info",
        ):
            bundle = load_case_bundle(case_id)
            for variant in bundle.variants:
                result = evaluator.evaluate(variant.input)
                priorities = [hit.priority for hit in result.hits]
                assert priorities == sorted(priorities, reverse=True)
                for hit in result.hits:
                    assert hit.rule_id in evaluator.rule_versions
                    assert hit.rule_kind in {"hard_constraint", "strategy_policy"}
                    assert hit.matched_inputs

    def test_evaluation_is_deterministic_and_pure(self, evaluator: RuleEvaluator) -> None:
        profile = _case_variant("case_08_high_risk_audit_human_review")
        before = profile.model_dump_json()
        first = evaluator.evaluate(profile)
        second = evaluator.evaluate(profile)
        assert first == second
        assert first.model_dump_json() == second.model_dump_json()
        assert profile.model_dump_json() == before

    def test_evaluate_constraints_and_policies_split(self, evaluator: RuleEvaluator) -> None:
        profile = _case_variant("case_09_unknown_boundary_public_api")
        constraint_hits = evaluator.evaluate_constraints(profile)
        policy_hits = evaluator.evaluate_policies(profile)
        assert constraint_hits
        assert all(hit.rule_kind == "hard_constraint" for hit in constraint_hits)
        assert all(hit.rule_kind == "strategy_policy" for hit in policy_hits)
        combined = {hit.rule_id for hit in evaluator.evaluate(profile).hits}
        assert combined == {hit.rule_id for hit in (*constraint_hits, *policy_hits)}

    def test_missing_rule_catalog_fails_closed(
        self, tmp_path: Path, evaluator: RuleEvaluator
    ) -> None:
        with pytest.raises(RuleCatalogLoadError):
            load_rule_set(tmp_path)
        with pytest.raises(RuleCatalogLoadError):
            RuleEvaluator(root=tmp_path)
        assert issubclass(RuleCatalogLoadError, RuleEvaluationError)

    def test_constructor_guards(self, evaluator: RuleEvaluator) -> None:
        with pytest.raises(RuleEvaluationError):
            RuleEvaluator(evaluator.catalogs, root=PROJECT_ROOT)
        with pytest.raises(RuleEvaluationError):
            RuleEvaluator(catalogs={"not": "a catalog set"})  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Kleene three-valued logic
# ---------------------------------------------------------------------------
_T, _F, _U = TruthValue.TRUE, TruthValue.FALSE, TruthValue.UNKNOWN


class TestKleeneLogic:
    T, F, U = _T, _F, _U

    def test_kleene_not(self) -> None:
        assert kleene_not(self.T) is self.F
        assert kleene_not(self.F) is self.T
        assert kleene_not(self.U) is self.U
        with pytest.raises(RuleConditionError):
            kleene_not("bogus")  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        ("values", "expected"),
        [
            ([], True),
            ([_T], True),
            ([_T, _T], True),
            ([_T, _F], False),
            ([_F, _U], False),
            ([_U, _F], False),
            ([_T, _U], None),
            ([_U, _U], None),
            ([_U, _T, _F], False),
        ],
    )
    def test_kleene_all(self, values: list[TruthValue], expected: bool | None) -> None:
        expect = self.U if expected is None else (self.T if expected else self.F)
        assert kleene_all(values) is expect

    @pytest.mark.parametrize(
        ("values", "expected"),
        [
            ([], False),
            ([_F], False),
            ([_F, _F], False),
            ([_F, _T], True),
            ([_T, _U], True),
            ([_U, _F], None),
            ([_U, _U], None),
            ([_U, _T, _F], True),
        ],
    )
    def test_kleene_any(self, values: list[TruthValue], expected: bool | None) -> None:
        expect = self.U if expected is None else (self.T if expected else self.F)
        assert kleene_any(values) is expect


# ---------------------------------------------------------------------------
# Condition types and three-valued negative controls
# ---------------------------------------------------------------------------
class TestConditionTypes:
    def test_always_is_true(self, evaluator: RuleEvaluator) -> None:
        assert evaluator.evaluate_condition(AlwaysCondition(type="always"), _minimal()) is TruthValue.TRUE

    def _unknown_profile(self) -> CompanyProfile:
        return _profile(updates={"security": {"must_human_review": "unknown"}})

    def _three(self, profile: CompanyProfile) -> tuple[FieldComparison, FieldComparison, FieldComparison]:
        true_cond = _cmp("security.raw_documents_egress_allowed", FieldOperator.IS_FALSE)
        false_cond = _cmp("security.raw_documents_egress_allowed", FieldOperator.IS_TRUE)
        unknown_cond = _cmp("security.must_human_review", FieldOperator.IS_TRUE)
        return true_cond, false_cond, unknown_cond

    def test_all_truth_table(self, evaluator: RuleEvaluator) -> None:
        profile = self._unknown_profile()
        t, f, u = self._three(profile)
        assert evaluator.evaluate_condition(t, profile) is TruthValue.TRUE
        assert evaluator.evaluate_condition(f, profile) is TruthValue.FALSE
        assert evaluator.evaluate_condition(u, profile) is TruthValue.UNKNOWN

        def all_of(*conditions: FieldComparison) -> AllCondition:
            return AllCondition(type="all", conditions=list(conditions))

        assert evaluator.evaluate_condition(all_of(t, f), profile) is TruthValue.FALSE
        assert evaluator.evaluate_condition(all_of(t, u), profile) is TruthValue.UNKNOWN
        assert evaluator.evaluate_condition(all_of(f, u), profile) is TruthValue.FALSE
        assert evaluator.evaluate_condition(all_of(t, t), profile) is TruthValue.TRUE

    def test_any_truth_table(self, evaluator: RuleEvaluator) -> None:
        profile = self._unknown_profile()
        t, f, u = self._three(profile)

        def any_of(*conditions: FieldComparison) -> AnyCondition:
            return AnyCondition(type="any", conditions=list(conditions))

        assert evaluator.evaluate_condition(any_of(t, u), profile) is TruthValue.TRUE
        assert evaluator.evaluate_condition(any_of(f, u), profile) is TruthValue.UNKNOWN
        assert evaluator.evaluate_condition(any_of(f, f), profile) is TruthValue.FALSE
        assert evaluator.evaluate_condition(any_of(t, t), profile) is TruthValue.TRUE

    def test_not_truth_table(self, evaluator: RuleEvaluator) -> None:
        profile = self._unknown_profile()
        t, f, u = self._three(profile)

        def not_of(condition: FieldComparison) -> NotCondition:
            return NotCondition(type="not", condition=condition)

        assert evaluator.evaluate_condition(not_of(t), profile) is TruthValue.FALSE
        assert evaluator.evaluate_condition(not_of(f), profile) is TruthValue.TRUE
        assert evaluator.evaluate_condition(not_of(u), profile) is TruthValue.UNKNOWN

    def test_nested_any_not_all(self, evaluator: RuleEvaluator) -> None:
        profile = self._unknown_profile()
        _t, f, u = self._three(profile)
        combined = AnyCondition(
            type="any",
            conditions=[
                NotCondition(type="not", condition=f),  # TRUE
                AllCondition(type="all", conditions=[f, u]),  # FALSE
            ],
        )
        assert evaluator.evaluate_condition(combined, profile) is TruthValue.TRUE
        combined_unknown = AnyCondition(
            type="any",
            conditions=[
                NotCondition(type="not", condition=u),  # UNKNOWN
                AllCondition(type="all", conditions=[f, u]),  # FALSE
            ],
        )
        assert evaluator.evaluate_condition(combined_unknown, profile) is TruthValue.UNKNOWN


# ---------------------------------------------------------------------------
# Field operators / element predicates
# ---------------------------------------------------------------------------
class TestFieldOperators:
    def test_tristate_operators(self, evaluator: RuleEvaluator) -> None:
        profile = _minimal()  # must_human_review=False, raw_documents_egress_allowed=False
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.IS_FALSE), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.IS_TRUE), profile
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.IS_UNKNOWN), profile
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.EQUALS, False), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.EQUALS, True), profile
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.NOT_EQUALS, True), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.IN, ["unknown"]), profile
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.NOT_IN, ["unknown"]), profile
        ) is TruthValue.TRUE
        # A concrete value is not equal to "unknown"; list membership is closed-world.
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.EQUALS, "unknown"), profile
        ) is TruthValue.FALSE

    def test_tristate_unknown_propagation(self, evaluator: RuleEvaluator) -> None:
        profile = _profile(updates={"security": {"must_human_review": "unknown"}})
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.IS_UNKNOWN), profile
        ) is TruthValue.TRUE
        for op, value in (
            (FieldOperator.IS_TRUE, None),
            (FieldOperator.IS_FALSE, None),
            (FieldOperator.EQUALS, True),
            (FieldOperator.EQUALS, False),
            (FieldOperator.NOT_EQUALS, True),
        ):
            assert evaluator.evaluate_condition(
                _cmp("security.must_human_review", op, value), profile
            ) is TruthValue.UNKNOWN, (op, value)
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.EQUALS, "unknown"), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.NOT_EQUALS, "unknown"), profile
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.IN, ["unknown"]), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp("security.must_human_review", FieldOperator.NOT_IN, ["unknown"]), profile
        ) is TruthValue.FALSE

    def test_enum_operators(self, evaluator: RuleEvaluator) -> None:
        profile = _minimal()
        field = "security.external_service_permission"
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.EQUALS, "not_allowed"), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.EQUALS, "allowed_specific"), profile
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.NOT_EQUALS, "allowed_specific"), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.IN, ["allowed_specific", "not_allowed"]), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.NOT_IN, ["allowed_specific"]), profile
        ) is TruthValue.TRUE

        unknown = _profile(updates={"security": {"external_service_permission": "unknown"}})
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.EQUALS, "unknown"), unknown
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.EQUALS, "not_allowed"), unknown
        ) is TruthValue.UNKNOWN
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.NOT_EQUALS, "not_allowed"), unknown
        ) is TruthValue.UNKNOWN
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.IN, ["not_allowed", "allowed_specific"]), unknown
        ) is TruthValue.UNKNOWN

    def test_enum_list_operators(self, evaluator: RuleEvaluator) -> None:
        profile = _minimal()  # project.query_types == [static_doc_qa]
        field = "project.query_types"
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.CONTAINS, "static_doc_qa"), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.CONTAINS, "realtime_business_query"), profile
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.NOT_CONTAINS, "realtime_business_query"), profile
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(field, FieldOperator.NOT_CONTAINS, "static_doc_qa"), profile
        ) is TruthValue.FALSE

        unknown_list = _profile(updates={"documents": {"file_formats": ["pdf", "unknown"]}})
        formats = "documents.file_formats"
        assert evaluator.evaluate_condition(
            _cmp(formats, FieldOperator.CONTAINS, "pdf"), unknown_list
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(formats, FieldOperator.CONTAINS, "word"), unknown_list
        ) is TruthValue.UNKNOWN
        assert evaluator.evaluate_condition(
            _cmp(formats, FieldOperator.NOT_CONTAINS, "word"), unknown_list
        ) is TruthValue.UNKNOWN
        assert evaluator.evaluate_condition(
            _cmp(formats, FieldOperator.NOT_CONTAINS, "pdf"), unknown_list
        ) is TruthValue.FALSE

        null_list = _profile(updates={"security": {"external_service_regions": None}})
        assert evaluator.evaluate_condition(
            _cmp("security.external_service_regions", FieldOperator.CONTAINS, "domestic_only"),
            null_list,
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp("security.external_service_regions", FieldOperator.NOT_CONTAINS, "domestic_only"),
            null_list,
        ) is TruthValue.TRUE

    def test_null_checks(self, evaluator: RuleEvaluator) -> None:
        minimal = _minimal()  # deployment.servers is None
        assert evaluator.evaluate_condition(
            _cmp("deployment.servers", FieldOperator.IS_NULL), minimal
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp("deployment.servers", FieldOperator.NOT_NULL), minimal
        ) is TruthValue.FALSE

        with_servers = _case_variant("case_03_single_gpu_private")
        assert evaluator.evaluate_condition(
            _cmp("deployment.servers", FieldOperator.IS_NULL), with_servers
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp("deployment.servers", FieldOperator.NOT_NULL), with_servers
        ) is TruthValue.TRUE

    def test_array_element_predicates(self, evaluator: RuleEvaluator) -> None:
        server_field = "deployment.servers"
        gpu_in_catalog = ElementPredicate(
            field="gpu.mode", op="in", value=["catalog", "custom"]
        )
        gpu_none = _case_variant("case_02_no_egress_no_gpu")  # gpu.mode == none
        gpu_catalog = _case_variant("case_03_single_gpu_private")  # gpu.mode == catalog

        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.ANY_MATCH, element=gpu_in_catalog), gpu_none
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.NONE_MATCH, element=gpu_in_catalog), gpu_none
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.ANY_MATCH, element=gpu_in_catalog), gpu_catalog
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.NONE_MATCH, element=gpu_in_catalog), gpu_catalog
        ) is TruthValue.FALSE

        # both servers: one has catalog GPU, the other none
        mixed = _profile(
            updates={
                "deployment": {
                    "servers": list(gpu_catalog.deployment.servers)
                    + list(gpu_none.deployment.servers)
                }
            }
        )
        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.ANY_MATCH, element=gpu_in_catalog), mixed
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.ALL_MATCH, element=gpu_in_catalog), mixed
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.NONE_MATCH, element=gpu_in_catalog), mixed
        ) is TruthValue.FALSE

        # all four element predicate operators
        for op, value, expected in (
            ("equals", "none", TruthValue.TRUE),
            ("not_equals", "none", TruthValue.FALSE),
            ("in", ["none", "catalog"], TruthValue.TRUE),
            ("not_in", ["catalog", "custom"], TruthValue.TRUE),
        ):
            predicate = ElementPredicate(field="gpu.mode", op=op, value=value)
            assert evaluator.evaluate_condition(
                _cmp(server_field, FieldOperator.ANY_MATCH, element=predicate), gpu_none
            ) is expected, (op, value)

        # empty array semantics: any=false, all=true, none=true
        empty = _profile(updates={"deployment": {"servers": []}})
        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.ANY_MATCH, element=gpu_in_catalog), empty
        ) is TruthValue.FALSE
        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.ALL_MATCH, element=gpu_in_catalog), empty
        ) is TruthValue.TRUE
        assert evaluator.evaluate_condition(
            _cmp(server_field, FieldOperator.NONE_MATCH, element=gpu_in_catalog), empty
        ) is TruthValue.TRUE

    @pytest.mark.parametrize(
        ("op", "expected"),
        [
            (RangeOperator.EQUALS, TruthValue.TRUE),
            (RangeOperator.NOT_EQUALS, TruthValue.FALSE),
            (RangeOperator.LESS_THAN, TruthValue.TRUE),
            (RangeOperator.LESS_OR_EQUAL, TruthValue.TRUE),
            (RangeOperator.GREATER_THAN, TruthValue.FALSE),
            (RangeOperator.GREATER_OR_EQUAL, TruthValue.TRUE),
        ],
    )
    def test_range_bound_operators(
        self, evaluator: RuleEvaluator, op: RangeOperator, expected: TruthValue
    ) -> None:
        # minimal profile: one_time_budget lower=0, upper=50000 (known)
        condition = RangeBoundCondition(
            type="range_bound",
            field=RangeField.ONE_TIME_BUDGET,
            bound=RangeBound.LOWER,
            op=op,
            value=1 if op in (RangeOperator.LESS_THAN, RangeOperator.LESS_OR_EQUAL) else 0,
        )
        assert evaluator.evaluate_condition(condition, _minimal()) is expected

    def test_range_bound_unknown_and_null_bounds(
        self, evaluator: RuleEvaluator
    ) -> None:
        base = _minimal()
        unknown = _profile(
            updates={
                "budget_preferences": {
                    "one_time_budget": _unknown_range(base.budget_preferences.one_time_budget)
                }
            }
        )
        for bound in (RangeBound.LOWER, RangeBound.UPPER):
            condition = RangeBoundCondition(
                type="range_bound",
                field=RangeField.ONE_TIME_BUDGET,
                bound=bound,
                op=RangeOperator.GREATER_OR_EQUAL,
                value=0,
            )
            assert evaluator.evaluate_condition(condition, unknown) is TruthValue.UNKNOWN

        null_bound = _profile(
            updates={
                "budget_preferences": {
                    "one_time_budget": base.budget_preferences.one_time_budget.model_copy(
                        update={"lower": None}
                    )
                }
            }
        )
        condition = RangeBoundCondition(
            type="range_bound",
            field=RangeField.ONE_TIME_BUDGET,
            bound=RangeBound.LOWER,
            op=RangeOperator.GREATER_OR_EQUAL,
            value=0,
        )
        assert evaluator.evaluate_condition(condition, null_bound) is TruthValue.UNKNOWN


# ---------------------------------------------------------------------------
# Unknown semantics: never triggers, never counts as allowed
# ---------------------------------------------------------------------------
class TestUnknownSemantics:
    def test_unknown_data_boundary_does_not_trigger_exclusion_rule(
        self, evaluator: RuleEvaluator
    ) -> None:
        profile = _profile(
            updates={
                "security": {
                    "raw_documents_egress_allowed": "unknown",
                    "user_query_egress_allowed": "unknown",
                    "retrieval_chunks_egress_allowed": "unknown",
                    "model_output_egress_allowed": "unknown",
                }
            }
        )
        result = evaluator.evaluate(profile)
        by_id = {item.rule_id: item for item in result.evaluations}
        blocked = by_id["block_public_llm_for_private_data"]
        assert blocked.truth is TruthValue.UNKNOWN
        assert blocked.triggered is False
        assert blocked.matched_inputs
        assert "block_public_llm_for_private_data" not in result.hit_rule_ids
        assert "block_public_llm_for_private_data" in result.unknown_rule_ids

    def test_unknown_data_boundary_triggers_fail_closed_confirmation(
        self, evaluator: RuleEvaluator
    ) -> None:
        profile = _profile(
            updates={"security": {"raw_documents_egress_allowed": "unknown"}}
        )
        result = evaluator.evaluate(profile)
        hit = next(
            hit for hit in result.hits if hit.rule_id == "fail_closed_on_unknown_data_boundary"
        )
        assert hit.rule_kind == "hard_constraint"
        assert "public_llm_api" in hit.effects.exclude_components
        assert hit.effects.require_confirmations == ("data_boundary_confirmation",)
        assert hit.matched_inputs
        assert "public_llm_api" in result.excluded_components
        assert "data_boundary_confirmation" in result.required_confirmations

    def test_unknown_threshold_never_counts_as_allowed(
        self, evaluator: RuleEvaluator
    ) -> None:
        profile = _profile(updates={"security": {"must_human_review": "unknown"}})
        condition = _cmp("security.must_human_review", FieldOperator.IS_TRUE)
        assert evaluator.evaluate_condition(condition, profile) is TruthValue.UNKNOWN
        assert evaluate_condition(condition, profile) is not TruthValue.TRUE
        result = evaluator.evaluate(profile)
        assert "require_human_review_when_requested" not in result.hit_rule_ids

    def test_unknown_policy_condition_is_not_triggered(
        self, evaluator: RuleEvaluator
    ) -> None:
        severe = _case_variant(
            "case_10_hard_budget_or_missing_info", "severe_missing_information"
        )
        result = evaluator.evaluate(severe)
        assert "zero_hard_budget_cap" in result.unknown_rule_ids
        assert "zero_hard_budget_cap" not in result.hit_rule_ids
        assert "high_concurrency_requires_scalable_architecture" in result.unknown_rule_ids
        assert "high_concurrency_requires_scalable_architecture" not in result.hit_rule_ids

    def test_unknown_egress_case_excludes_public_api_and_requires_confirmation(
        self, evaluator: RuleEvaluator
    ) -> None:
        profile = _case_variant("case_09_unknown_boundary_public_api")
        result = evaluator.evaluate(profile)
        assert "block_public_llm_for_private_data" in result.unknown_rule_ids
        assert "block_public_llm_for_private_data" not in result.hit_rule_ids
        assert "fail_closed_on_unknown_data_boundary" in result.hit_rule_ids
        assert "public_llm_api" in result.excluded_components
        assert "data_boundary_confirmation" in result.required_confirmations


# ---------------------------------------------------------------------------
# All five actions / effects / matched inputs
# ---------------------------------------------------------------------------
class TestActionsAndHits:
    def test_zero_hard_budget_policy_hit(self, evaluator: RuleEvaluator) -> None:
        profile = _case_variant(
            "case_10_hard_budget_or_missing_info", "hard_budget_no_candidate"
        )
        result = evaluator.evaluate(profile)
        hit = next(hit for hit in result.hits if hit.rule_id == "zero_hard_budget_cap")
        assert hit.rule_version == "1.0.0"
        assert hit.rule_kind == "strategy_policy"
        assert hit.category == "budget"
        assert hit.priority == 1000
        assert set(hit.effects.exclude_components) == {
            "public_llm_api",
            "local_llm_inference",
        }
        assert set(hit.effects.exclude_architectures) == {
            "lightweight_api",
            "private_single_node",
            "hybrid",
            "distributed",
        }
        assert hit.effects.reason_code is not None
        assert hit.effects.reason_code.value == "budget_exceeded"
        assert hit.reason.strip()
        assert hit.source.strip()
        input_fields = {item.field for item in hit.matched_inputs}
        assert {
            "budget_preferences.budget_is_hard_cap",
            "budget_preferences.one_time_budget",
            "budget_preferences.monthly_budget",
            "deployment.device_path",
        } <= input_fields
        one_time = next(
            item
            for item in hit.matched_inputs
            if item.field == "budget_preferences.one_time_budget"
        )
        assert one_time.value["value_status"] == "known"
        assert one_time.value["upper"] == 0.0
        assert "budget_exceeded" in {hit.effects.reason_code.value}

    def test_high_concurrency_policy_hit(self, evaluator: RuleEvaluator) -> None:
        profile = _case_variant("case_06_high_concurrency_service")
        result = evaluator.evaluate(profile)
        hit = next(
            hit
            for hit in result.hits
            if hit.rule_id == "high_concurrency_requires_scalable_architecture"
        )
        assert hit.category == "scalability"
        assert set(hit.effects.exclude_architectures) == {
            "lightweight_api",
            "private_single_node",
            "hybrid",
        }
        assert set(hit.effects.require_capabilities) == {
            "horizontal_scaling",
            "independent_component_scaling",
        }
        assert set(hit.effects.exclude_components) == set()
        # any-condition matched inputs list all branches' source fields
        assert {item.field for item in hit.matched_inputs} == {
            "workload.request_concentration",
            "workload.daily_active_users",
            "workload.questions_per_user_per_day",
        }

    def test_local_infrastructure_gpu_precondition_hit(
        self, evaluator: RuleEvaluator
    ) -> None:
        profile = _case_variant("case_02_no_egress_no_gpu")
        result = evaluator.evaluate(profile)
        hit = next(
            hit
            for hit in result.hits
            if hit.rule_id == "local_infrastructure_gpu_precondition"
        )
        assert hit.category == "infrastructure"
        assert set(hit.effects.exclude_components) == {"local_llm_inference"}
        assert set(hit.effects.exclude_architectures) == {
            "private_single_node",
            "distributed",
        }
        assert hit.effects.reason_code is not None
        assert hit.effects.reason_code.value == "gpu_unavailable"
        server_inputs = [
            item
            for item in hit.matched_inputs
            if item.field == "deployment.servers"
        ]
        assert any(item.element_field == "gpu.mode" for item in server_inputs)
        element_input = next(
            item for item in server_inputs if item.element_field == "gpu.mode"
        )
        assert element_input.value == ["none"]
        assert "deployment.deployment_mode" in {
            item.field for item in hit.matched_inputs
        }

    def test_all_five_actions_are_supported(self, evaluator: RuleEvaluator) -> None:
        # require_components / require_capabilities / require_confirmations
        realtime = evaluator.evaluate(_case_variant("case_07_realtime_business_tools"))
        require_component_hit = next(
            hit
            for hit in realtime.hits
            if hit.rule_id == "require_business_tool_for_realtime_order"
        )
        assert "business_api_tool" in require_component_hit.effects.require_components
        assert any(
            item.field == "project.query_types"
            and item.operator == "contains"
            for item in require_component_hit.matched_inputs
        )

        private = evaluator.evaluate(_case_variant("case_03_single_gpu_private"))
        acl_hit = next(
            hit for hit in private.hits if hit.rule_id == "require_acl_prefilter"
        )
        assert "acl_prefilter" in acl_hit.effects.require_capabilities
        assert all(
            hit.effects.exclude_components
            or hit.effects.exclude_architectures
            or hit.effects.require_components
            or hit.effects.require_capabilities
            or hit.effects.require_confirmations
            for hit in private.hits
        )

        # exclude_components, exclude_architectures, require_confirmations
        unknown_case = evaluator.evaluate(
            _case_variant("case_09_unknown_boundary_public_api")
        )
        assert "public_llm_api" in unknown_case.excluded_components
        assert "data_boundary_confirmation" in unknown_case.required_confirmations
        assert "data_boundary_confirmation" in unknown_case.required_confirmations
        confirm_hits = [
            hit
            for hit in unknown_case.hits
            if hit.effects.require_confirmations
        ]
        assert confirm_hits
        assert all(hit.reason and hit.source for hit in confirm_hits)

        external = evaluator.evaluate(_case_variant("case_08_high_risk_audit_human_review"))
        assert {"lightweight_api", "hybrid"} <= set(external.excluded_architectures)
        assert "public_llm_api" in external.excluded_components
        assert "lightweight_api" in external.excluded_architectures
        assert "business_api_tool" not in external.required_components
        assert "audit" in external.required_capabilities

    def test_hit_matched_inputs_are_deduplicated(self, evaluator: RuleEvaluator) -> None:
        profile = _profile(
            updates={"security": {"raw_documents_egress_allowed": "unknown"}}
        )
        result = evaluator.evaluate(profile)
        hit = next(
            hit for hit in result.hits if hit.rule_id == "fail_closed_on_unknown_data_boundary"
        )
        keys = [(item.field, item.element_field) for item in hit.matched_inputs]
        assert len(keys) == len(set(keys))
        assert {item.field for item in hit.matched_inputs} == {
            "security.raw_documents_egress_allowed",
            "security.user_query_egress_allowed",
            "security.retrieval_chunks_egress_allowed",
            "security.model_output_egress_allowed",
        }


# ---------------------------------------------------------------------------
# Fail-closed negative controls
# ---------------------------------------------------------------------------
class TestFailClosed:
    def test_missing_field_path_raises(self, evaluator: RuleEvaluator) -> None:
        condition = FieldComparison.model_construct(
            type="compare",
            field="security.nonexistent_field",
            op=FieldOperator.IS_FALSE,
            value=None,
            element=None,
        )
        with pytest.raises(RuleFieldNotFoundError) as excinfo:
            evaluator.evaluate_condition(condition, _minimal())
        assert excinfo.value.field == "security.nonexistent_field"
        assert issubclass(RuleFieldNotFoundError, RuleEvaluationError)

    def test_missing_profile_field_raises(self, evaluator: RuleEvaluator) -> None:
        condition = _cmp("security.raw_documents_egress_allowed", FieldOperator.IS_FALSE)
        with pytest.raises(RuleFieldNotFoundError):
            evaluator.evaluate_condition(condition, CompanyProfile.model_construct())

    def test_illegal_operator_for_field_kind_raises(
        self, evaluator: RuleEvaluator
    ) -> None:
        condition = FieldComparison.model_construct(
            type="compare",
            field="security.raw_documents_egress_allowed",
            op=FieldOperator.CONTAINS,
            value="true",
            element=None,
        )
        with pytest.raises(RuleOperatorError):
            evaluator.evaluate_condition(condition, _minimal())
        assert issubclass(RuleOperatorError, RuleEvaluationError)

    def test_array_operator_without_element_raises(
        self, evaluator: RuleEvaluator
    ) -> None:
        condition = FieldComparison.model_construct(
            type="compare",
            field="deployment.servers",
            op=FieldOperator.ANY_MATCH,
            value=None,
            element=None,
        )
        with pytest.raises(RuleConditionError):
            evaluator.evaluate_condition(condition, _minimal())

    def test_unsupported_condition_node_raises(self, evaluator: RuleEvaluator) -> None:
        with pytest.raises(RuleConditionError):
            evaluator.evaluate_condition("security.x == true", _minimal())
        with pytest.raises(RuleConditionError):
            evaluator.evaluate_condition({"type": "expr", "expr": "x"}, _minimal())

    def test_no_short_circuit_hides_illegal_branch(self, evaluator: RuleEvaluator) -> None:
        false_condition = _cmp("security.raw_documents_egress_allowed", FieldOperator.IS_TRUE)
        malformed_all = AllCondition.model_construct(
            type="all", conditions=[false_condition, "not-a-condition"]
        )
        with pytest.raises(RuleConditionError):
            evaluator.evaluate_condition(malformed_all, _minimal())

    def test_bad_value_types_raise(self, evaluator: RuleEvaluator) -> None:
        with pytest.raises(RuleValueTypeError):
            evaluator.evaluate_condition(
                _cmp("security.must_human_review", FieldOperator.IS_TRUE),
                _profile(updates={"security": {"must_human_review": None}}),
            )
        with pytest.raises(RuleValueTypeError):
            evaluator.evaluate_condition(
                _cmp("deployment.deployment_mode", FieldOperator.EQUALS, "enterprise_local"),
                _profile(updates={"deployment": {"deployment_mode": 5}}),
            )
        with pytest.raises(RuleValueTypeError):
            evaluator.evaluate_condition(
                _cmp("documents.file_formats", FieldOperator.CONTAINS, "pdf"),
                _profile(updates={"documents": {"file_formats": "pdf"}}),
            )
        with pytest.raises(RuleValueTypeError):
            evaluator.evaluate_condition(
                _cmp(
                    "deployment.servers",
                    FieldOperator.ANY_MATCH,
                    element=ElementPredicate(field="gpu.mode", op="equals", value="none"),
                ),
                _profile(updates={"deployment": {"servers": "not-a-list"}}),
            )
        with pytest.raises(RuleValueTypeError):
            evaluator.evaluate_condition(
                RangeBoundCondition(
                    type="range_bound",
                    field=RangeField.ONE_TIME_BUDGET,
                    bound=RangeBound.LOWER,
                    op=RangeOperator.GREATER_OR_EQUAL,
                    value=0,
                ),
                _profile(updates={"budget_preferences": {"one_time_budget": None}}),
            )

    def test_bad_range_condition_raises(self, evaluator: RuleEvaluator) -> None:
        bad_field = RangeBoundCondition.model_construct(
            type="range_bound",
            field="workload.not_a_range_field",
            bound="lower",
            op="greater_or_equal",
            value=0,
        )
        with pytest.raises(RuleConditionError):
            evaluator.evaluate_condition(bad_field, _minimal())

        bad_op = RangeBoundCondition.model_construct(
            type="range_bound",
            field="workload.daily_active_users",
            bound="lower",
            op="between",
            value=0,
        )
        with pytest.raises(RuleOperatorError):
            evaluator.evaluate_condition(bad_op, _minimal())

        bad_bound = RangeBoundCondition.model_construct(
            type="range_bound",
            field="workload.daily_active_users",
            bound="middle",
            op="greater_or_equal",
            value=0,
        )
        with pytest.raises(RuleOperatorError):
            evaluator.evaluate_condition(bad_bound, _minimal())

    def test_non_profile_input_raises(self, evaluator: RuleEvaluator) -> None:
        with pytest.raises(RuleEvaluationError):
            evaluator.evaluate(_minimal().model_dump())  # type: ignore[arg-type]
        with pytest.raises(RuleEvaluationError):
            evaluator.evaluate_constraints(None)  # type: ignore[arg-type]
        with pytest.raises(RuleEvaluationError):
            evaluator.evaluate_policies([])  # type: ignore[arg-type]

    def test_malformed_rule_catalog_fails_at_load(self, tmp_path: Path) -> None:
        with pytest.raises(RuleCatalogLoadError):
            load_rule_set(tmp_path / "does_not_exist")

    def test_evaluate_rules_alias_validates(self) -> None:
        with pytest.raises(RuleEvaluationError):
            evaluate_rules(_minimal(), {"bad": True})  # type: ignore[arg-type]
