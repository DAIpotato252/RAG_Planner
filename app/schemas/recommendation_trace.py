"""Structured, deterministic trace schema for Phase 3 recommendations.

The trace is an internal, versioned, strict artifact that explains how a
:class:`~app.schemas.recommendation.Recommendation` was produced:

* every constraint/policy rule evaluation (true / false / unknown);
* every architecture candidate with component upgrades, capability closure and
  prerequisite checks;
* why each candidate was excluded (rule id + version + reason code);
* which tier rule and architecture preference produced each tier;
* how confirmation codes were mapped onto the existing T2 assessment codes.

The schema deliberately contains no timestamps other than those already present
on the recommendation itself, so identical inputs and catalog versions yield a
byte-identical trace.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.schemas.architectures import ArchitectureId, CapabilityId, ComponentId
from app.schemas.common import (
    ArtifactId,
    Confidence,
    FieldPath,
    Issue,
    RuleReference,
    StrictModel,
    TraceId,
    VersionString,
)
from app.schemas.policy_rules import MatchedInput, RuleEffects, TruthValue
from app.schemas.recommendation import (
    ExclusionReasonCode,
    ExcludedOption,
    RecommendationStatus,
    TierGenerationStatus,
    TierName,
)
from app.schemas.rules import PrecedenceLevel, TierObjective
from app.schemas.scoring import SoftScoreProfile

TRACE_SCHEMA_VERSION = "1.0.0"

TraceText = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=2000,
        pattern=r"^[^\r\n]*\S[^\r\n]*$",
    ),
]
ShortText = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=128,
        pattern=r"^[^\r\n]*\S[^\r\n]*$",
    ),
]
MediumText = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=500,
        pattern=r"^[^\r\n]*\S[^\r\n]*$",
    ),
]


class RuleEvaluationTrace(StrictModel):
    """One constraint/policy rule evaluation, including non-triggered ones."""

    rule_id: ArtifactId
    rule_version: VersionString
    rule_kind: ShortText
    category: ShortText
    priority: int
    truth: TruthValue
    triggered: bool
    matched_inputs: tuple[MatchedInput, ...] = ()
    reason: TraceText
    source: MediumText
    effects: RuleEffects | None = None

    @model_validator(mode="after")
    def _check_triggered(self) -> "RuleEvaluationTrace":
        if self.triggered and self.truth is not TruthValue.TRUE:
            raise ValueError("only a TRUE rule evaluation may be marked triggered")
        return self


class TierSelectionTrace(StrictModel):
    """A tier rule and its deterministic architecture selection outcome."""

    tier: TierName
    rule_id: ArtifactId
    rule_version: VersionString
    priority: int
    description: MediumText
    reason: TraceText
    optimize_order: tuple[TierObjective, ...]
    precedence: tuple[PrecedenceLevel, ...]
    is_default: bool
    fill_order: int = Field(ge=0)
    preference_order: tuple[ArchitectureId, ...]
    selected_template_id: ArchitectureId | None = None
    status: TierGenerationStatus
    selection_reason: TraceText
    skipped_template_ids: tuple[ArchitectureId, ...] = ()
    unlock_conditions: tuple[TraceText, ...] = ()


class QualityFloorTrace(StrictModel):
    """Quality-floor rule applied to every architecture candidate."""

    rule_id: ArtifactId
    rule_version: VersionString
    priority: int
    description: MediumText
    reason: TraceText
    mandatory_capabilities: tuple[CapabilityId, ...]
    on_violation: Literal["exclude_candidate"]
    precedence: tuple[PrecedenceLevel, ...]


class ComponentUpgradeTrace(StrictModel):
    """A template component promoted from optional/conditional to required."""

    template_id: ArchitectureId
    component_id: ComponentId
    capability: CapabilityId | None = None
    previous_requirement: Literal["optional", "conditional", "absent", "required"]
    new_requirement: Literal["required"] = "required"
    reason: TraceText
    rule_refs: tuple[RuleReference, ...] = ()


class CapabilityRequirementTrace(StrictModel):
    """How one required capability was satisfied (or not) by a template."""

    capability: CapabilityId
    provider_component: ComponentId | None = None
    satisfied: bool
    reason: TraceText
    rule_refs: tuple[RuleReference, ...] = ()


class PrerequisiteCheckTrace(StrictModel):
    """A prerequisite check performed for one architecture template."""

    check_id: ShortText
    passed: bool
    detail: TraceText
    rule_refs: tuple[RuleReference, ...] = ()


class CandidateViolationTrace(StrictModel):
    """One reason an architecture candidate is infeasible.

    ``rule_id``/``rule_version`` always point at a rule that exists in the
    loaded rule trees so downstream validators can verify traceability.
    ``template_constraint_id`` optionally records the template-level constraint
    (e.g. ``requires_local_gpu_for_generation``) that motivated the check.
    """

    rule_id: ArtifactId
    rule_version: VersionString
    rule_kind: Literal[
        "hard_constraint",
        "policy",
        "quality_floor",
        "architecture_prerequisite",
        "template_capability",
        "template_component",
    ]
    reason_code: ExclusionReasonCode
    message: TraceText
    field_paths: tuple[FieldPath, ...] = ()
    unlock_conditions: tuple[TraceText, ...] = ()
    template_constraint_id: ShortText | None = None


class CandidateTrace(StrictModel):
    """A concrete architecture candidate offered by one template."""

    template_id: ArchitectureId
    template_version: VersionString
    deployment_form: ShortText
    feasible: bool
    component_ids: tuple[ComponentId, ...]
    capabilities: tuple[CapabilityId, ...]
    required_capabilities: tuple[CapabilityId, ...]
    upgrades: tuple[ComponentUpgradeTrace, ...] = ()
    capability_requirements: tuple[CapabilityRequirementTrace, ...] = ()
    prerequisite_checks: tuple[PrerequisiteCheckTrace, ...] = ()
    violations: tuple[CandidateViolationTrace, ...] = ()
    notes: tuple[TraceText, ...] = ()

    @model_validator(mode="after")
    def _check_feasible(self) -> "CandidateTrace":
        if self.feasible and self.violations:
            raise ValueError("a feasible candidate must not carry violations")
        if not self.feasible and not self.violations:
            raise ValueError("an infeasible candidate must carry at least one violation")
        return self


class ConfirmationTrace(StrictModel):
    """Mapping from T2 confirmation codes to the rule(s) that requested them."""

    confirmation_code: ShortText
    domain_codes: tuple[ShortText, ...] = ()
    source: Literal["input_assessment", "rule_effect", "both"]
    rule_refs: tuple[RuleReference, ...] = ()
    field_paths: tuple[FieldPath, ...] = ()


class ExcludedCandidateTrace(StrictModel):
    """Trace-only view of one excluded option, mirroring ExcludedOption."""

    excluded_option: ExcludedOption
    template_constraint_id: ShortText | None = None


class RecommendationTrace(StrictModel):
    """Full deterministic trace for one recommendation run."""

    trace_version: Literal["1.0.0"] = TRACE_SCHEMA_VERSION
    trace_id: TraceId
    recommendation_id: ArtifactId
    input_snapshot_id: ArtifactId
    rule_set_id: ArtifactId
    rule_set_version: VersionString
    catalog_versions: dict[str, VersionString]
    architecture_versions: dict[str, VersionString]
    rule_versions: dict[str, VersionString]
    rule_evaluations: tuple[RuleEvaluationTrace, ...] = ()
    tier_rules: tuple[TierSelectionTrace, ...] = ()
    quality_floor: QualityFloorTrace
    candidates: tuple[CandidateTrace, ...] = ()
    confirmations: tuple[ConfirmationTrace, ...] = ()
    excluded_options: tuple[ExcludedOption, ...] = ()
    missing_information: tuple[Issue, ...] = ()
    final_status: RecommendationStatus
    confidence: Confidence
    notes: tuple[TraceText, ...] = ()
    soft_scores: tuple[SoftScoreProfile, ...] = ()

    @model_validator(mode="after")
    def _check_unique(self) -> "RecommendationTrace":
        template_ids = [candidate.template_id for candidate in self.candidates]
        if len(set(template_ids)) != len(template_ids):
            raise ValueError("candidate template ids must be unique in trace")
        tiers = [rule.tier for rule in self.tier_rules]
        if len(set(tiers)) != len(tiers):
            raise ValueError("tier rules must be unique per tier in trace")
        codes = [entry.confirmation_code for entry in self.confirmations]
        if len(set(codes)) != len(codes):
            raise ValueError("confirmation codes must be unique in trace")
        score_keys = [
            (item.subject_type, item.subject_id) for item in self.soft_scores
        ]
        if len(set(score_keys)) != len(score_keys):
            raise ValueError("soft_scores must not repeat subject_type + subject_id")
        return self


__all__ = [
    "TRACE_SCHEMA_VERSION",
    "CapabilityRequirementTrace",
    "CandidateTrace",
    "CandidateViolationTrace",
    "ComponentUpgradeTrace",
    "ConfirmationTrace",
    "ExcludedCandidateTrace",
    "PrerequisiteCheckTrace",
    "QualityFloorTrace",
    "RecommendationTrace",
    "RuleEvaluationTrace",
    "TierSelectionTrace",
]
