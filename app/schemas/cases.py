"""Declarative contract for the standard enterprise case library.

The case library has two sides that are stored in separate JSON files:

* ``cases/definitions/<case_id>.json`` -- a :class:`CaseDefinition` holding one
  or more variants, each with a fresh, schema-valid ``CompanyProfile`` input.
* ``cases/expected/<case_id>.json`` -- a :class:`CaseExpected` holding, for the
  same variants, the hard assertions, the soft ranking preferences and the
  numeric tolerances that a future recommendation/report engine must satisfy.

Nothing in this module evaluates a case.  It only defines the machine-readable,
strictly validated structure that :mod:`app.services.case_loader` loads and
cross-checks against the upstream catalogs (T2 confirmation codes, T3 risk and
exclusion codes, T4 architecture/component/capability vocabulary and rule ids).

Semantics of the assertion fields (all are declarative; the future engine is
expected to evaluate them literally):

``allowed_statuses``
    Set of ``Recommendation.status`` values the engine may return.
``forbidden_architectures`` / ``forbidden_components``
    Must not appear in any generated (``status == "generated"``) tier.
``required_architecture_any_of``
    At least one generated tier must use one of the architectures in each
    inner group.
``required_capabilities``
    Every generated tier's architecture + selected add-ons must provide each
    capability.
``required_capability_any_of``
    At least one capability of each inner group must be provided by every
    generated tier.
``required_components``
    Every generated tier must include each component.
``required_rule_triggers``
    The rule must fire for this input (the rule id appears as the evidence
    channel's ``rule_id`` / rule reference).  ``evidence`` lists the channels in
    which the rule reference must be visible.
``forbidden_rule_ids``
    The rule must not fire for this input.
``required_confirmation_codes``
    Each code must appear in the recommendation's ``required_confirmations``.
``required_risk_codes``
    Each code must appear in the recommendation's ``risks``.
``required_exclusion_reason_codes``
    Each code must appear in the recommendation's ``excluded_options``.
``cost_unknown_required``
    At least one generated tier must carry a ``CostEstimate`` whose
    ``status == "unknown"`` (amounts stay ``value_status == "unknown"``).
``require_missing_information``
    ``recommendation.missing_information`` must be non-empty.
``require_unlock_conditions``
    Either ``recommendation.no_solution.unlock_conditions`` is non-empty or a
    generated tier present in ``partial`` status carries non-empty unlock
    conditions (future engine interpretation; here only the flag is declared).
``max_confidence``
    ``recommendation.confidence`` must be at or below this level
    (``low`` < ``medium`` < ``high``).
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Final, Literal

from pydantic import Field, StringConstraints, model_validator

from app.schemas.common import (
    ISSUE_CODE_PATTERN,
    Confidence,
    FiniteNumber,
    StrictBool,
    StrictModel,
    SourceVersions,
    UtcDatetime,
    VersionString,
    non_blank_text,
)
from app.schemas.architectures import (
    ArchitectureId,
    CapabilityId,
    ComponentId,
)
from app.schemas.company_profile import (
    CompanyProfile,
    PreferenceDimension,
)
from app.schemas.recommendation import (
    ExclusionReasonCode,
    RecommendationStatus,
    RiskCode,
    TierName,
)
from app.schemas.rules import RuleId, Semver

# ---------------------------------------------------------------------------
# Identifiers and the fixed case catalogue
# ---------------------------------------------------------------------------

CASE_ID_PATTERN = r"^case_[0-9]{2}_[a-z][a-z0-9_]{3,63}$"
VARIANT_ID_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"

CaseId = Annotated[str, StringConstraints(pattern=CASE_ID_PATTERN, max_length=80)]
VariantId = Annotated[str, StringConstraints(pattern=VARIANT_ID_PATTERN, max_length=64)]
IssueCode = Annotated[str, StringConstraints(pattern=ISSUE_CODE_PATTERN, max_length=128)]

DEFAULT_VARIANT_ID = "default"

CASE_IDS: Final[tuple[str, ...]] = (
    "case_01_low_risk_low_load_low_budget",
    "case_02_no_egress_no_gpu",
    "case_03_single_gpu_private",
    "case_04_scanned_documents",
    "case_05_department_acl",
    "case_06_high_concurrency_service",
    "case_07_realtime_business_tools",
    "case_08_high_risk_audit_human_review",
    "case_09_unknown_boundary_public_api",
    "case_10_hard_budget_or_missing_info",
)

CASE_VARIANT_IDS: Final[dict[str, tuple[str, ...]]] = {
    "case_01_low_risk_low_load_low_budget": (DEFAULT_VARIANT_ID,),
    "case_02_no_egress_no_gpu": (DEFAULT_VARIANT_ID,),
    "case_03_single_gpu_private": (DEFAULT_VARIANT_ID,),
    "case_04_scanned_documents": (DEFAULT_VARIANT_ID,),
    "case_05_department_acl": (DEFAULT_VARIANT_ID,),
    "case_06_high_concurrency_service": (DEFAULT_VARIANT_ID,),
    "case_07_realtime_business_tools": (DEFAULT_VARIANT_ID,),
    "case_08_high_risk_audit_human_review": (DEFAULT_VARIANT_ID,),
    "case_09_unknown_boundary_public_api": (DEFAULT_VARIANT_ID,),
    "case_10_hard_budget_or_missing_info": (
        "hard_budget_no_candidate",
        "severe_missing_information",
    ),
}


class CaseScenarioCode(str, Enum):
    """One code per acceptance scenario the standard library must cover."""

    LOW_RISK_LOW_LOAD_LOW_BUDGET = "low_risk_low_load_low_budget"
    NO_EGRESS_NO_GPU = "no_egress_no_gpu"
    SINGLE_GPU_PRIVATE = "single_gpu_private"
    SCANNED_DOCUMENTS = "scanned_documents"
    DEPARTMENT_ACL = "department_acl"
    HIGH_CONCURRENCY_SERVICE = "high_concurrency_service"
    REALTIME_BUSINESS_TOOLS = "realtime_business_tools"
    HIGH_RISK_AUDIT_HUMAN_REVIEW = "high_risk_audit_human_review"
    UNKNOWN_BOUNDARY_PUBLIC_API = "unknown_boundary_public_api"
    HARD_BUDGET_NO_CANDIDATE = "hard_budget_no_candidate"
    SEVERE_MISSING_INFORMATION = "severe_missing_information"


CASE_VARIANT_SCENARIOS: Final[dict[str, dict[str, CaseScenarioCode]]] = {
    "case_01_low_risk_low_load_low_budget": {
        DEFAULT_VARIANT_ID: CaseScenarioCode.LOW_RISK_LOW_LOAD_LOW_BUDGET,
    },
    "case_02_no_egress_no_gpu": {
        DEFAULT_VARIANT_ID: CaseScenarioCode.NO_EGRESS_NO_GPU,
    },
    "case_03_single_gpu_private": {
        DEFAULT_VARIANT_ID: CaseScenarioCode.SINGLE_GPU_PRIVATE,
    },
    "case_04_scanned_documents": {
        DEFAULT_VARIANT_ID: CaseScenarioCode.SCANNED_DOCUMENTS,
    },
    "case_05_department_acl": {
        DEFAULT_VARIANT_ID: CaseScenarioCode.DEPARTMENT_ACL,
    },
    "case_06_high_concurrency_service": {
        DEFAULT_VARIANT_ID: CaseScenarioCode.HIGH_CONCURRENCY_SERVICE,
    },
    "case_07_realtime_business_tools": {
        DEFAULT_VARIANT_ID: CaseScenarioCode.REALTIME_BUSINESS_TOOLS,
    },
    "case_08_high_risk_audit_human_review": {
        DEFAULT_VARIANT_ID: CaseScenarioCode.HIGH_RISK_AUDIT_HUMAN_REVIEW,
    },
    "case_09_unknown_boundary_public_api": {
        DEFAULT_VARIANT_ID: CaseScenarioCode.UNKNOWN_BOUNDARY_PUBLIC_API,
    },
    "case_10_hard_budget_or_missing_info": {
        "hard_budget_no_candidate": CaseScenarioCode.HARD_BUDGET_NO_CANDIDATE,
        "severe_missing_information": CaseScenarioCode.SEVERE_MISSING_INFORMATION,
    },
}

CASE_ID_MAX_LENGTH = 80
CASE_DESCRIPTION_MAX_LENGTH = 500
CASE_ASSUMPTION_MAX_LENGTH = 300


def _ensure_unique(values: list[object] | tuple[object, ...], field_name: str) -> None:
    seen: list[object] = []
    for value in values:
        if value in seen:
            raise ValueError(f"{field_name} must not contain duplicates: {value!r}")
        seen.append(value)


# ---------------------------------------------------------------------------
# Case definitions (inputs)
# ---------------------------------------------------------------------------


class CaseVariantDefinition(StrictModel):
    """One input variant of a standard case."""

    variant_id: VariantId
    scenario: CaseScenarioCode
    description: non_blank_text(CASE_DESCRIPTION_MAX_LENGTH)
    input: CompanyProfile


class CaseDefinition(StrictModel):
    """A case definition file: metadata envelope plus one or more input variants."""

    id: CaseId
    version: VersionString
    description: non_blank_text(CASE_DESCRIPTION_MAX_LENGTH)
    schema_version: Literal["1.0.0"]
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: list[non_blank_text(CASE_ASSUMPTION_MAX_LENGTH)] = Field(
        default_factory=list, max_length=20
    )
    confidence: Confidence
    variants: list[CaseVariantDefinition] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _validate_variants(self) -> "CaseDefinition":
        _ensure_unique([v.variant_id for v in self.variants], "variants.variant_id")
        return self


# ---------------------------------------------------------------------------
# Hard assertions
# ---------------------------------------------------------------------------


class RuleEvidenceChannel(str, Enum):
    """Where a fired rule reference must be observable in the Recommendation."""

    EXCLUDED_OPTIONS = "excluded_options"
    NO_SOLUTION_REASONS = "no_solution_reasons"
    RISK_RULE_REFS = "risk_rule_refs"


class RequiredRuleTrigger(StrictModel):
    """A rule that must fire for the input, plus the evidence channels it must show in.

    An empty ``evidence`` list means: the rule must fire, without pinning a
    single output channel (the future evaluator checks rule-trace evidence).
    """

    rule_id: RuleId
    rule_version: Semver
    evidence: list[RuleEvidenceChannel] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def _validate_evidence(self) -> "RequiredRuleTrigger":
        _ensure_unique(list(self.evidence), "evidence")
        return self


class HardAssertions(StrictModel):
    """Hard constraints: any violation is a case regression."""

    allowed_statuses: list[RecommendationStatus] = Field(min_length=1, max_length=4)
    forbidden_architectures: list[ArchitectureId] = Field(default_factory=list, max_length=4)
    forbidden_components: list[ComponentId] = Field(default_factory=list, max_length=16)
    required_architecture_any_of: list[list[ArchitectureId]] = Field(
        default_factory=list, max_length=4
    )
    required_capabilities: list[CapabilityId] = Field(default_factory=list, max_length=12)
    required_capability_any_of: list[list[CapabilityId]] = Field(default_factory=list, max_length=8)
    required_components: list[ComponentId] = Field(default_factory=list, max_length=16)
    required_rule_triggers: list[RequiredRuleTrigger] = Field(default_factory=list, max_length=20)
    forbidden_rule_ids: list[RuleId] = Field(default_factory=list, max_length=20)
    required_confirmation_codes: list[IssueCode] = Field(default_factory=list, max_length=20)
    required_risk_codes: list[RiskCode] = Field(default_factory=list, max_length=12)
    required_exclusion_reason_codes: list[ExclusionReasonCode] = Field(
        default_factory=list, max_length=11
    )
    cost_unknown_required: StrictBool = False
    require_missing_information: StrictBool = False
    require_unlock_conditions: StrictBool = False
    max_confidence: Confidence | None = None

    @model_validator(mode="after")
    def _validate_consistency(self) -> "HardAssertions":
        _ensure_unique(list(self.allowed_statuses), "allowed_statuses")
        for field_name in (
            "forbidden_architectures",
            "forbidden_components",
            "required_capabilities",
            "required_components",
            "forbidden_rule_ids",
            "required_confirmation_codes",
            "required_risk_codes",
            "required_exclusion_reason_codes",
        ):
            _ensure_unique(list(getattr(self, field_name)), field_name)

        for group in self.required_architecture_any_of:
            if not group:
                raise ValueError("required_architecture_any_of groups must be non-empty")
            _ensure_unique(list(group), "required_architecture_any_of[]")
        _ensure_unique(
            [tuple(group) for group in self.required_architecture_any_of],
            "required_architecture_any_of",
        )
        forbidden_architectures = set(self.forbidden_architectures)
        for group in self.required_architecture_any_of:
            if all(arch in forbidden_architectures for arch in group):
                raise ValueError(
                    "required_architecture_any_of group is unsatisfiable: "
                    "every architecture in it is forbidden"
                )

        for group in self.required_capability_any_of:
            if not group:
                raise ValueError("required_capability_any_of groups must be non-empty")
            _ensure_unique(list(group), "required_capability_any_of[]")
        _ensure_unique(
            [tuple(group) for group in self.required_capability_any_of],
            "required_capability_any_of",
        )

        trigger_ids = [trigger.rule_id for trigger in self.required_rule_triggers]
        _ensure_unique(trigger_ids, "required_rule_triggers.rule_id")
        conflicting = set(trigger_ids) & set(self.forbidden_rule_ids)
        if conflicting:
            raise ValueError(
                "a rule cannot be both required and forbidden: " + ", ".join(sorted(conflicting))
            )

        conflicting_components = set(self.required_components) & set(self.forbidden_components)
        if conflicting_components:
            raise ValueError(
                "a component cannot be both required and forbidden: "
                + ", ".join(sorted(c.value for c in conflicting_components))
            )
        return self


# ---------------------------------------------------------------------------
# Soft preferences and numeric tolerances
# ---------------------------------------------------------------------------


class DimensionWeight(StrictModel):
    """Preference weight of one ranking dimension (weights over the present dimensions sum to 1)."""

    dimension: PreferenceDimension
    weight: FiniteNumber

    @model_validator(mode="after")
    def _validate_weight(self) -> "DimensionWeight":
        if not 0.0 <= self.weight <= 1.0:
            raise ValueError("dimension weight must be within [0, 1]")
        return self


class SoftPreferences(StrictModel):
    """Soft ranking preferences: deviation is allowed only inside the numeric tolerance."""

    rationale: non_blank_text(CASE_DESCRIPTION_MAX_LENGTH)
    preferred_tier_order: list[TierName] = Field(default_factory=list, max_length=3)
    preferred_architecture_order: list[ArchitectureId] = Field(default_factory=list, max_length=4)
    dimension_weights: list[DimensionWeight] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def _validate_preferences(self) -> "SoftPreferences":
        if not (
            self.preferred_tier_order
            or self.preferred_architecture_order
            or self.dimension_weights
        ):
            raise ValueError(
                "soft_preferences must declare at least one of preferred_tier_order, "
                "preferred_architecture_order, dimension_weights"
            )
        _ensure_unique(list(self.preferred_tier_order), "preferred_tier_order")
        _ensure_unique(list(self.preferred_architecture_order), "preferred_architecture_order")
        dims = [weight.dimension for weight in self.dimension_weights]
        _ensure_unique(dims, "dimension_weights.dimension")
        if self.dimension_weights:
            total = sum(weight.weight for weight in self.dimension_weights)
            if abs(total - 1.0) > 1e-6:
                raise ValueError(
                    "dimension_weights weights must sum to 1.0 for the listed dimensions"
                )
            if len(self.dimension_weights) < 2:
                # A single weight of 1.0 is a valid degenerate declaration.
                pass
        return self


class ToleranceMetric(str, Enum):
    """Quantities a numeric tolerance can be declared for."""

    DIMENSION_WEIGHT_RATIO = "dimension_weight_ratio"
    WEIGHTED_SCORE_POINTS = "weighted_score_points"
    RANK_POSITION = "rank_position"
    COST_ONE_TIME_MAJOR_UNITS = "cost_one_time_major_units"
    COST_MONTHLY_MAJOR_UNITS = "cost_monthly_major_units"


class ToleranceUnit(str, Enum):
    RATIO = "ratio"
    SCORE_POINTS = "score_points"
    RANK_POSITIONS = "rank_positions"
    MAJOR_CURRENCY_UNITS = "major_currency_units"


TOLERANCE_METRIC_UNITS: Final[dict[ToleranceMetric, ToleranceUnit]] = {
    ToleranceMetric.DIMENSION_WEIGHT_RATIO: ToleranceUnit.RATIO,
    ToleranceMetric.WEIGHTED_SCORE_POINTS: ToleranceUnit.SCORE_POINTS,
    ToleranceMetric.RANK_POSITION: ToleranceUnit.RANK_POSITIONS,
    ToleranceMetric.COST_ONE_TIME_MAJOR_UNITS: ToleranceUnit.MAJOR_CURRENCY_UNITS,
    ToleranceMetric.COST_MONTHLY_MAJOR_UNITS: ToleranceUnit.MAJOR_CURRENCY_UNITS,
}

TOLERANCE_SEMANTICS = "abs_diff_le_max_absolute_or_relative_times_expected"


class NumericToleranceRule(StrictModel):
    """One tolerance rule.

    For an observed value ``x`` and an expected (reference) value ``e`` the
    deviation is allowed iff
    ``abs(x - e) <= max(absolute, relative * abs(e))``.
    ``relative`` is a dimensionless ratio in ``[0, 1]``; ``absolute`` is in the
    metric's declared ``unit``.  Both are finite and non-negative and at least
    one of them must be non-zero.
    """

    metric: ToleranceMetric
    unit: ToleranceUnit
    relative: FiniteNumber
    absolute: FiniteNumber

    @model_validator(mode="after")
    def _validate_rule(self) -> "NumericToleranceRule":
        if self.unit is not TOLERANCE_METRIC_UNITS[self.metric]:
            raise ValueError(
                f"unit {self.unit.value!r} is not valid for metric {self.metric.value!r} "
                f"(expected {TOLERANCE_METRIC_UNITS[self.metric].value!r})"
            )
        if not 0.0 <= self.relative <= 1.0:
            raise ValueError("relative tolerance must be within [0, 1]")
        if self.absolute < 0.0:
            raise ValueError("absolute tolerance must be non-negative")
        if self.relative == 0.0 and self.absolute == 0.0:
            raise ValueError("relative and absolute tolerance must not both be zero")
        return self


class NumericTolerance(StrictModel):
    """Numeric tolerances that bound allowed soft-preference drift.

    Always present, even when no soft ordering applies; ``rules`` is non-empty.
    """

    semantics: Literal["abs_diff_le_max_absolute_or_relative_times_expected"] = (
        TOLERANCE_SEMANTICS
    )
    rules: list[NumericToleranceRule] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def _validate_rules(self) -> "NumericTolerance":
        _ensure_unique([rule.metric for rule in self.rules], "rules.metric")
        return self


# ---------------------------------------------------------------------------
# Case expectations
# ---------------------------------------------------------------------------


class CaseVariantExpectation(StrictModel):
    """Expected behaviour for one variant (assertions only; never evaluated here)."""

    variant_id: VariantId
    description: non_blank_text(CASE_DESCRIPTION_MAX_LENGTH)
    hard_assertions: HardAssertions
    soft_preferences: SoftPreferences | None = None
    soft_preferences_absent_reason: non_blank_text(CASE_DESCRIPTION_MAX_LENGTH) | None = None
    numeric_tolerance: NumericTolerance

    @model_validator(mode="after")
    def _validate_soft(self) -> "CaseVariantExpectation":
        if self.soft_preferences is None and self.soft_preferences_absent_reason is None:
            raise ValueError(
                "soft_preferences_absent_reason is required when soft_preferences is null"
            )
        if self.soft_preferences is not None and self.soft_preferences_absent_reason is not None:
            raise ValueError(
                "soft_preferences_absent_reason must be null when soft_preferences is present"
            )
        return self


class CaseExpected(StrictModel):
    """A case expectation file: metadata envelope plus one expectation per variant."""

    id: CaseId
    version: VersionString
    description: non_blank_text(CASE_DESCRIPTION_MAX_LENGTH)
    schema_version: Literal["1.0.0"]
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: list[non_blank_text(CASE_ASSUMPTION_MAX_LENGTH)] = Field(
        default_factory=list, max_length=20
    )
    confidence: Confidence
    variants: list[CaseVariantExpectation] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _validate_variants(self) -> "CaseExpected":
        _ensure_unique([v.variant_id for v in self.variants], "variants.variant_id")
        return self


# ---------------------------------------------------------------------------
# Resolved bundle returned by the loader
# ---------------------------------------------------------------------------


class ResolvedCaseVariant(StrictModel):
    """One variant with definition input and expected assertions joined."""

    variant_id: VariantId
    scenario: CaseScenarioCode
    description: non_blank_text(CASE_DESCRIPTION_MAX_LENGTH)
    input: CompanyProfile
    hard_assertions: HardAssertions
    soft_preferences: SoftPreferences | None = None
    soft_preferences_absent_reason: non_blank_text(CASE_DESCRIPTION_MAX_LENGTH) | None = None
    numeric_tolerance: NumericTolerance


class CaseBundle(StrictModel):
    """A definition file and its expectation file joined and cross-validated."""

    case_id: CaseId
    definition: CaseDefinition
    expected: CaseExpected
    variants: list[ResolvedCaseVariant] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _validate_bundle(self) -> "CaseBundle":
        if self.case_id != self.definition.id or self.case_id != self.expected.id:
            raise ValueError("bundle case_id must equal definition.id and expected.id")
        if self.definition.version != self.expected.version:
            raise ValueError("definition.version and expected.version must match")
        definition_variants = [v.variant_id for v in self.definition.variants]
        expected_variants = [v.variant_id for v in self.expected.variants]
        if definition_variants != expected_variants:
            raise ValueError(
                "definition and expected variant ids must match in the same order"
            )
        if [v.variant_id for v in self.variants] != definition_variants:
            raise ValueError("resolved variants must match the definition variants")
        return self

    def variant(self, variant_id: str = DEFAULT_VARIANT_ID) -> ResolvedCaseVariant:
        """Return the resolved variant with ``variant_id`` (``"default"`` by default)."""

        for variant in self.variants:
            if variant.variant_id == variant_id:
                return variant
        raise KeyError(f"case {self.case_id!r} has no variant {variant_id!r}")


__all__ = [
    "CASE_ASSUMPTION_MAX_LENGTH",
    "CASE_DESCRIPTION_MAX_LENGTH",
    "CASE_ID_MAX_LENGTH",
    "CASE_ID_PATTERN",
    "CASE_IDS",
    "CASE_VARIANT_IDS",
    "CASE_VARIANT_SCENARIOS",
    "CaseBundle",
    "CaseDefinition",
    "CaseExpected",
    "CaseId",
    "CaseScenarioCode",
    "CaseVariantDefinition",
    "CaseVariantExpectation",
    "DEFAULT_VARIANT_ID",
    "DimensionWeight",
    "HardAssertions",
    "IssueCode",
    "NumericTolerance",
    "NumericToleranceRule",
    "RequiredRuleTrigger",
    "ResolvedCaseVariant",
    "RuleEvidenceChannel",
    "SoftPreferences",
    "TOLERANCE_METRIC_UNITS",
    "TOLERANCE_SEMANTICS",
    "ToleranceMetric",
    "ToleranceUnit",
    "VARIANT_ID_PATTERN",
    "VariantId",
]
