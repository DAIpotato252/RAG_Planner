"""Deterministic rule evaluator for the phase 3 recommendation loop.

The evaluator is intentionally pure and local:

* it reads only :class:`CompanyProfile` field values (no LLM, no document
  analysis, no cost data, no network, no clock);
* conditions are the declarative objects from ``app.schemas.rules`` (plus the
  ``range_bound`` leaf from ``app.schemas.policy_rules``); there is no string
  expression and no ``eval``;
* conditions evaluate to Kleene three-valued truth (``true`` / ``false`` /
  ``unknown``).  Only ``true`` triggers a rule; ``unknown`` never counts as
  allowed, is recorded in the evaluation trace, and is left for the explicit
  fail-closed rules in ``rules/constraints.yaml`` to turn into confirmations
  or exclusions;
* anything missing or malformed (missing catalog, missing field path, illegal
  operator for a field kind, unexpected value type, unknown condition node)
  raises an explicit :class:`RuleEvaluationError` subclass.  Nothing is
  silently treated as "passed".
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any

from pydantic import BaseModel

from app.schemas.company_profile import CompanyProfile
from app.schemas.policy_rules import (
    MatchedInput,
    PolicyAction,
    PolicyAllCondition,
    PolicyAlwaysCondition,
    PolicyAnyCondition,
    PolicyNotCondition,
    PolicyRule,
    RangeBound,
    RangeBoundCondition,
    RangeField,
    RangeOperator,
    RuleCatalogSet,
    RuleEffects,
    RuleEvaluation,
    RuleEvaluationResult,
    RuleHit,
    TruthValue,
)
from app.schemas.rules import (
    ARRAY_MATCH_OPERATORS,
    ELEMENT_FIELD_REGISTRY,
    FIELD_KIND_ARRAY,
    FIELD_KIND_ENUM,
    FIELD_KIND_ENUM_LIST,
    FIELD_KIND_TRISTATE,
    FIELD_OPERATORS_BY_KIND,
    NULL_CHECK_OPERATORS,
    PROFILE_FIELD_REGISTRY,
    AlwaysCondition,
    AllCondition,
    AnyCondition,
    ConstraintAction,
    ConstraintRule,
    FieldComparison,
    FieldOperator,
    NotCondition,
    ProfileFieldSpec,
)
from app.services.catalog_loader import CatalogLoadError, load_rule_catalogs

__all__ = [
    "RuleCatalogLoadError",
    "RuleConditionError",
    "RuleEvaluationError",
    "RuleEvaluator",
    "RuleFieldNotFoundError",
    "RuleOperatorError",
    "RuleValueTypeError",
    "TruthValue",
    "evaluate_condition",
    "evaluate_rules",
    "kleene_all",
    "kleene_any",
    "kleene_not",
    "load_rule_set",
]

_MISSING = object()
_SUPPORTED_KINDS = frozenset(
    {FIELD_KIND_TRISTATE, FIELD_KIND_ENUM, FIELD_KIND_ENUM_LIST, FIELD_KIND_ARRAY}
)
_LEAF_PRIMITIVE_TYPES = (bool, int, str)


# ---------------------------------------------------------------------------
# Exceptions (fail closed, explicit)
# ---------------------------------------------------------------------------
class RuleEvaluationError(ValueError):
    """Base class for every deterministic rule evaluation failure."""


class RuleCatalogLoadError(CatalogLoadError, RuleEvaluationError):
    """A rule catalog file is missing, unreadable or fails strict validation."""


class RuleFieldNotFoundError(RuleEvaluationError):
    """A condition references a field path absent from the profile/registry."""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class RuleOperatorError(RuleEvaluationError):
    """An operator is illegal for the field kind or the condition is malformed."""


class RuleValueTypeError(RuleEvaluationError):
    """A profile value has a shape incompatible with its declared field kind."""


class RuleConditionError(RuleEvaluationError):
    """A condition node is not one of the declared declarative condition types."""


# ---------------------------------------------------------------------------
# Kleene three-valued logic
# ---------------------------------------------------------------------------
def kleene_not(value: TruthValue) -> TruthValue:
    if value is TruthValue.TRUE:
        return TruthValue.FALSE
    if value is TruthValue.FALSE:
        return TruthValue.TRUE
    if value is TruthValue.UNKNOWN:
        return TruthValue.UNKNOWN
    raise RuleConditionError(f"not a TruthValue: {value!r}")


def kleene_all(values: list[TruthValue] | tuple[TruthValue, ...]) -> TruthValue:
    result = TruthValue.TRUE
    for value in values:
        if value is TruthValue.FALSE:
            return TruthValue.FALSE
        if value is TruthValue.UNKNOWN:
            result = TruthValue.UNKNOWN
        elif value is not TruthValue.TRUE:
            raise RuleConditionError(f"not a TruthValue: {value!r}")
    return result


def kleene_any(values: list[TruthValue] | tuple[TruthValue, ...]) -> TruthValue:
    result = TruthValue.FALSE
    for value in values:
        if value is TruthValue.TRUE:
            return TruthValue.TRUE
        if value is TruthValue.UNKNOWN:
            result = TruthValue.UNKNOWN
        elif value is not TruthValue.FALSE:
            raise RuleConditionError(f"not a TruthValue: {value!r}")
    return result


# ---------------------------------------------------------------------------
# Value normalization / profile access
# ---------------------------------------------------------------------------
def _scalar_text(value: Any) -> Any:
    """Return the plain value of an enum member, leaving others unchanged."""

    if isinstance(value, Enum):
        return value.value
    return value


def _normalize_json(value: Any) -> Any:
    """Convert a profile value into a deterministic JSON-compatible value."""

    value = _scalar_text(value)
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, (list, tuple)):
        return [_normalize_json(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _normalize_json(item) for key, item in value.items()}
    if isinstance(value, Decimal):
        return float(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise RuleValueTypeError(
        f"profile value of type {type(value).__name__} is not JSON-representable"
    )


def _ensure_profile(profile: Any) -> CompanyProfile:
    if not isinstance(profile, CompanyProfile):
        raise RuleEvaluationError(
            "profile must be a CompanyProfile instance, got "
            f"{type(profile).__name__}"
        )
    return profile


def _read_field(profile: CompanyProfile, field_path: str) -> tuple[Any, ProfileFieldSpec]:
    spec = PROFILE_FIELD_REGISTRY.get(field_path)
    if spec is None:
        raise RuleFieldNotFoundError(
            f"unknown CompanyProfile field path: {field_path!r} "
            "(condition paths must come from the canonical T2 registry)",
            field=field_path,
        )
    group_name, separator, field_name = field_path.partition(".")
    if not separator or not field_name or "." in field_name:
        raise RuleFieldNotFoundError(
            f"field path {field_path!r} is not a canonical group.field path",
            field=field_path,
        )
    group = getattr(profile, group_name, _MISSING)
    if group is _MISSING:
        raise RuleFieldNotFoundError(
            f"CompanyProfile is missing group {group_name!r} for field {field_path!r}",
            field=field_path,
        )
    value = getattr(group, field_name, _MISSING)
    if value is _MISSING:
        raise RuleFieldNotFoundError(
            f"CompanyProfile is missing field {field_path!r}",
            field=field_path,
        )
    return value, spec


def _read_element_value(element: Any, element_path: str, array_field: str) -> Any:
    """Read (and normalize) one element sub-path such as ``gpu.mode``."""

    allowed = ELEMENT_FIELD_REGISTRY.get(array_field, {})
    if element_path not in allowed:
        raise RuleFieldNotFoundError(
            f"unknown element field {element_path!r} for array field {array_field!r}",
            field=f"{array_field}[].{element_path}",
        )
    current = element
    for part in element_path.split("."):
        if not isinstance(current, BaseModel):
            raise RuleValueTypeError(
                f"element at {array_field!r} is not a model while reading "
                f"{element_path!r}"
            )
        if part not in type(current).model_fields:
            raise RuleFieldNotFoundError(
                f"element field {element_path!r} is missing from "
                f"{type(current).__name__}",
                field=f"{array_field}[].{element_path}",
            )
        current = getattr(current, part, _MISSING)
        if current is _MISSING:
            raise RuleFieldNotFoundError(
                f"element field {element_path!r} is missing at {array_field!r}",
                field=f"{array_field}[].{element_path}",
            )
    return _scalar_text(current)


def _read_range(profile: CompanyProfile, field_path: str) -> Any:
    value, _spec = _read_field(profile, field_path)
    if value is None:
        raise RuleValueTypeError(
            f"range field {field_path!r} is null; expected a normalized range object"
        )
    return value


# ---------------------------------------------------------------------------
# Comparison primitives
# ---------------------------------------------------------------------------
def _text_equals(actual: Any, target: Any) -> TruthValue:
    """Kleene equality for tristate/enum scalar values (``unknown`` aware)."""

    actual = _scalar_text(actual)
    target = _scalar_text(target)
    actual_unknown = actual == "unknown"
    target_unknown = target == "unknown"
    if actual_unknown:
        return TruthValue.TRUE if target_unknown else TruthValue.UNKNOWN
    if target_unknown:
        return TruthValue.FALSE
    if isinstance(actual, bool) or isinstance(target, bool):
        if isinstance(actual, bool) and isinstance(target, bool):
            return TruthValue.TRUE if actual is target else TruthValue.FALSE
        return TruthValue.FALSE
    if isinstance(actual, str) and isinstance(target, str):
        return TruthValue.TRUE if actual == target else TruthValue.FALSE
    raise RuleValueTypeError(
        f"cannot compare value {actual!r} with non-scalar target {target!r}"
    )


def _text_in(actual: Any, targets: Any) -> TruthValue:
    if not isinstance(targets, list) or not targets:
        raise RuleOperatorError(
            "operators 'in'/'not_in' require a non-empty list of target values"
        )
    return kleene_any([_text_equals(actual, target) for target in targets])


def _scalar_comparison(actual: Any, op: FieldOperator, target: Any) -> TruthValue:
    if op is FieldOperator.EQUALS:
        return _text_equals(actual, target)
    if op is FieldOperator.NOT_EQUALS:
        return kleene_not(_text_equals(actual, target))
    if op is FieldOperator.IN:
        return _text_in(actual, target)
    if op is FieldOperator.NOT_IN:
        return kleene_not(_text_in(actual, target))
    raise RuleOperatorError(f"operator {op.value!r} is not a scalar comparison")


def _tristate_value(value: Any, field: str) -> Any:
    actual = _scalar_text(value)
    if isinstance(actual, bool):
        return actual
    if actual == "unknown":
        return "unknown"
    raise RuleValueTypeError(
        f"field {field!r} declared tristate but holds {value!r}"
    )


def _tristate_comparison(value: Any, op: FieldOperator, target: Any) -> TruthValue:
    actual = value
    if op is FieldOperator.IS_UNKNOWN:
        return TruthValue.TRUE if actual == "unknown" else TruthValue.FALSE
    if op is FieldOperator.IS_TRUE:
        if actual == "unknown":
            return TruthValue.UNKNOWN
        return TruthValue.TRUE if actual is True else TruthValue.FALSE
    if op is FieldOperator.IS_FALSE:
        if actual == "unknown":
            return TruthValue.UNKNOWN
        return TruthValue.TRUE if actual is False else TruthValue.FALSE
    return _scalar_comparison(actual, op, target)


def _enum_comparison(value: Any, op: FieldOperator, target: Any) -> TruthValue:
    actual = _scalar_text(value)
    if not isinstance(actual, str):
        raise RuleValueTypeError(
            f"enum field value must be a string, got {type(actual).__name__}"
        )
    if op not in (
        FieldOperator.EQUALS,
        FieldOperator.NOT_EQUALS,
        FieldOperator.IN,
        FieldOperator.NOT_IN,
    ):
        raise RuleOperatorError(f"operator {op.value!r} is illegal for enum fields")
    return _scalar_comparison(actual, op, target)


def _enum_list_comparison(
    value: Any, op: FieldOperator, target: Any, field: str
) -> TruthValue:
    if op not in (FieldOperator.CONTAINS, FieldOperator.NOT_CONTAINS):
        raise RuleOperatorError(
            f"operator {op.value!r} is illegal for enum-list fields"
        )
    if value is None:
        items: list[Any] = []
    elif isinstance(value, list):
        items = [_scalar_text(item) for item in value]
    else:
        raise RuleValueTypeError(
            f"field {field!r} declared enum-list but holds {type(value).__name__}"
        )
    if any(not isinstance(item, str) for item in items):
        raise RuleValueTypeError(
            f"field {field!r} enum-list items must be strings, got {items!r}"
        )
    target_text = _scalar_text(target)
    if not isinstance(target_text, str):
        raise RuleValueTypeError(
            f"contains/not_contains target must be a string, got {target!r}"
        )
    if target_text == "unknown":
        result = (
            TruthValue.TRUE if "unknown" in items else TruthValue.FALSE
        )
    elif target_text in items:
        result = TruthValue.TRUE
    elif "unknown" in items:
        result = TruthValue.UNKNOWN
    else:
        result = TruthValue.FALSE
    if op is FieldOperator.NOT_CONTAINS:
        return kleene_not(result)
    return result


def _element_predicate(actual: Any, element: Any) -> TruthValue:
    """Evaluate one element predicate (``equals``/``in`` variants)."""

    op = getattr(element, "op", None)
    target = getattr(element, "value", None)
    if actual is None:
        if op in ("equals", "in"):
            return TruthValue.FALSE
        if op in ("not_equals", "not_in"):
            return TruthValue.TRUE
        raise RuleOperatorError(f"illegal element operator: {op!r}")
    actual = _scalar_text(actual)
    if not isinstance(actual, str):
        raise RuleValueTypeError(
            f"element value must be a string, got {type(actual).__name__}"
        )
    if op == "equals":
        return _text_equals(actual, target)
    if op == "not_equals":
        return kleene_not(_text_equals(actual, target))
    if op == "in":
        return _text_in(actual, target)
    if op == "not_in":
        return kleene_not(_text_in(actual, target))
    raise RuleOperatorError(f"illegal element operator: {op!r}")


def _array_match(value: Any, comparison: FieldComparison) -> TruthValue:
    element = comparison.element
    if element is None:
        raise RuleConditionError(
            f"operator {comparison.op.value!r} on {comparison.field!r} requires "
            "an element predicate"
        )
    if value is None:
        items: list[Any] = []
    elif isinstance(value, list):
        items = value
    else:
        raise RuleValueTypeError(
            f"field {comparison.field!r} declared array but holds "
            f"{type(value).__name__}"
        )
    results = [
        _element_predicate(
            _read_element_value(item, element.field, comparison.field), element
        )
        for item in items
    ]
    if comparison.op is FieldOperator.ANY_MATCH:
        return kleene_any(results)
    if comparison.op is FieldOperator.ALL_MATCH:
        return kleene_all(results)
    if comparison.op is FieldOperator.NONE_MATCH:
        return kleene_not(kleene_any(results))
    raise RuleOperatorError(
        f"operator {comparison.op.value!r} is not an array match operator"
    )


# ---------------------------------------------------------------------------
# Range-bound comparison (policies)
# ---------------------------------------------------------------------------
def _range_status(value: Any, field: str) -> str:
    status = _scalar_text(getattr(value, "value_status", _MISSING))
    if status is _MISSING:
        raise RuleValueTypeError(
            f"range field {field!r} has no value_status attribute"
        )
    if status == "unknown":
        return "unknown"
    if status == "known":
        return "known"
    raise RuleValueTypeError(
        f"range field {field!r} has unsupported value_status {status!r}"
    )


def _range_comparison(value: Any, condition: RangeBoundCondition) -> TruthValue:
    field_path = _scalar_text(condition.field)
    try:
        RangeField(field_path)
    except ValueError as exc:
        raise RuleConditionError(
            f"unsupported range field: {field_path!r}"
        ) from exc
    bound = _scalar_text(condition.bound)
    if bound not in (item.value for item in RangeBound):
        raise RuleOperatorError(f"unsupported range bound: {bound!r}")
    op = _scalar_text(condition.op)
    if op not in (item.value for item in RangeOperator):
        raise RuleOperatorError(f"unsupported range operator: {op!r}")
    status = _range_status(value, field_path)
    if status == "unknown":
        return TruthValue.UNKNOWN
    bound_value = getattr(value, bound, _MISSING)
    if bound_value is _MISSING:
        raise RuleValueTypeError(
            f"range field {field_path!r} has no {bound!r} bound"
        )
    if bound_value is None:
        return TruthValue.UNKNOWN
    try:
        left = Decimal(str(_scalar_text(bound_value)))
        right = Decimal(str(_scalar_text(condition.value)))
    except (InvalidOperation, ValueError) as exc:
        raise RuleValueTypeError(
            f"range field {field_path!r} has a non-numeric bound value"
        ) from exc
    if op == RangeOperator.EQUALS.value:
        return TruthValue.TRUE if left == right else TruthValue.FALSE
    if op == RangeOperator.NOT_EQUALS.value:
        return TruthValue.TRUE if left != right else TruthValue.FALSE
    if op == RangeOperator.LESS_THAN.value:
        return TruthValue.TRUE if left < right else TruthValue.FALSE
    if op == RangeOperator.LESS_OR_EQUAL.value:
        return TruthValue.TRUE if left <= right else TruthValue.FALSE
    if op == RangeOperator.GREATER_THAN.value:
        return TruthValue.TRUE if left > right else TruthValue.FALSE
    if op == RangeOperator.GREATER_OR_EQUAL.value:
        return TruthValue.TRUE if left >= right else TruthValue.FALSE
    raise RuleOperatorError(f"unsupported range operator: {op!r}")


# ---------------------------------------------------------------------------
# Condition evaluation
# ---------------------------------------------------------------------------
def _eval_compare(comparison: FieldComparison, profile: CompanyProfile) -> TruthValue:
    value, spec = _read_field(profile, comparison.field)
    op = comparison.op
    allowed = FIELD_OPERATORS_BY_KIND.get(spec.kind, frozenset())
    if op not in allowed:
        raise RuleOperatorError(
            f"operator {op.value!r} is not allowed for {spec.kind} field "
            f"{comparison.field!r}"
        )
    if op in NULL_CHECK_OPERATORS:
        if comparison.element is not None:
            raise RuleConditionError(
                f"operator {op.value!r} does not accept an element predicate"
            )
        if value is None:
            return (
                TruthValue.TRUE
                if op is FieldOperator.IS_NULL
                else TruthValue.FALSE
            )
        return TruthValue.FALSE if op is FieldOperator.IS_NULL else TruthValue.TRUE
    if op in ARRAY_MATCH_OPERATORS:
        if spec.kind != FIELD_KIND_ARRAY:
            raise RuleOperatorError(
                f"array match operator {op.value!r} on non-array field "
                f"{comparison.field!r}"
            )
        return _array_match(value, comparison)
    if comparison.element is not None:
        raise RuleConditionError(
            f"element predicate is only allowed with array match operators, "
            f"not {op.value!r}"
        )
    if spec.kind not in _SUPPORTED_KINDS:
        raise RuleOperatorError(
            f"field {comparison.field!r} of kind {spec.kind!r} does not support "
            f"operator {op.value!r}"
        )
    if spec.kind == FIELD_KIND_TRISTATE:
        actual = _tristate_value(value, comparison.field)
        return _tristate_comparison(actual, op, comparison.value)
    if spec.kind == FIELD_KIND_ENUM:
        return _enum_comparison(value, op, comparison.value)
    if spec.kind == FIELD_KIND_ENUM_LIST:
        return _enum_list_comparison(value, op, comparison.value, comparison.field)
    raise RuleOperatorError(
        f"unsupported field kind {spec.kind!r} for {comparison.field!r}"
    )


def _eval_condition(condition: Any, profile: CompanyProfile) -> TruthValue:
    if isinstance(condition, (AlwaysCondition, PolicyAlwaysCondition)):
        return TruthValue.TRUE
    if isinstance(condition, (AllCondition, PolicyAllCondition)):
        # Evaluate every branch: never short-circuit away an illegal branch.
        results = [_eval_condition(item, profile) for item in condition.conditions]
        return kleene_all(results)
    if isinstance(condition, (AnyCondition, PolicyAnyCondition)):
        results = [_eval_condition(item, profile) for item in condition.conditions]
        return kleene_any(results)
    if isinstance(condition, (NotCondition, PolicyNotCondition)):
        return kleene_not(_eval_condition(condition.condition, profile))
    if isinstance(condition, FieldComparison):
        return _eval_compare(condition, profile)
    if isinstance(condition, RangeBoundCondition):
        field_path = _scalar_text(condition.field)
        try:
            RangeField(field_path)
        except ValueError as exc:
            raise RuleConditionError(
                f"unsupported range field: {field_path!r}"
            ) from exc
        value = _read_range(profile, field_path)
        return _range_comparison(value, condition)
    raise RuleConditionError(
        "unsupported condition node: "
        f"{type(condition).__name__} (expected always/all/any/not/compare/"
        "range_bound)"
    )


# ---------------------------------------------------------------------------
# Matched-input trace
# ---------------------------------------------------------------------------
def _append_input(
    collected: list[MatchedInput], seen: set[tuple[str, str | None]], entry: MatchedInput
) -> None:
    key = (entry.field, entry.element_field)
    if key in seen:
        return
    seen.add(key)
    collected.append(entry)


def _collect_inputs(condition: Any, profile: CompanyProfile) -> list[MatchedInput]:
    collected: list[MatchedInput] = []
    seen: set[tuple[str, str | None]] = set()

    def walk(node: Any) -> None:
        if isinstance(node, (AlwaysCondition, PolicyAlwaysCondition)):
            return
        if isinstance(
            node, (AllCondition, AnyCondition, PolicyAllCondition, PolicyAnyCondition)
        ):
            for child in node.conditions:
                walk(child)
            return
        if isinstance(node, (NotCondition, PolicyNotCondition)):
            walk(node.condition)
            return
        if isinstance(node, RangeBoundCondition):
            field_path = _scalar_text(node.field)
            value = _read_range(profile, field_path)
            _append_input(
                collected,
                seen,
                MatchedInput(
                    field=field_path,
                    value=_normalize_json(value),
                    operator=str(_scalar_text(node.op)),
                ),
            )
            return
        if isinstance(node, FieldComparison):
            value, _spec = _read_field(profile, node.field)
            if node.op in ARRAY_MATCH_OPERATORS:
                element = node.element
                if element is None:
                    raise RuleConditionError(
                        f"operator {node.op.value!r} on {node.field!r} requires "
                        "an element predicate"
                    )
                items = value if isinstance(value, list) else ([] if value is None else None)
                if items is None:
                    raise RuleValueTypeError(
                        f"field {node.field!r} declared array but holds "
                        f"{type(value).__name__}"
                    )
                element_values = [
                    _normalize_json(
                        _read_element_value(item, element.field, node.field)
                    )
                    for item in items
                ]
                _append_input(
                    collected,
                    seen,
                    MatchedInput(
                        field=node.field,
                        value=element_values,
                        operator=node.op.value,
                        element_field=element.field,
                    ),
                )
                return
            if node.op in NULL_CHECK_OPERATORS:
                _append_input(
                    collected,
                    seen,
                    MatchedInput(
                        field=node.field,
                        value=_normalize_json(value),
                        operator=node.op.value,
                    ),
                )
                return
            _append_input(
                collected,
                seen,
                MatchedInput(
                    field=node.field,
                    value=_normalize_json(value),
                    operator=node.op.value,
                ),
            )
            return
        raise RuleConditionError(
            "unsupported condition node while collecting matched inputs: "
            f"{type(node).__name__}"
        )

    walk(condition)
    return collected


# ---------------------------------------------------------------------------
# Effects / rule evaluation
# ---------------------------------------------------------------------------
def _effect_list(items: Any) -> tuple[str, ...]:
    return tuple(
        str(_scalar_text(item)) if isinstance(item, Enum) else str(item)
        for item in items
    )


def _effects_from_action(action: Any) -> RuleEffects:
    if isinstance(action, ConstraintAction):
        return RuleEffects(
            exclude_components=_effect_list(action.exclude_components),
            exclude_architectures=_effect_list(action.exclude_architectures),
            require_components=_effect_list(action.require_components),
            require_capabilities=_effect_list(action.require_capabilities),
            require_confirmations=_effect_list(action.require_confirmations),
        )
    if isinstance(action, PolicyAction):
        return RuleEffects(
            exclude_components=_effect_list(action.exclude_components),
            exclude_architectures=_effect_list(action.exclude_architectures),
            require_components=_effect_list(action.require_components),
            require_capabilities=_effect_list(action.require_capabilities),
            require_confirmations=_effect_list(action.require_confirmations),
            reason_code=action.reason_code,
            unlock_conditions=tuple(action.unlock_conditions),
        )
    raise RuleConditionError(
        f"unsupported rule action type: {type(action).__name__}"
    )


def _rule_category(rule: Any) -> str:
    category = _scalar_text(rule.category)
    if not isinstance(category, str):
        raise RuleConditionError(f"rule {rule.id!r} has a non-string category")
    return category


def _evaluate_rule(
    rule: ConstraintRule | PolicyRule, profile: CompanyProfile
) -> tuple[RuleEvaluation, RuleHit | None]:
    if not isinstance(rule, (ConstraintRule, PolicyRule)):
        raise RuleConditionError(
            f"unsupported rule type for evaluation: {type(rule).__name__}"
        )
    truth = _eval_condition(rule.when, profile)
    inputs = tuple(_collect_inputs(rule.when, profile))
    category = _rule_category(rule)
    triggered = truth is TruthValue.TRUE
    evaluation = RuleEvaluation(
        rule_id=rule.id,
        rule_version=rule.version,
        rule_kind=rule.kind,
        category=category,
        priority=rule.priority,
        truth=truth,
        triggered=triggered,
        matched_inputs=inputs,
        reason=rule.reason,
        source=rule.source,
    )
    if not triggered:
        return evaluation, None
    hit = RuleHit(
        rule_id=rule.id,
        rule_version=rule.version,
        rule_kind=rule.kind,
        category=category,
        priority=rule.priority,
        matched_inputs=inputs,
        effects=_effects_from_action(rule.action),
        reason=rule.reason,
        source=rule.source,
    )
    return evaluation, hit


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def load_rule_set(root: str | Any | None = None) -> RuleCatalogSet:
    """Load constraints + recommendations + policies with explicit errors."""

    try:
        return load_rule_catalogs(root)
    except CatalogLoadError as exc:
        raise RuleCatalogLoadError(str(exc)) from exc


class RuleEvaluator:
    """Evaluate hard constraints and strategy policies over a CompanyProfile."""

    def __init__(
        self,
        catalogs: RuleCatalogSet | None = None,
        *,
        root: str | Any | None = None,
    ) -> None:
        if catalogs is not None and root is not None:
            raise RuleEvaluationError("pass either catalogs or root, not both")
        if catalogs is None:
            catalogs = load_rule_set(root)
        if not isinstance(catalogs, RuleCatalogSet):
            raise RuleEvaluationError(
                "catalogs must be a RuleCatalogSet, got "
                f"{type(catalogs).__name__}"
            )
        self._catalogs = catalogs

    @property
    def catalogs(self) -> RuleCatalogSet:
        return self._catalogs

    @property
    def catalog_versions(self) -> dict[str, str]:
        return dict(self._catalogs.catalog_versions)

    @property
    def rule_versions(self) -> dict[str, str]:
        return dict(self._catalogs.rule_versions)

    @property
    def rule_ids(self) -> tuple[str, ...]:
        return self._catalogs.rule_ids

    def evaluate_condition(self, condition: Any, profile: CompanyProfile) -> TruthValue:
        return _eval_condition(condition, _ensure_profile(profile))

    def evaluate_constraints(self, profile: CompanyProfile) -> tuple[RuleHit, ...]:
        profile = _ensure_profile(profile)
        hits: list[RuleHit] = []
        for rule in self._catalogs.constraints.rules:
            _evaluation, hit = _evaluate_rule(rule, profile)
            if hit is not None:
                hits.append(hit)
        return tuple(
            hit
            for _index, hit in sorted(
                enumerate(hits), key=lambda pair: (-pair[1].priority, pair[0])
            )
        )

    def evaluate_policies(self, profile: CompanyProfile) -> tuple[RuleHit, ...]:
        profile = _ensure_profile(profile)
        hits: list[RuleHit] = []
        for rule in self._catalogs.policies.rules:
            _evaluation, hit = _evaluate_rule(rule, profile)
            if hit is not None:
                hits.append(hit)
        return tuple(
            hit
            for _index, hit in sorted(
                enumerate(hits), key=lambda pair: (-pair[1].priority, pair[0])
            )
        )

    def evaluate(self, profile: CompanyProfile) -> RuleEvaluationResult:
        profile = _ensure_profile(profile)
        evaluations: list[RuleEvaluation] = []
        hits: list[RuleHit] = []
        ordered_hits: list[tuple[int, RuleHit]] = []
        index = 0
        for catalog in (self._catalogs.constraints, self._catalogs.policies):
            for rule in catalog.rules:
                evaluation, hit = _evaluate_rule(rule, profile)
                evaluations.append(evaluation)
                if hit is not None:
                    ordered_hits.append((index, hit))
                index += 1
        hits = [
            hit
            for _index, hit in sorted(
                ordered_hits, key=lambda pair: (-pair[1].priority, pair[0])
            )
        ]
        return RuleEvaluationResult(
            catalog_versions=dict(self._catalogs.catalog_versions),
            rule_versions=dict(self._catalogs.rule_versions),
            evaluations=tuple(evaluations),
            hits=tuple(hits),
        )


def evaluate_condition(condition: Any, profile: CompanyProfile) -> TruthValue:
    """Module-level helper: evaluate one condition against one profile."""

    return _eval_condition(condition, _ensure_profile(profile))


def evaluate_rules(
    profile: CompanyProfile,
    catalogs: RuleCatalogSet | None = None,
    *,
    root: str | Any | None = None,
) -> RuleEvaluationResult:
    """Convenience entry point used by the recommendation pipeline."""

    return RuleEvaluator(catalogs, root=root).evaluate(profile)
