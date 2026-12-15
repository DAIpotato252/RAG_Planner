"""Rule catalog contracts: declarative conditions, actions and catalogs.

Source: ``RAG_Planner开发计划.md`` sections 5.4, 5.5, 6, 7, 10 (phase 1/3),
11.2, 11.6.  Rules are *declarative data* evaluated later by the rule engine
(not implemented in this phase).  Conditions are structured objects only:
there is no string expression, no ``eval`` and no arbitrary code anywhere.

Field paths in conditions are validated against the real ``CompanyProfile``
model (T2) so a rule can only reference canonical profile paths and enum
values.  Condition keys are tagged with ``type`` (``always`` / ``all`` /
``any`` / ``not`` / ``compare``) so YAML and serialised JSON round-trip
without aliases or ambiguity.
"""

from __future__ import annotations

import types
from dataclasses import dataclass
from enum import Enum
from typing import (
    Annotated,
    Any,
    Literal,
    Mapping,
    Union,
    get_args,
    get_origin,
)
from types import MappingProxyType

from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.schemas.architectures import (
    ArchitectureId,
    CapabilityId,
    ComponentId,
)
from app.schemas.catalogs import Semver, UnknownableText
from app.schemas.common import (
    Confidence,
    SourceVersions,
    StrictBool,
    StrictInt,
    StrictModel,
    UtcDatetime,
    ValueStatus,
    ensure_unique,
    non_blank_text,
)
from app.schemas.company_profile import (
    BudgetPreferences,
    Deployment,
    Documents,
    Project,
    Sample,
    Security,
    Workload,
)

__all__ = [
    "ELEMENT_FIELD_REGISTRY",
    "FIELD_OPERATORS_BY_KIND",
    "EXCLUSION_PRIORITY_MAX",
    "EXCLUSION_PRIORITY_MIN",
    "MANDATORY_FLOOR_CAPABILITIES",
    "PRECEDENCE_ORDER",
    "PROFILE_FIELD_REGISTRY",
    "PROFILE_GROUPS",
    "QUALITY_FLOOR_PRIORITY_MAX",
    "QUALITY_FLOOR_PRIORITY_MIN",
    "REQUIREMENT_PRIORITY_MAX",
    "REQUIREMENT_PRIORITY_MIN",
    "TIER_OPTIMIZE_ORDER",
    "TIER_PRIORITY_MAX",
    "TIER_PRIORITY_MIN",
    "RULE_SCHEMA_VERSION",
    "TierName",
    "TierObjective",
    "PrecedenceLevel",
    "AllCondition",
    "AlwaysCondition",
    "AnyCondition",
    "Condition",
    "ConditionType",
    "ConfirmationCode",
    "ConstraintAction",
    "ConstraintCatalog",
    "ConstraintCategory",
    "ConstraintRule",
    "collect_rule_ids",
    "CostContract",
    "ElementFieldSpec",
    "ElementPredicate",
    "FieldComparison",
    "FieldOperator",
    "NotCondition",
    "ProfileFieldSpec",
    "QualityFloorAction",
    "QualityFloorRule",
    "RecommendationCatalog",
    "RecommendationRule",
    "RuleBase",
    "RuleId",
    "RulesBundle",
    "TierAction",
    "TierRule",
    "profile_field_specs",
]

RULE_SCHEMA_VERSION = "1.0.0"

RuleId = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,127}$", min_length=1, max_length=128),
]
ProfilePath = Annotated[
    str,
    StringConstraints(
        pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$", min_length=1, max_length=128
    ),
]
ElementPath = Annotated[
    str,
    StringConstraints(
        pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$", min_length=1, max_length=128
    ),
]

# ---------------------------------------------------------------------------
# CompanyProfile field registry (introspected from the T2 model)
# ---------------------------------------------------------------------------
PROFILE_GROUPS: Mapping[str, type[BaseModel]] = MappingProxyType(
    {
        "project": Project,
        "documents": Documents,
        "workload": Workload,
        "security": Security,
        "deployment": Deployment,
        "budget_preferences": BudgetPreferences,
        "sample": Sample,
    }
)

FIELD_KIND_TRISTATE = "tristate"
FIELD_KIND_ENUM = "enum"
FIELD_KIND_ENUM_LIST = "enum_list"
FIELD_KIND_ARRAY = "array"
FIELD_KIND_OTHER = "other"


@dataclass(frozen=True)
class ElementFieldSpec:
    path: str
    kind: str
    enum_values: tuple[str, ...]


@dataclass(frozen=True)
class ProfileFieldSpec:
    path: str
    kind: str
    enum_values: tuple[str, ...] = ()
    element_fields: tuple[str, ...] = ()


def _unwrap_annotated(annotation: Any) -> Any:
    while get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    return annotation


def _strip_optional(annotation: Any) -> Any:
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        args = getattr(annotation, "__args__", ())
        non_none = tuple(arg for arg in args if arg is not type(None))
        if len(non_none) == 1 and len(non_none) != len(args):
            return non_none[0]
    return annotation


def _normalize_annotation(annotation: Any) -> Any:
    current = annotation
    for _ in range(4):
        unwrapped = _unwrap_annotated(current)
        if unwrapped is not current:
            current = unwrapped
            continue
        stripped = _strip_optional(current)
        if stripped is not current:
            current = stripped
            continue
        break
    return current


def _is_tristate(annotation: Any) -> bool:
    if get_origin(annotation) not in (Union, types.UnionType):
        return False
    args = get_args(annotation)
    if len(args) != 2:
        return False
    first, second = args
    for candidate_bool, candidate_literal in ((first, second), (second, first)):
        if (
            candidate_bool is bool
            and get_origin(candidate_literal) is Literal
            and get_args(candidate_literal) == ("unknown",)
        ):
            return True
    return False


def _enum_values(enum_cls: type[Enum]) -> tuple[str, ...]:
    return tuple(str(item.value) for item in enum_cls)


def _element_field_specs(model: type[BaseModel], depth: int = 0) -> dict[str, ElementFieldSpec]:
    specs: dict[str, ElementFieldSpec] = {}
    for name, field in model.model_fields.items():
        annotation = _normalize_annotation(field.annotation)
        if isinstance(annotation, type) and issubclass(annotation, Enum):
            specs[name] = ElementFieldSpec(name, FIELD_KIND_ENUM, _enum_values(annotation))
            continue
        origin = get_origin(annotation)
        if origin is list and get_args(annotation):
            item = _normalize_annotation(get_args(annotation)[0])
            if isinstance(item, type) and issubclass(item, Enum):
                specs[name] = ElementFieldSpec(
                    name, FIELD_KIND_ENUM_LIST, _enum_values(item)
                )
            continue
        if (
            depth < 1
            and isinstance(annotation, type)
            and issubclass(annotation, BaseModel)
        ):
            for sub_name, sub_spec in _element_field_specs(annotation, depth + 1).items():
                full = f"{name}.{sub_name}"
                specs[full] = ElementFieldSpec(full, sub_spec.kind, sub_spec.enum_values)
    return specs


def _annotation_spec(annotation: Any) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    normalized = _normalize_annotation(annotation)
    if _is_tristate(normalized):
        return FIELD_KIND_TRISTATE, (), ()
    if isinstance(normalized, type) and issubclass(normalized, Enum):
        return FIELD_KIND_ENUM, _enum_values(normalized), ()
    origin = get_origin(normalized)
    if origin is list and get_args(normalized):
        item = _normalize_annotation(get_args(normalized)[0])
        if isinstance(item, type) and issubclass(item, Enum):
            return FIELD_KIND_ENUM_LIST, _enum_values(item), ()
        if isinstance(item, type) and issubclass(item, BaseModel):
            element_specs = _element_field_specs(item)
            return FIELD_KIND_ARRAY, (), tuple(element_specs.keys())
    return FIELD_KIND_OTHER, (), ()


def _build_profile_registry() -> tuple[
    dict[str, ProfileFieldSpec], dict[str, dict[str, ElementFieldSpec]]
]:
    registry: dict[str, ProfileFieldSpec] = {}
    elements: dict[str, dict[str, ElementFieldSpec]] = {}
    for group_name, model in PROFILE_GROUPS.items():
        for field_name, field in model.model_fields.items():
            path = f"{group_name}.{field_name}"
            kind, enum_values, element_paths = _annotation_spec(field.annotation)
            registry[path] = ProfileFieldSpec(
                path=path,
                kind=kind,
                enum_values=enum_values,
                element_fields=element_paths,
            )
            if kind == FIELD_KIND_ARRAY:
                annotation = _normalize_annotation(field.annotation)
                item_model = _normalize_annotation(get_args(annotation)[0])
                elements[path] = _element_field_specs(item_model)
    return registry, elements


_REGISTRY, _ELEMENT_REGISTRY = _build_profile_registry()
PROFILE_FIELD_REGISTRY: Mapping[str, ProfileFieldSpec] = MappingProxyType(_REGISTRY)
ELEMENT_FIELD_REGISTRY: Mapping[str, Mapping[str, ElementFieldSpec]] = MappingProxyType(
    {path: MappingProxyType(specs) for path, specs in _ELEMENT_REGISTRY.items()}
)


def profile_field_specs() -> Mapping[str, ProfileFieldSpec]:
    """Return the read-only registry of canonical CompanyProfile rule paths."""

    return PROFILE_FIELD_REGISTRY


# ---------------------------------------------------------------------------
# Conditions (declarative, structured, no strings-as-code)
# ---------------------------------------------------------------------------
class ConditionType(str, Enum):
    ALWAYS = "always"
    ALL = "all"
    ANY = "any"
    NOT = "not"
    COMPARE = "compare"


class FieldOperator(str, Enum):
    EQUALS = "equals"
    NOT_EQUALS = "not_equals"
    IN = "in"
    NOT_IN = "not_in"
    CONTAINS = "contains"
    NOT_CONTAINS = "not_contains"
    IS_TRUE = "is_true"
    IS_FALSE = "is_false"
    IS_UNKNOWN = "is_unknown"
    IS_NULL = "is_null"
    NOT_NULL = "not_null"
    ANY_MATCH = "any_match"
    ALL_MATCH = "all_match"
    NONE_MATCH = "none_match"


ARRAY_MATCH_OPERATORS = frozenset(
    {
        FieldOperator.ANY_MATCH,
        FieldOperator.ALL_MATCH,
        FieldOperator.NONE_MATCH,
    }
)
SCALAR_VALUE_OPERATORS = frozenset(
    {FieldOperator.EQUALS, FieldOperator.NOT_EQUALS}
)
SCALAR_LIST_OPERATORS = frozenset({FieldOperator.IN, FieldOperator.NOT_IN})
TRUTH_CHECK_OPERATORS = frozenset(
    {FieldOperator.IS_TRUE, FieldOperator.IS_FALSE, FieldOperator.IS_UNKNOWN}
)
NULL_CHECK_OPERATORS = frozenset({FieldOperator.IS_NULL, FieldOperator.NOT_NULL})

FIELD_OPERATORS_BY_KIND: Mapping[str, frozenset[FieldOperator]] = MappingProxyType(
    {
        FIELD_KIND_TRISTATE: frozenset(
            SCALAR_VALUE_OPERATORS
            | SCALAR_LIST_OPERATORS
            | TRUTH_CHECK_OPERATORS
        ),
        FIELD_KIND_ENUM: frozenset(SCALAR_VALUE_OPERATORS | SCALAR_LIST_OPERATORS),
        FIELD_KIND_ENUM_LIST: frozenset(
            {FieldOperator.CONTAINS, FieldOperator.NOT_CONTAINS}
        ),
        FIELD_KIND_ARRAY: ARRAY_MATCH_OPERATORS | NULL_CHECK_OPERATORS,
        FIELD_KIND_OTHER: frozenset(),
    }
)


def _strict_rule_value(value: Any, *, allow_none: bool) -> Any:
    if value is None:
        if allow_none:
            return value
        raise ValueError("value is required")
    if type(value) is bool or isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    raise ValueError(
        "value must be a boolean, a string, a list of strings, or null where allowed"
    )


class ElementPredicate(StrictModel):
    """Predicate over one element of an array field (e.g. a server group)."""

    field: ElementPath
    op: Literal["equals", "not_equals", "in", "not_in"]
    value: bool | str | list[str]

    @field_validator("value", mode="before")
    @classmethod
    def _value_type(cls, value: Any) -> Any:
        return _strict_rule_value(value, allow_none=False)


class FieldComparison(StrictModel):
    """Comparison against one canonical CompanyProfile field."""

    type: Literal["compare"]
    field: ProfilePath
    op: FieldOperator
    value: bool | str | list[str] | None = None
    element: ElementPredicate | None = None

    @field_validator("value", mode="before")
    @classmethod
    def _value_type(cls, value: Any) -> Any:
        return _strict_rule_value(value, allow_none=True)

    def _validate_scalar(self, spec: ProfileFieldSpec, value: Any) -> None:
        domain: tuple[Any, ...]
        if spec.kind == FIELD_KIND_TRISTATE:
            domain = (True, False, "unknown")
        else:
            domain = spec.enum_values
        if type(value) is bool or isinstance(value, str):
            if not any(type(value) is type(item) and value == item for item in domain):
                allowed = ", ".join(repr(item) for item in domain)
                raise ValueError(
                    f"value {value!r} is not valid for field {self.field!r}; "
                    f"allowed: {allowed}"
                )
            return
        raise ValueError(
            f"value for field {self.field!r} must be a single scalar, got {type(value).__name__}"
        )

    def _validate_scalar_list(self, spec: ProfileFieldSpec, value: Any) -> None:
        if not isinstance(value, list) or not value:
            raise ValueError(
                f"operator {self.op.value} on field {self.field!r} requires a non-empty list"
            )
        ensure_unique(value)
        for item in value:
            self._validate_scalar(spec, item)

    @model_validator(mode="after")
    def _validate(self) -> "FieldComparison":
        spec = PROFILE_FIELD_REGISTRY.get(self.field)
        if spec is None:
            raise ValueError(
                f"unknown CompanyProfile field path: {self.field!r} "
                "(paths must use canonical T2 field paths)"
            )
        allowed_ops = FIELD_OPERATORS_BY_KIND[spec.kind]
        if self.op not in allowed_ops:
            raise ValueError(
                f"operator {self.op.value!r} is not allowed for {spec.kind} field "
                f"{self.field!r}; allowed: "
                + ", ".join(sorted(op.value for op in allowed_ops))
            )
        if self.op in ARRAY_MATCH_OPERATORS:
            if self.element is None:
                raise ValueError(
                    f"operator {self.op.value!r} on array field {self.field!r} requires "
                    "an 'element' predicate"
                )
            if self.value is not None:
                raise ValueError(
                    "top-level 'value' is not allowed with array match operators"
                )
            element_specs = ELEMENT_FIELD_REGISTRY.get(self.field, {})
            element_spec = element_specs.get(self.element.field)
            if element_spec is None:
                raise ValueError(
                    f"unknown element field {self.element.field!r} for array field "
                    f"{self.field!r}; allowed: " + ", ".join(sorted(element_specs))
                )
            domain = element_spec.enum_values
            if self.element.op in ("equals", "not_equals"):
                if not isinstance(self.element.value, str):
                    raise ValueError(
                        f"element operator {self.element.op!r} requires a scalar value"
                    )
                if self.element.value not in domain:
                    raise ValueError(
                        f"element value {self.element.value!r} is not valid for "
                        f"{self.element.field!r}; allowed: " + ", ".join(domain)
                    )
            else:
                if not isinstance(self.element.value, list) or not self.element.value:
                    raise ValueError(
                        f"element operator {self.element.op!r} requires a non-empty list"
                    )
                ensure_unique(self.element.value)
                for item in self.element.value:
                    if item not in domain:
                        raise ValueError(
                            f"element value {item!r} is not valid for "
                            f"{self.element.field!r}; allowed: " + ", ".join(domain)
                        )
            return self
        if self.op in NULL_CHECK_OPERATORS:
            if self.value is not None:
                raise ValueError(
                    f"operator {self.op.value!r} does not take a value"
                )
            if self.element is not None:
                raise ValueError(
                    f"operator {self.op.value!r} does not take an element predicate"
                )
            return self
        if self.element is not None:
            raise ValueError(
                "'element' is only allowed with any_match/all_match/none_match operators"
            )
        if self.op in TRUTH_CHECK_OPERATORS:
            if self.value is not None:
                raise ValueError(
                    f"operator {self.op.value!r} does not take a value"
                )
            return self
        if self.op in SCALAR_LIST_OPERATORS:
            self._validate_scalar_list(spec, self.value)
            return self
        if self.op in SCALAR_VALUE_OPERATORS or self.op in (
            FieldOperator.CONTAINS,
            FieldOperator.NOT_CONTAINS,
        ):
            if isinstance(self.value, list) or self.value is None:
                raise ValueError(
                    f"operator {self.op.value!r} requires a single scalar value"
                )
            self._validate_scalar(spec, self.value)
            return self
        raise ValueError(f"unsupported operator: {self.op.value}")  # pragma: no cover


class AlwaysCondition(StrictModel):
    type: Literal["always"]


class AllCondition(StrictModel):
    type: Literal["all"]
    conditions: Annotated[list["Condition"], Field(min_length=1, max_length=64)]

    @field_validator("conditions")
    @classmethod
    def _not_nested_all(cls, value: list[Any]) -> list[Any]:
        for item in value:
            if isinstance(item, AlwaysCondition):
                raise ValueError("'always' is not allowed inside 'all'")
            if isinstance(item, AllCondition):
                raise ValueError("nested 'all' conditions must be flattened")
        return value


class AnyCondition(StrictModel):
    type: Literal["any"]
    conditions: Annotated[list["Condition"], Field(min_length=1, max_length=64)]

    @field_validator("conditions")
    @classmethod
    def _not_always(cls, value: list[Any]) -> list[Any]:
        for item in value:
            if isinstance(item, AlwaysCondition):
                raise ValueError("'always' is not allowed inside 'any'")
        return value


class NotCondition(StrictModel):
    type: Literal["not"]
    condition: "Condition"


Condition = Annotated[
    Union[
        AlwaysCondition,
        AllCondition,
        AnyCondition,
        NotCondition,
        FieldComparison,
    ],
    Field(discriminator="type"),
]

# Models with forward references to the recursive Condition union.
AllCondition.model_rebuild()
AnyCondition.model_rebuild()
NotCondition.model_rebuild()

# ---------------------------------------------------------------------------
# Rule actions
# ---------------------------------------------------------------------------
class ConstraintCategory(str, Enum):
    DATA_EGRESS = "data_egress"
    ACCESS_CONTROL = "access_control"
    REALTIME_BUSINESS = "realtime_business"
    HIGH_RISK = "high_risk"
    RESOURCE_FEASIBILITY = "resource_feasibility"
    BUDGET = "budget"


class ConfirmationCode(str, Enum):
    """Confirmations a hard-constraint rule may demand when a field is unknown."""

    DATA_BOUNDARY_CONFIRMATION = "data_boundary_confirmation"
    EXTERNAL_SERVICE_CONFIRMATION = "external_service_confirmation"
    ACL_REQUIREMENT_CONFIRMATION = "acl_requirement_confirmation"
    HIGH_RISK_SAFEGUARDS_CONFIRMATION = "high_risk_safeguards_confirmation"
    REALTIME_INTEGRATION_CONFIRMATION = "realtime_integration_confirmation"
    BUDGET_CAP_CONFIRMATION = "budget_cap_confirmation"


class ConstraintAction(StrictModel):
    """Declarative effects of a hard-constraint rule (evaluated later)."""

    exclude_components: Annotated[list[ComponentId], Field(max_length=32)] = Field(
        default_factory=list
    )
    exclude_architectures: Annotated[list[ArchitectureId], Field(max_length=16)] = Field(
        default_factory=list
    )
    require_components: Annotated[list[ComponentId], Field(max_length=32)] = Field(
        default_factory=list
    )
    require_capabilities: Annotated[list[CapabilityId], Field(max_length=32)] = Field(
        default_factory=list
    )
    require_confirmations: Annotated[list[ConfirmationCode], Field(max_length=16)] = Field(
        default_factory=list
    )

    @field_validator(
        "exclude_components",
        "exclude_architectures",
        "require_components",
        "require_capabilities",
        "require_confirmations",
    )
    @classmethod
    def _unique(cls, value: list[Any]) -> list[Any]:
        return ensure_unique(value)

    @model_validator(mode="after")
    def _at_least_one_effect(self) -> "ConstraintAction":
        if not (
            self.exclude_components
            or self.exclude_architectures
            or self.require_components
            or self.require_capabilities
            or self.require_confirmations
        ):
            raise ValueError("a constraint rule action must declare at least one effect")
        return self


class RuleBase(StrictModel):
    """Fields shared by every rule (stable id, semver, priority, provenance)."""

    id: RuleId
    version: Semver
    priority: Annotated[StrictInt, Field(ge=1, le=1000)]
    description: non_blank_text(500)
    reason: non_blank_text(500)
    source: non_blank_text(200)


EXCLUSION_PRIORITY_MIN = 900
EXCLUSION_PRIORITY_MAX = 1000
REQUIREMENT_PRIORITY_MIN = 700
REQUIREMENT_PRIORITY_MAX = 899
TIER_PRIORITY_MIN = 1
TIER_PRIORITY_MAX = 499
QUALITY_FLOOR_PRIORITY_MIN = 500
QUALITY_FLOOR_PRIORITY_MAX = 699


class ConstraintRule(RuleBase):
    """Hard constraint: exclusion/requirement with priority-banded ordering.

    Priority semantics (development plan 5.4): exclusion rules (900..1000) run
    before requirement-only rules (700..899), both before tier optimisation.
    """

    kind: Literal["hard_constraint"]
    category: ConstraintCategory
    when: Condition
    action: ConstraintAction

    @model_validator(mode="after")
    def _priority_band(self) -> "ConstraintRule":
        has_exclusion = bool(
            self.action.exclude_components or self.action.exclude_architectures
        )
        if has_exclusion:
            if not (EXCLUSION_PRIORITY_MIN <= self.priority <= EXCLUSION_PRIORITY_MAX):
                raise ValueError(
                    "constraint rules with exclusion actions require priority in "
                    f"{EXCLUSION_PRIORITY_MIN}..{EXCLUSION_PRIORITY_MAX}, got {self.priority}"
                )
        elif not (REQUIREMENT_PRIORITY_MIN <= self.priority <= REQUIREMENT_PRIORITY_MAX):
            raise ValueError(
                "constraint rules without exclusion actions require priority in "
                f"{REQUIREMENT_PRIORITY_MIN}..{REQUIREMENT_PRIORITY_MAX}, got {self.priority}"
            )
        return self


# ---------------------------------------------------------------------------
# Tiers and quality floor
# ---------------------------------------------------------------------------
class PrecedenceLevel(str, Enum):
    HARD_CONSTRAINTS = "hard_constraints"
    QUALITY_FLOOR = "quality_floor"
    COST_AND_PREFERENCES = "cost_and_preferences"


PRECEDENCE_ORDER: tuple[PrecedenceLevel, ...] = (
    PrecedenceLevel.HARD_CONSTRAINTS,
    PrecedenceLevel.QUALITY_FLOOR,
    PrecedenceLevel.COST_AND_PREFERENCES,
)


class TierName(str, Enum):
    ECONOMIC = "economic"
    BALANCED = "balanced"
    HIGH_QUALITY = "high_quality"


class TierObjective(str, Enum):
    """Optimisation objectives available to tier declarations."""

    MINIMIZE_ONE_TIME_COST = "minimize_one_time_cost"
    MINIMIZE_MONTHLY_COST = "minimize_monthly_cost"
    MINIMIZE_OPS_COMPLEXITY = "minimize_ops_complexity"
    MAXIMIZE_PREFERENCE_WEIGHTED_SCORE = "maximize_preference_weighted_score"
    MAXIMIZE_RETRIEVAL_AND_ANSWER_QUALITY = "maximize_retrieval_and_answer_quality"
    MAXIMIZE_CITATION_VERIFIABILITY = "maximize_citation_verifiability"
    MAXIMIZE_STABILITY = "maximize_stability"


TIER_OPTIMIZE_ORDER: Mapping[TierName, tuple[TierObjective, ...]] = MappingProxyType(
    {
        TierName.ECONOMIC: (
            TierObjective.MINIMIZE_ONE_TIME_COST,
            TierObjective.MINIMIZE_MONTHLY_COST,
            TierObjective.MINIMIZE_OPS_COMPLEXITY,
        ),
        TierName.BALANCED: (TierObjective.MAXIMIZE_PREFERENCE_WEIGHTED_SCORE,),
        TierName.HIGH_QUALITY: (
            TierObjective.MAXIMIZE_RETRIEVAL_AND_ANSWER_QUALITY,
            TierObjective.MAXIMIZE_CITATION_VERIFIABILITY,
            TierObjective.MAXIMIZE_STABILITY,
        ),
    }
)

MANDATORY_FLOOR_CAPABILITIES: frozenset[CapabilityId] = frozenset(
    {
        CapabilityId.ACL_PREFILTER,
        CapabilityId.CITATION,
        CapabilityId.AUDIT,
        CapabilityId.HUMAN_REVIEW,
    }
)


def _is_precedence_order(value: list[PrecedenceLevel]) -> bool:
    return tuple(value) == PRECEDENCE_ORDER


class TierAction(StrictModel):
    """Declarative tier definition (development plan 5.5.1).

    Hard constraints and the quality floor always take precedence over cost
    and preferences; a tier is a priority order over objectives, not a scoring
    formula (scoring is implemented later).
    """

    tier: TierName
    is_default: StrictBool
    optimize_order: Annotated[list[TierObjective], Field(min_length=1, max_length=8)]
    precedence: Annotated[list[PrecedenceLevel], Field(min_length=3, max_length=3)]

    @field_validator("optimize_order")
    @classmethod
    def _unique_order(cls, value: list[TierObjective]) -> list[TierObjective]:
        return ensure_unique(value)

    @model_validator(mode="after")
    def _validate(self) -> "TierAction":
        if not _is_precedence_order(self.precedence):
            raise ValueError(
                "tier precedence must be exactly [hard_constraints, quality_floor, "
                "cost_and_preferences]"
            )
        if self.is_default != (self.tier is TierName.BALANCED):
            raise ValueError(
                "is_default must be true only for the balanced tier, false otherwise"
            )
        expected = TIER_OPTIMIZE_ORDER[self.tier]
        if tuple(self.optimize_order) != expected:
            raise ValueError(
                f"tier {self.tier.value} optimize_order must be "
                f"[{', '.join(item.value for item in expected)}]"
            )
        return self


class TierRule(RuleBase):
    kind: Literal["tier_definition"]
    category: Literal["tier"]
    priority: Annotated[StrictInt, Field(ge=TIER_PRIORITY_MIN, le=TIER_PRIORITY_MAX)]
    when: AlwaysCondition
    action: TierAction


class QualityFloorAction(StrictModel):
    """Declarative minimum quality gate (never removable for cost)."""

    precedence: Annotated[list[PrecedenceLevel], Field(min_length=3, max_length=3)]
    mandatory_capabilities: Annotated[list[CapabilityId], Field(min_length=4, max_length=32)]
    quantitative_thresholds: UnknownableText
    on_violation: Literal["exclude_candidate"]

    @field_validator("mandatory_capabilities")
    @classmethod
    def _unique_caps(cls, value: list[CapabilityId]) -> list[CapabilityId]:
        return ensure_unique(value)

    @model_validator(mode="after")
    def _validate(self) -> "QualityFloorAction":
        if not _is_precedence_order(self.precedence):
            raise ValueError(
                "quality floor precedence must be exactly [hard_constraints, "
                "quality_floor, cost_and_preferences]"
            )
        missing = MANDATORY_FLOOR_CAPABILITIES - set(self.mandatory_capabilities)
        if missing:
            raise ValueError(
                "quality floor must keep mandatory capabilities: "
                + ", ".join(sorted(item.value for item in missing))
            )
        if self.quantitative_thresholds.status is not ValueStatus.UNKNOWN:
            raise ValueError(
                "quantitative quality thresholds are not sourced in schema 1.0.0; "
                "keep quantitative_thresholds at status=unknown with value=null"
            )
        return self


class QualityFloorRule(RuleBase):
    kind: Literal["quality_floor"]
    category: Literal["quality_floor"]
    priority: Annotated[
        StrictInt, Field(ge=QUALITY_FLOOR_PRIORITY_MIN, le=QUALITY_FLOOR_PRIORITY_MAX)
    ]
    when: AlwaysCondition
    action: QualityFloorAction


# ---------------------------------------------------------------------------
# Rule catalogs
# ---------------------------------------------------------------------------
RecommendationRule = Annotated[
    Union[TierRule, QualityFloorRule], Field(discriminator="kind")
]


class ConstraintCatalog(StrictModel):
    schema_version: Literal["1.0.0"]
    catalog_type: Literal["constraints"]
    catalog_version: Semver
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: Annotated[list[non_blank_text(500)], Field(max_length=20)]
    confidence: Confidence
    rules: Annotated[list[ConstraintRule], Field(min_length=1, max_length=200)]

    @field_validator("rules")
    @classmethod
    def _unique_ids(cls, value: list[ConstraintRule]) -> list[ConstraintRule]:
        ensure_unique([rule.id for rule in value])
        return value


class CostContract(StrictModel):
    """Explicit "cost module not implemented" contract for the MVP."""

    cost_module_status: Literal["not_implemented"]
    amount_status: Literal["unknown"]
    amounts: None = None
    notes: non_blank_text(500)


class RecommendationCatalog(StrictModel):
    schema_version: Literal["1.0.0"]
    catalog_type: Literal["recommendations"]
    catalog_version: Semver
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: Annotated[list[non_blank_text(500)], Field(max_length=20)]
    confidence: Confidence
    cost_contract: CostContract
    rules: Annotated[list[RecommendationRule], Field(min_length=2, max_length=200)]

    @field_validator("rules")
    @classmethod
    def _unique_ids(cls, value: list[Any]) -> list[Any]:
        ensure_unique([rule.id for rule in value])
        return value

    @model_validator(mode="after")
    def _validate_catalog_semantics(self) -> "RecommendationCatalog":
        tiers = [
            rule.action.tier
            for rule in self.rules
            if isinstance(rule, TierRule)
        ]
        expected_tiers = {tier.value for tier in TierName}
        if {tier.value for tier in tiers} != expected_tiers:
            raise ValueError(
                "recommendation catalog must declare exactly the three tiers: "
                + ", ".join(sorted(expected_tiers))
            )
        if len(tiers) != len(TierName):
            raise ValueError("each tier must be declared exactly once")
        defaults = [tier for tier in tiers if tier is TierName.BALANCED]
        if len(defaults) != 1:
            raise ValueError("the balanced tier must be the single default tier")
        floors = [rule for rule in self.rules if isinstance(rule, QualityFloorRule)]
        if len(floors) < 1:
            raise ValueError("recommendation catalog must declare at least one quality floor")
        return self


class RulesBundle(StrictModel):
    constraints: ConstraintCatalog
    recommendations: RecommendationCatalog

    @model_validator(mode="after")
    def _unique_ids_across_catalogs(self) -> "RulesBundle":
        ids = [rule.id for rule in self.constraints.rules] + [
            rule.id for rule in self.recommendations.rules
        ]
        if len(ids) != len(set(ids)):
            raise ValueError("rule ids must be unique across the whole rules bundle")
        return self


def collect_rule_ids(bundle: RulesBundle) -> tuple[str, ...]:
    """Return all rule ids in catalog order (constraints then recommendations)."""

    return tuple(rule.id for rule in bundle.constraints.rules) + tuple(
        rule.id for rule in bundle.recommendations.rules
    )
