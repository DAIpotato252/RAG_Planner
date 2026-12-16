"""Phase 3 strategy policy rule contracts (deterministic, no LLM required).

The existing ``app.schemas.rules`` module (phase 1/2 contract, immutable for
phase 3) describes hard constraints and recommendation tiers.  Phase 3 adds a
small, strict strategy-policy catalog on top of it:

* conditions reuse the declarative ``FieldComparison`` (including element
  predicates) and add a ``range_bound`` leaf for the normalized range fields
  of ``CompanyProfile`` (budgets, load estimates);
* every policy rule has an explicit ``id`` and semver ``version`` and belongs
  to a stable category (budget, scalability, infrastructure);
* policy actions carry the same five declarative effect lists as hard
  constraints plus a stable exclusion reason code and human-readable unlock
  conditions.

All models are strict (``extra=forbid``); unknown fields, unknown enum values,
duplicate ids and ambiguous rule data are rejected at load time.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal, Union

from pydantic import Field, field_validator, model_validator

from app.schemas.architectures import ArchitectureId, CapabilityId, ComponentId
from app.schemas.catalogs import Semver
from app.schemas.common import (
    Confidence,
    FiniteNumber,
    JsonValue,
    SourceVersions,
    StrictModel,
    UtcDatetime,
    ensure_unique,
    non_blank_text,
)
from app.schemas.recommendation import ExclusionReasonCode
from app.schemas.rules import (
    ConfirmationCode,
    ConstraintAction,
    ConstraintCatalog,
    FieldComparison,
    RecommendationCatalog,
    RuleBase,
)

__all__ = [
    "POLICY_RULE_KIND",
    "POLICY_SCHEMA_VERSION",
    "MatchedInput",
    "PolicyAction",
    "PolicyAllCondition",
    "PolicyAlwaysCondition",
    "PolicyAnyCondition",
    "PolicyCatalog",
    "PolicyCategory",
    "PolicyCondition",
    "PolicyNotCondition",
    "PolicyRule",
    "RangeBound",
    "RangeBoundCondition",
    "RangeField",
    "RangeOperator",
    "RuleEffects",
    "RuleEvaluation",
    "RuleEvaluationResult",
    "RuleHit",
    "RuleCatalogSet",
    "TruthValue",
]

POLICY_SCHEMA_VERSION = "1.0.0"
POLICY_RULE_KIND = "strategy_policy"


class PolicyCategory(str, Enum):
    """Stable policy families; the catalog must cover every family."""

    BUDGET = "budget"
    SCALABILITY = "scalability"
    INFRASTRUCTURE = "infrastructure"


class RangeField(str, Enum):
    """Canonical CompanyProfile range fields usable in ``range_bound``."""

    ONE_TIME_BUDGET = "budget_preferences.one_time_budget"
    MONTHLY_BUDGET = "budget_preferences.monthly_budget"
    DAILY_ACTIVE_USERS = "workload.daily_active_users"
    QUESTIONS_PER_USER_PER_DAY = "workload.questions_per_user_per_day"


class RangeBound(str, Enum):
    LOWER = "lower"
    UPPER = "upper"


class RangeOperator(str, Enum):
    EQUALS = "equals"
    NOT_EQUALS = "not_equals"
    LESS_THAN = "less_than"
    LESS_OR_EQUAL = "less_or_equal"
    GREATER_THAN = "greater_than"
    GREATER_OR_EQUAL = "greater_or_equal"


class PolicyAlwaysCondition(StrictModel):
    type: Literal["always"]


class PolicyAllCondition(StrictModel):
    type: Literal["all"]
    conditions: Annotated[list["PolicyCondition"], Field(min_length=1, max_length=64)]

    @field_validator("conditions")
    @classmethod
    def _not_nested_all(cls, value: list[Any]) -> list[Any]:
        for item in value:
            if isinstance(item, PolicyAlwaysCondition):
                raise ValueError("'always' is not allowed inside 'all'")
            if isinstance(item, PolicyAllCondition):
                raise ValueError("nested 'all' conditions must be flattened")
        return value


class PolicyAnyCondition(StrictModel):
    type: Literal["any"]
    conditions: Annotated[list["PolicyCondition"], Field(min_length=1, max_length=64)]

    @field_validator("conditions")
    @classmethod
    def _not_always(cls, value: list[Any]) -> list[Any]:
        for item in value:
            if isinstance(item, PolicyAlwaysCondition):
                raise ValueError("'always' is not allowed inside 'any'")
        return value


class PolicyNotCondition(StrictModel):
    type: Literal["not"]
    condition: "PolicyCondition"


class RangeBoundCondition(StrictModel):
    """Compare one normalized range bound (lower/upper) with a number.

    When the range is ``value_status=unknown`` the condition evaluates to
    Kleene *unknown* (never true and never false).
    """

    type: Literal["range_bound"]
    field: RangeField
    bound: RangeBound
    op: RangeOperator
    value: Annotated[FiniteNumber, Field(ge=0)]


PolicyCondition = Annotated[
    Union[
        PolicyAlwaysCondition,
        PolicyAllCondition,
        PolicyAnyCondition,
        PolicyNotCondition,
        FieldComparison,
        RangeBoundCondition,
    ],
    Field(discriminator="type"),
]

# Models with forward references to the recursive PolicyCondition union.
PolicyAllCondition.model_rebuild()
PolicyAnyCondition.model_rebuild()
PolicyNotCondition.model_rebuild()


class PolicyAction(StrictModel):
    """Declarative effects of one strategy policy."""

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
    reason_code: ExclusionReasonCode
    unlock_conditions: Annotated[list[non_blank_text(500)], Field(max_length=16)] = Field(
        default_factory=list
    )

    @field_validator(
        "exclude_components",
        "exclude_architectures",
        "require_components",
        "require_capabilities",
        "require_confirmations",
        "unlock_conditions",
    )
    @classmethod
    def _unique(cls, value: list[Any]) -> list[Any]:
        return ensure_unique(value)

    @model_validator(mode="after")
    def _at_least_one_effect(self) -> "PolicyAction":
        if not (
            self.exclude_components
            or self.exclude_architectures
            or self.require_components
            or self.require_capabilities
            or self.require_confirmations
        ):
            raise ValueError("a policy rule action must declare at least one effect")
        return self


class PolicyRule(RuleBase):
    """One traceable strategy policy (stable id + version + category)."""

    kind: Literal["strategy_policy"]
    category: PolicyCategory
    when: PolicyCondition
    action: PolicyAction


class PolicyCatalog(StrictModel):
    schema_version: Literal["1.0.0"]
    catalog_type: Literal["policies"]
    catalog_version: Semver
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: Annotated[list[non_blank_text(500)], Field(max_length=20)]
    confidence: Confidence
    rules: Annotated[list[PolicyRule], Field(min_length=1, max_length=200)]

    @field_validator("rules")
    @classmethod
    def _unique_ids(cls, value: list[PolicyRule]) -> list[PolicyRule]:
        ensure_unique([rule.id for rule in value])
        return value

    @model_validator(mode="after")
    def _covers_categories(self) -> "PolicyCatalog":
        declared = {rule.category for rule in self.rules}
        missing = set(PolicyCategory) - declared
        if missing:
            raise ValueError(
                "policy catalog must declare at least one rule for every category; "
                "missing: " + ", ".join(sorted(item.value for item in missing))
            )
        return self


class RuleCatalogSet(StrictModel):
    """All three rule catalogs with cross-catalog id uniqueness and versions."""

    constraints: ConstraintCatalog
    recommendations: RecommendationCatalog
    policies: PolicyCatalog

    @model_validator(mode="after")
    def _unique_ids_across_catalogs(self) -> "RuleCatalogSet":
        ids = (
            [rule.id for rule in self.constraints.rules]
            + [rule.id for rule in self.recommendations.rules]
            + [rule.id for rule in self.policies.rules]
        )
        if len(ids) != len(set(ids)):
            raise ValueError("rule ids must be unique across the whole rule catalog set")
        return self

    @property
    def catalog_versions(self) -> dict[str, str]:
        """Map catalog type to its explicit catalog version."""

        return {
            "constraints": self.constraints.catalog_version,
            "recommendations": self.recommendations.catalog_version,
            "policies": self.policies.catalog_version,
        }

    @property
    def rule_ids(self) -> tuple[str, ...]:
        """All rule ids in deterministic catalog order."""

        return (
            tuple(rule.id for rule in self.constraints.rules)
            + tuple(rule.id for rule in self.recommendations.rules)
            + tuple(rule.id for rule in self.policies.rules)
        )

    @property
    def rule_versions(self) -> dict[str, str]:
        """Map every rule id to its explicit semver version."""

        return {
            rule.id: rule.version
            for catalog in (self.constraints, self.recommendations, self.policies)
            for rule in catalog.rules
        }


# ---------------------------------------------------------------------------
# Deterministic evaluation contracts (phase 3)
# ---------------------------------------------------------------------------
class TruthValue(str, Enum):
    """Kleene three-valued truth used by the rule evaluator."""

    TRUE = "true"
    FALSE = "false"
    UNKNOWN = "unknown"


class MatchedInput(StrictModel):
    """One profile field value that a rule condition reads.

    ``field`` is the canonical ``CompanyProfile`` path; ``value`` is the
    normalized value at evaluation time.  For array-match conditions
    ``element_field`` names the element sub-path and ``value`` is the list of
    element values in profile order.
    """

    field: str
    value: JsonValue
    operator: str | None = None
    element_field: str | None = None


class RuleEffects(StrictModel):
    """The declarative effects of a triggered rule (constraints or policies)."""

    exclude_components: tuple[str, ...] = ()
    exclude_architectures: tuple[str, ...] = ()
    require_components: tuple[str, ...] = ()
    require_capabilities: tuple[str, ...] = ()
    require_confirmations: tuple[str, ...] = ()
    reason_code: ExclusionReasonCode | None = None
    unlock_conditions: tuple[str, ...] = ()


class RuleEvaluation(StrictModel):
    """Truth value and provenance of one evaluated rule (hit or not)."""

    rule_id: str
    rule_version: str
    rule_kind: str
    category: str
    priority: int
    truth: TruthValue
    triggered: bool
    matched_inputs: tuple[MatchedInput, ...] = ()
    reason: str
    source: str


class RuleHit(StrictModel):
    """One triggered rule with its full traceable effects."""

    rule_id: str
    rule_version: str
    rule_kind: str
    category: str
    priority: int
    matched_inputs: tuple[MatchedInput, ...] = ()
    effects: RuleEffects
    reason: str
    source: str


class RuleEvaluationResult(StrictModel):
    """Deterministic result of evaluating constraints and policies together."""

    catalog_versions: dict[str, str]
    rule_versions: dict[str, str]
    evaluations: tuple[RuleEvaluation, ...]
    hits: tuple[RuleHit, ...]

    @property
    def hit_rule_ids(self) -> tuple[str, ...]:
        return tuple(hit.rule_id for hit in self.hits)

    @property
    def unknown_rule_ids(self) -> tuple[str, ...]:
        return tuple(
            evaluation.rule_id
            for evaluation in self.evaluations
            if evaluation.truth is TruthValue.UNKNOWN
        )

    @property
    def unknown_evaluations(self) -> tuple[RuleEvaluation, ...]:
        return tuple(
            evaluation
            for evaluation in self.evaluations
            if evaluation.truth is TruthValue.UNKNOWN
        )

    def _effect_values(self, name: str) -> tuple[str, ...]:
        values: list[str] = []
        seen: set[str] = set()
        for hit in self.hits:
            for item in getattr(hit.effects, name):
                if item not in seen:
                    seen.add(item)
                    values.append(item)
        return tuple(values)

    @property
    def excluded_components(self) -> tuple[str, ...]:
        return self._effect_values("exclude_components")

    @property
    def excluded_architectures(self) -> tuple[str, ...]:
        return self._effect_values("exclude_architectures")

    @property
    def required_components(self) -> tuple[str, ...]:
        return self._effect_values("require_components")

    @property
    def required_capabilities(self) -> tuple[str, ...]:
        return self._effect_values("require_capabilities")

    @property
    def required_confirmations(self) -> tuple[str, ...]:
        return self._effect_values("require_confirmations")


# Guard: PolicyAction intentionally mirrors the constraint effect vocabulary;
# make sure the shared vocabulary stays type-compatible if rules.py evolves.
_EFFECT_VOCABULARY_REFERENCE = ConstraintAction
