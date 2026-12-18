"""Recommendation output contract (T3).

This module defines *structure only*.  It does not rank candidates, evaluate
rules, estimate costs or select tiers: it pins down the vocabulary, status
invariants and traceability that a future recommendation engine must obey.

Key invariants enforced by Pydantic validators (JSON Schema only carries the
structural subset):

* ``status=recommended`` -> all three tiers generated; ``partial`` -> 1-2
  generated; ``no_suitable_solution`` / ``blocked_by_hard_conflict`` -> 0.
* The tier list always contains exactly ``economic``, ``balanced`` and
  ``high_quality`` once each.
* A generated tier carries a complete solution; a non-generated tier carries a
  non-empty reason and non-empty unlock conditions.
* Two generated tiers may not contain the same canonical solution payload.
* Generated solutions passed the same minimum quality gate; their cost
  estimates share one price snapshot and one currency, and cost estimates
  never turn an unknown cost into zero or an invented number.
* ``no_solution`` is required exactly for no-solution / hard-conflict-blocked
  recommendations; ``blocked_by_hard_conflict`` lists the blocking input
  conflict codes.
* Every exclusion and risk is traceable: exclusions carry ``rule_id`` +
  ``rule_version``; risks use the stable ``RiskCode`` vocabulary.
"""

from __future__ import annotations

import json
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.schemas.common import (
    ArtifactId,
    Confidence,
    CurrencySpec,
    FieldPath,
    FiniteNumber,
    FormulaReference,
    ISSUE_CODE_PATTERN,
    Issue,
    IssueSeverity,
    JsonObject,
    MoneyRange,
    Quantity,
    RuleReference,
    SourceVersions,
    StrictBool,
    StrictInt,
    StrictModel,
    TraceId,
    UtcDatetime,
    ValueStatus,
    VersionString,
    canonical_json_digest,
    ensure_finite_json_value,
    ensure_unique,
    non_blank_text,
)
from app.schemas.scoring import SoftScoreProfile
from app.schemas.benchmark_provenance import BenchmarkProvenance

__all__ = [
    "ComponentType",
    "CostCategory",
    "CostEstimate",
    "CostItem",
    "CostPeriodEstimate",
    "CostStatus",
    "CostUnitTaskBasis",
    "ExchangeRateReference",
    "ExchangeRateValue",
    "ExcludedCandidate",
    "ExcludedOption",
    "ExclusionReasonCode",
    "GeneratedSolution",
    "NoSolution",
    "NoSolutionReason",
    "QualityGateReference",
    "QualityGateVerdict",
    "RECOMMENDATION_SCHEMA_ID",
    "Recommendation",
    "RecommendationReferences",
    "RecommendationStatus",
    "ResourceRequirement",
    "ResourceType",
    "Risk",
    "RiskCode",
    "SolutionComponent",
    "TierGenerationStatus",
    "TierName",
    "TierResult",
    "TaxInclusion",
    "export_recommendation_schema",
]

RECOMMENDATION_SCHEMA_ID = (
    "https://rag-planner.local/contracts/recommendation.schema.json"
)


# ---------------------------------------------------------------------------
# Enumerations (stable codes; unknown values are rejected)
# ---------------------------------------------------------------------------
class RecommendationStatus(str, Enum):
    RECOMMENDED = "recommended"
    PARTIAL = "partial"
    NO_SUITABLE_SOLUTION = "no_suitable_solution"
    BLOCKED_BY_HARD_CONFLICT = "blocked_by_hard_conflict"


class TierName(str, Enum):
    ECONOMIC = "economic"
    BALANCED = "balanced"
    HIGH_QUALITY = "high_quality"


ALL_TIER_NAMES = frozenset(TierName)


class TierGenerationStatus(str, Enum):
    GENERATED = "generated"
    NOT_GENERATED = "not_generated"


class ExclusionReasonCode(str, Enum):
    """Stable reasons for excluding a candidate from every tier/any tier."""

    FORBIDDEN_EGRESS = "forbidden_egress"
    EXTERNAL_SERVICE_NOT_ALLOWED = "external_service_not_allowed"
    GPU_UNAVAILABLE = "gpu_unavailable"
    BUDGET_EXCEEDED = "budget_exceeded"
    ACL_PREFILTER_MISSING = "acl_prefilter_missing"
    REALTIME_TOOL_MISSING = "realtime_tool_missing"
    HIGH_RISK_SAFEGUARD_MISSING = "high_risk_safeguard_missing"
    DATA_BOUNDARY_UNKNOWN = "data_boundary_unknown"
    INSUFFICIENT_INFORMATION = "insufficient_information"
    QUALITY_GATE_NOT_MET = "quality_gate_not_met"
    OTHER = "other"


class RiskCode(str, Enum):
    """Stable risk vocabulary used by recommendations and reports."""

    OCR_QUALITY = "ocr_quality"
    DATA_BOUNDARY_UNKNOWN = "data_boundary_unknown"
    BUDGET_UNKNOWN = "budget_unknown"
    PRICE_UNKNOWN = "price_unknown"
    CAPACITY_UNKNOWN = "capacity_unknown"
    PERMISSION_ENFORCEMENT = "permission_enforcement"
    REALTIME_DEPENDENCY = "realtime_dependency"
    HUMAN_REVIEW_REQUIRED = "human_review_required"
    AUDIT_REQUIRED = "audit_required"
    LOW_CONFIDENCE = "low_confidence"
    MISSING_INFORMATION = "missing_information"
    OTHER = "other"


class CostStatus(str, Enum):
    UNKNOWN = "unknown"
    ESTIMATED = "estimated"
    MEASURED = "measured"


class CostCategory(str, Enum):
    """Cost categories from plan section 5.7 (explicitly included / excluded)."""

    DOCUMENT_INGESTION = "document_ingestion"
    INCREMENTAL_UPDATE = "incremental_update"
    VECTOR_INDEX_STORAGE = "vector_index_storage"
    RETRIEVAL_RERANK_COMPUTE = "retrieval_rerank_compute"
    GENERATION_INFERENCE = "generation_inference"
    SERVER_DEPRECIATION = "server_depreciation"
    POWER_AND_HOSTING = "power_and_hosting"
    NETWORK = "network"
    MONITORING_AND_EVALUATION = "monitoring_and_evaluation"
    MANUAL_REVIEW = "manual_review"
    OTHER = "other"


class ComponentType(str, Enum):
    GENERATION_MODEL = "generation_model"
    EMBEDDING_MODEL = "embedding_model"
    RERANKER_MODEL = "reranker_model"
    VECTOR_STORE = "vector_store"
    RETRIEVAL = "retrieval"
    ACL_PREFILTER = "acl_prefilter"
    AUDIT = "audit"
    HUMAN_REVIEW = "human_review"
    CITATION = "citation"
    BUSINESS_TOOL = "business_tool"
    OCR = "ocr"
    ORCHESTRATION = "orchestration"
    INFRASTRUCTURE = "infrastructure"
    SECURITY_LAYER = "security_layer"
    OTHER = "other"


class ResourceType(str, Enum):
    CPU = "cpu"
    MEMORY = "memory"
    GPU = "gpu"
    GPU_MEMORY = "gpu_memory"
    STORAGE = "storage"
    NETWORK = "network"
    OTHER = "other"


class QualityGateVerdict(str, Enum):
    PASSED = "passed"


class CandidateType(str, Enum):
    ARCHITECTURE_TEMPLATE = "architecture_template"
    COMPONENT = "component"
    MODEL = "model"
    HARDWARE = "hardware"
    DEPLOYMENT_OPTION = "deployment_option"
    OTHER = "other"


IssueCode = Annotated[
    str, StringConstraints(pattern=ISSUE_CODE_PATTERN, min_length=1, max_length=128)
]


# ---------------------------------------------------------------------------
# Traceability
# ---------------------------------------------------------------------------
class RecommendationReferences(StrictModel):
    """Snapshot/version references the recommendation was derived from."""

    input_trace_id: TraceId
    input_snapshot_id: ArtifactId
    rule_snapshot_id: ArtifactId
    catalog_snapshot_id: ArtifactId
    calculation_snapshot_id: ArtifactId
    rule_set_id: ArtifactId
    rule_set_version: VersionString


# ---------------------------------------------------------------------------
# Cost estimate
# ---------------------------------------------------------------------------
class CostPeriodEstimate(StrictModel):
    """One independent cost period.  Unknown stays unknown (null bounds)."""

    period: Literal["one_time", "monthly"]
    amount: MoneyRange


class TaxInclusion(str, Enum):
    """Whether an amount includes tax, excludes tax, or the basis is unknown."""

    INCLUDED = "included"
    EXCLUDED = "excluded"
    UNKNOWN = "unknown"


class ExchangeRateValue(StrictModel):
    """A positive exchange rate, or explicitly unknown (``rate=null``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value_status: ValueStatus
    rate: Annotated[FiniteNumber, Field(gt=0)] | None = None
    unit: Literal["quote_per_base"] = "quote_per_base"

    @model_validator(mode="after")
    def _check_rate(self) -> "ExchangeRateValue":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.rate is not None:
                raise ValueError("value_status=unknown requires rate=null")
        elif self.rate is None:
            raise ValueError("value_status=known requires a positive rate")
        return self


class ExchangeRateReference(StrictModel):
    """Versioned exchange-rate reference used to convert between currencies."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    exchange_rate_id: ArtifactId
    base_currency: CurrencySpec
    quote_currency: CurrencySpec
    rate: ExchangeRateValue
    effective_date: non_blank_text(32) | None = None
    source: non_blank_text(500) | None = None


class CostItem(StrictModel):
    """One traceable cost line item; unknown amounts keep null bounds."""

    item_id: ArtifactId
    category: CostCategory
    label: non_blank_text(200)
    amount: MoneyRange
    basis: non_blank_text(500)
    assumptions: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)
    sources: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)
    confidence: Confidence
    catalog_item_id: ArtifactId | None = None
    formula_ref: FormulaReference | None = None


class CostUnitTaskBasis(StrictModel):
    """Definition and denominator for a per-successful-task unit cost."""

    definition: non_blank_text(300)
    successful_tasks_per_month: Quantity
    assumptions: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)
    sources: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _check_quantity(self) -> "CostUnitTaskBasis":
        quantity = self.successful_tasks_per_month
        if quantity.unit != "successful_tasks_per_month":
            raise ValueError(
                "successful_tasks_per_month.unit must be 'successful_tasks_per_month'"
            )
        if (
            quantity.value_status is ValueStatus.KNOWN
            and (quantity.value is None or quantity.value <= 0)
        ):
            raise ValueError("successful_tasks_per_month must be positive when known")
        return self


# Imported after ExchangeRateReference/CostItem are defined: costing.py defines
# the budget contracts before importing ExchangeRateReference, breaking the
# costing <-> recommendation import cycle.
from app.schemas.costing import BudgetAssessment, BudgetStatus, CostQuantity  # noqa: E402


class CostEstimate(StrictModel):
    """Traceable cost range for a generated solution.

    ``status=unknown`` forces both periods to ``value_status=unknown`` with
    null bounds; ``estimated`` / ``measured`` require at least one known
    period.  There is deliberately no ``total`` field: an unknown cost can
    never be summed into a fabricated number.
    """

    status: CostStatus
    currency: CurrencySpec
    one_time: CostPeriodEstimate
    monthly: CostPeriodEstimate
    price_snapshot_id: ArtifactId
    formula_id: ArtifactId
    formula_version: VersionString
    region: non_blank_text(100)
    tax_basis: non_blank_text(200)
    includes_operations: StrictBool
    includes_monitoring: StrictBool
    includes_manual_review: StrictBool
    included_categories: list[CostCategory]
    excluded_categories: list[CostCategory]
    confidence: Confidence
    assumptions: list[non_blank_text(500)] = Field(max_length=50)
    notes: list[non_blank_text(500)] = Field(max_length=50)
    tax_inclusion: TaxInclusion | None = None
    cost_snapshot_id: ArtifactId | None = None
    exchange_rate: ExchangeRateReference | None = None
    cost_items: list[CostItem] | None = Field(default=None, max_length=200)
    annual: MoneyRange | None = None
    unit_task: MoneyRange | None = None
    unit_task_basis: CostUnitTaskBasis | None = None
    unit_request: MoneyRange | None = None
    unit_request_basis: CostQuantity | None = None
    budget_assessments: list[BudgetAssessment] = Field(
        default_factory=list, max_length=20
    )

    @field_validator("included_categories", "excluded_categories")
    @classmethod
    def _unique_categories(cls, value: list[CostCategory]) -> list[CostCategory]:
        ensure_unique(value)
        return value

    @model_validator(mode="after")
    def _check_cost(self) -> "CostEstimate":
        if self.one_time.period != "one_time":
            raise ValueError("one_time.period must be 'one_time'")
        if self.monthly.period != "monthly":
            raise ValueError("monthly.period must be 'monthly'")
        if self.one_time.amount.currency != self.currency:
            raise ValueError("one_time.amount.currency must equal cost currency")
        if self.monthly.amount.currency != self.currency:
            raise ValueError("monthly.amount.currency must equal cost currency")
        overlap = set(self.included_categories) & set(self.excluded_categories)
        if overlap:
            raise ValueError("a cost category cannot be both included and excluded")
        periods = (self.one_time.amount, self.monthly.amount)
        if self.status is CostStatus.UNKNOWN:
            if any(p.value_status is not ValueStatus.UNKNOWN for p in periods):
                raise ValueError(
                    "status=unknown requires both one_time and monthly amounts to be unknown"
                )
        else:
            if all(p.value_status is ValueStatus.UNKNOWN for p in periods):
                raise ValueError(
                    "status=estimated|measured requires at least one known cost period"
                )
        if self.cost_items is not None:
            ensure_unique([item.item_id for item in self.cost_items])
        extended_amounts: list[tuple[str, MoneyRange]] = []
        if self.annual is not None:
            extended_amounts.append(("annual", self.annual))
        if self.unit_task is not None:
            extended_amounts.append(("unit_task", self.unit_task))
        if self.unit_request is not None:
            extended_amounts.append(("unit_request", self.unit_request))
        if self.cost_items is not None:
            extended_amounts.extend(
                (f"cost_items[{index}].amount", item.amount)
                for index, item in enumerate(self.cost_items)
            )
        for name, amount in extended_amounts:
            if amount.currency != self.currency:
                raise ValueError(f"{name}.currency must equal cost currency")
            if (
                self.status is CostStatus.UNKNOWN
                and amount.value_status is not ValueStatus.UNKNOWN
            ):
                raise ValueError(
                    f"status=unknown requires {name} to be value_status=unknown"
                )
        if self.unit_task is not None:
            if self.unit_task_basis is None:
                raise ValueError("unit_task requires unit_task_basis")
            if (
                self.unit_task_basis.successful_tasks_per_month.value_status
                is ValueStatus.UNKNOWN
                and self.unit_task.value_status is ValueStatus.KNOWN
            ):
                raise ValueError(
                    "a known unit_task requires a known successful_tasks_per_month"
                )
        if self.unit_request is not None:
            if self.unit_request.value_status is ValueStatus.KNOWN:
                basis = self.unit_request_basis
                if basis is None:
                    raise ValueError("a known unit_request requires unit_request_basis")
                if basis.value_status is ValueStatus.UNKNOWN:
                    raise ValueError(
                        "a known unit_request requires a known unit_request_basis"
                    )
                if basis.lower is None or basis.lower <= 0:
                    raise ValueError(
                        "a known unit_request requires unit_request_basis with a "
                        "positive lower bound"
                    )
                if basis.upper is None or basis.upper <= 0:
                    raise ValueError(
                        "a known unit_request requires unit_request_basis with a "
                        "positive upper bound"
                    )
        for index, assessment in enumerate(self.budget_assessments):
            if assessment.budget.currency != self.currency:
                raise ValueError(
                    f"budget_assessments[{index}].budget.currency must equal cost currency"
                )
            if assessment.cost.currency != self.currency:
                raise ValueError(
                    f"budget_assessments[{index}].cost.currency must equal cost currency"
                )
            if assessment.status is BudgetStatus.WITHIN:
                if not assessment.satisfied:
                    raise ValueError(
                        f"budget_assessments[{index}] status=within requires satisfied=True"
                    )
            elif assessment.satisfied:
                raise ValueError(
                    f"budget_assessments[{index}] satisfied=True is only allowed when status=within"
                )
            if assessment.overspend_risk == assessment.satisfied:
                raise ValueError(
                    f"budget_assessments[{index}].overspend_risk must be the negation "
                    "of satisfied (soft/hard budget overspend risk is retained)"
                )
        return self

    @property
    def is_unknown(self) -> bool:
        return self.status is CostStatus.UNKNOWN


# ---------------------------------------------------------------------------
# Risks / exclusions
# ---------------------------------------------------------------------------
class Risk(StrictModel):
    """Stable-code risk with description, impact, severity and mitigation."""

    risk_code: RiskCode
    summary: non_blank_text(300)
    description: non_blank_text(1000)
    impact: non_blank_text(500)
    severity: IssueSeverity
    mitigation: non_blank_text(500)
    field_paths: list[FieldPath] = Field(default_factory=list, max_length=50)
    rule_refs: list[RuleReference] = Field(default_factory=list, max_length=50)
    tier_scope: list[TierName] = Field(default_factory=list, max_length=3)

    @field_validator("field_paths")
    @classmethod
    def _unique_paths(cls, value: list[str]) -> list[str]:
        ensure_unique(value)
        return value

    @field_validator("rule_refs")
    @classmethod
    def _unique_rule_refs(cls, value: list[RuleReference]) -> list[RuleReference]:
        keys = [(ref.rule_id, ref.rule_version) for ref in value]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate rule references are not allowed")
        return value

    @field_validator("tier_scope")
    @classmethod
    def _unique_tier_scope(cls, value: list[TierName]) -> list[TierName]:
        ensure_unique(value)
        return value


class ExcludedCandidate(StrictModel):
    candidate_id: ArtifactId
    candidate_name: non_blank_text(200)
    candidate_type: CandidateType


class ExcludedOption(StrictModel):
    """A candidate deliberately not recommended, traceable to rule id+version."""

    candidate: ExcludedCandidate
    reason_code: ExclusionReasonCode
    message: non_blank_text(1000)
    rule_id: ArtifactId
    rule_version: VersionString
    field_paths: list[FieldPath] = Field(default_factory=list, max_length=50)
    tier_scope: list[TierName] = Field(default_factory=list, max_length=3)

    @field_validator("field_paths")
    @classmethod
    def _unique_paths(cls, value: list[str]) -> list[str]:
        ensure_unique(value)
        return value

    @field_validator("tier_scope")
    @classmethod
    def _unique_tier_scope(cls, value: list[TierName]) -> list[TierName]:
        ensure_unique(value)
        return value


# ---------------------------------------------------------------------------
# Generated solution
# ---------------------------------------------------------------------------
class SolutionComponent(StrictModel):
    component_id: ArtifactId
    component_name: non_blank_text(200)
    component_type: ComponentType
    role: non_blank_text(500)
    configuration: JsonObject
    quantity: StrictInt | None = None

    @field_validator("configuration")
    @classmethod
    def _finite_configuration(cls, value: JsonObject) -> JsonObject:
        ensure_finite_json_value(value)
        return value

    @field_validator("quantity")
    @classmethod
    def _positive_quantity(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError("quantity must be at least 1 when provided")
        return value


class ResourceRequirement(StrictModel):
    """Resource requirement of a solution; unknown values keep value_status=unknown."""

    resource_type: ResourceType
    description: non_blank_text(300)
    value_status: ValueStatus
    value: FiniteNumber | None = None
    unit: non_blank_text(32)
    basis: non_blank_text(500)

    @model_validator(mode="after")
    def _check_value(self) -> "ResourceRequirement":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.value is not None:
                raise ValueError("an unknown resource requirement must have value=null")
        else:
            if self.value is None:
                raise ValueError("a known resource requirement requires a value")
            if self.value < 0:
                raise ValueError("resource value must not be negative")
        return self


class QualityGateReference(StrictModel):
    """Minimum quality gate that a generated solution must have passed."""

    gate_id: ArtifactId
    gate_version: VersionString
    verdict: QualityGateVerdict


class GeneratedSolution(StrictModel):
    architecture_template_id: ArtifactId
    architecture_template_version: VersionString
    summary: non_blank_text(1000)
    components: list[SolutionComponent] = Field(min_length=1, max_length=100)
    resource_requirements: list[ResourceRequirement] = Field(max_length=100)
    cost_estimate: CostEstimate
    rationale: list[non_blank_text(1000)] = Field(min_length=1, max_length=30)
    confidence: Confidence
    risks: list[Risk] = Field(max_length=100)
    assumptions: list[non_blank_text(500)] = Field(max_length=50)
    quality_gate: QualityGateReference

    @field_validator("components")
    @classmethod
    def _unique_component_ids(
        cls, value: list[SolutionComponent]
    ) -> list[SolutionComponent]:
        ids = [component.component_id for component in value]
        if len(ids) != len(set(ids)):
            raise ValueError("component_id values must be unique inside a solution")
        return value


# ---------------------------------------------------------------------------
# Tiers and no-solution structures
# ---------------------------------------------------------------------------
class TierResult(StrictModel):
    tier: TierName
    status: TierGenerationStatus
    solution: GeneratedSolution | None = None
    not_generated_reason: non_blank_text(1000) | None = None
    unlock_conditions: list[non_blank_text(1000)] = Field(
        default_factory=list, max_length=30
    )

    @model_validator(mode="after")
    def _check_generation(self) -> "TierResult":
        if self.status is TierGenerationStatus.GENERATED:
            if self.solution is None:
                raise ValueError("a generated tier requires solution")
            if self.not_generated_reason is not None:
                raise ValueError(
                    "not_generated_reason must be null when a tier is generated"
                )
            if self.unlock_conditions:
                raise ValueError(
                    "unlock_conditions must be empty when a tier is generated"
                )
        else:
            if self.solution is not None:
                raise ValueError("a not_generated tier must not carry a solution")
            if self.not_generated_reason is None:
                raise ValueError("a not_generated tier requires not_generated_reason")
            if not self.unlock_conditions:
                raise ValueError(
                    "a not_generated tier requires at least one unlock condition"
                )
        return self


class NoSolutionReason(StrictModel):
    reason_code: ExclusionReasonCode
    message: non_blank_text(1000)
    rule: RuleReference | None = None


class NoSolution(StrictModel):
    """Why no suitable solution exists / why a hard conflict blocks output."""

    summary: non_blank_text(2000)
    reasons: list[NoSolutionReason] = Field(min_length=1, max_length=100)
    unmet_conditions: list[non_blank_text(1000)] = Field(min_length=1, max_length=100)
    unlock_conditions: list[non_blank_text(1000)] = Field(min_length=1, max_length=100)
    missing_information: list[Issue] = Field(max_length=100)
    blocking_conflict_codes: Annotated[
        list[IssueCode], Field(max_length=50), AfterValidator(ensure_unique)
    ] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Recommendation root
# ---------------------------------------------------------------------------
class Recommendation(StrictModel):
    id: ArtifactId
    schema_version: Literal["1.0.0"]
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: list[non_blank_text(500)] = Field(max_length=50)
    confidence: Confidence
    trace_id: TraceId
    references: RecommendationReferences
    status: RecommendationStatus
    tiers: list[TierResult] = Field(min_length=3, max_length=3)
    excluded_options: list[ExcludedOption] = Field(max_length=200)
    risks: list[Risk] = Field(max_length=200)
    required_confirmations: list[Issue] = Field(max_length=100)
    missing_information: list[Issue] = Field(max_length=100)
    warnings: list[Issue] = Field(max_length=100)
    no_solution: NoSolution | None = None
    soft_scores: list[SoftScoreProfile] = Field(default_factory=list, max_length=100)
    provenance: BenchmarkProvenance | None = None

    @model_validator(mode="after")
    def _check_consistency(self) -> "Recommendation":
        if self.references.input_trace_id != self.trace_id:
            raise ValueError("references.input_trace_id must equal trace_id")
        score_keys = [(item.subject_type, item.subject_id) for item in self.soft_scores]
        if len(score_keys) != len(set(score_keys)):
            raise ValueError("soft_scores must not repeat subject_type + subject_id")

        tier_names = [tier.tier for tier in self.tiers]
        # Plan 5.5.1 fixes the set of three tiers, not their array order:
        # consumers must match by tier name, and docs must not claim an order.
        if len(tier_names) != 3 or set(tier_names) != ALL_TIER_NAMES:
            raise ValueError(
                "tiers must contain economic, balanced and high_quality exactly once each"
            )

        generated = [
            tier for tier in self.tiers if tier.status is TierGenerationStatus.GENERATED
        ]
        generated_count = len(generated)
        expected_counts = {
            RecommendationStatus.RECOMMENDED: {3},
            RecommendationStatus.PARTIAL: {1, 2},
            RecommendationStatus.NO_SUITABLE_SOLUTION: {0},
            RecommendationStatus.BLOCKED_BY_HARD_CONFLICT: {0},
        }
        if generated_count not in expected_counts[self.status]:
            raise ValueError(
                f"status={self.status.value} is inconsistent with "
                f"{generated_count} generated tier(s)"
            )

        requires_no_solution = self.status in {
            RecommendationStatus.NO_SUITABLE_SOLUTION,
            RecommendationStatus.BLOCKED_BY_HARD_CONFLICT,
        }
        if requires_no_solution and self.no_solution is None:
            raise ValueError(f"status={self.status.value} requires no_solution")
        if not requires_no_solution and self.no_solution is not None:
            raise ValueError(
                f"no_solution must be null or absent for status={self.status.value}"
            )
        if self.no_solution is not None:
            if (
                self.status is RecommendationStatus.BLOCKED_BY_HARD_CONFLICT
                and not self.no_solution.blocking_conflict_codes
            ):
                raise ValueError(
                    "blocked_by_hard_conflict requires non-empty "
                    "no_solution.blocking_conflict_codes"
                )
            if (
                self.status is not RecommendationStatus.BLOCKED_BY_HARD_CONFLICT
                and self.no_solution.blocking_conflict_codes
            ):
                raise ValueError(
                    "blocking_conflict_codes must be empty unless "
                    "status=blocked_by_hard_conflict"
                )

        # Duplicate generated payloads (ignoring the tier label) fill several
        # tiers with the same solution under different names.
        seen_solutions: dict[str, str] = {}
        for tier in generated:
            assert tier.solution is not None  # guaranteed by TierResult
            signature = canonical_json_digest(tier.solution.model_dump(mode="json"))
            if signature in seen_solutions:
                raise ValueError(
                    "generated tiers must not repeat the same solution payload "
                    f"({seen_solutions[signature]} and {tier.tier.value})"
                )
            seen_solutions[signature] = tier.tier.value

        solutions = [tier.solution for tier in generated if tier.solution is not None]
        if solutions:
            # All tiers come from the same price snapshot and use one currency.
            price_snapshots = {s.cost_estimate.price_snapshot_id for s in solutions}
            if len(price_snapshots) != 1:
                raise ValueError(
                    "all generated tiers must share the same cost price_snapshot_id"
                )
            currencies = {
                (s.cost_estimate.currency.code, s.cost_estimate.currency.other_text)
                for s in solutions
            }
            if len(currencies) != 1:
                raise ValueError("all generated tiers must share the same cost currency")
            # All tiers passed the same minimum quality gate version.
            gates = {
                (s.quality_gate.gate_id, s.quality_gate.gate_version)
                for s in solutions
            }
            if len(gates) != 1:
                raise ValueError(
                    "all generated tiers must reference the same quality gate id and version"
                )
        return self


# ---------------------------------------------------------------------------
# Schema export (single source of truth)
# ---------------------------------------------------------------------------
RECOMMENDATION_SEMANTICS: dict[str, Any] = {
    "status": {
        "recommended": "all three tiers generated",
        "partial": "1-2 tiers generated; each missing tier explains why and how to unlock it",
        "no_suitable_solution": "0 tiers generated; no_solution is required and explicit",
        "blocked_by_hard_conflict": (
            "0 tiers generated; no_solution is required and blocking_conflict_codes "
            "lists the hard-conflict codes from the input assessment"
        ),
    },
    "tiers": (
        "Always exactly economic, balanced and high_quality, each once. The order of the "
        "three entries is not significant; consumers must match by tier name. A generated "
        "tier carries a complete solution; a not_generated tier carries "
        "not_generated_reason and non-empty unlock_conditions. Generated solutions must "
        "not repeat the same canonical payload across tiers."
    ),
    "quality_gate": (
        "Every generated solution references the minimum quality gate id/version and "
        "verdict=passed; all generated tiers share the same gate id and version."
    ),
    "cost": (
        "one_time and monthly are independent. status=unknown requires both periods to "
        "be value_status=unknown with null lower/upper (never 0); estimated/measured "
        "require at least one known period with finite non-negative ordered bounds in "
        "the major currency unit and the same currency across tiers. There is no total "
        "field, so an unknown cost cannot be summed into a fabricated amount. Every cost "
        "carries price_snapshot_id, formula id/version, region, tax basis, inclusion "
        "flags/categories, confidence and assumptions. Stage-6 additive fields "
        "(cost_items, annual, unit_task, unit_task_basis, exchange_rate, "
        "cost_snapshot_id, tax_inclusion) are optional; when status=unknown every "
        "provided annual/unit_task/cost item amount must also be value_status=unknown, "
        "all amounts share the cost currency, a unit_task requires unit_task_basis with "
        "a positive known successful_tasks_per_month, and a known unit_task cannot rest "
        "on an unknown denominator. There is still no total field."
    ),
    "exclusion": (
        "Excluded options carry candidate id/name/type, reason_code, message and the "
        "rule_id + rule_version that caused the exclusion."
    ),
    "risk": (
        "Risks use the stable risk_code vocabulary (plus summary/description/impact/"
        "severity/mitigation) so downstream reports and cases can assert on codes."
    ),
    "unknown": (
        "Unknown stays unknown. A cost with status=unknown has null amounts; it is never "
        "rendered as zero. Unknown data boundaries remain confirmations, never silent "
        "permission."
    ),
}


def export_recommendation_schema() -> dict[str, Any]:
    """Build the Recommendation JSON Schema (Draft 2020-12) from runtime models."""
    schema = Recommendation.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = RECOMMENDATION_SCHEMA_ID
    schema["title"] = "Recommendation"
    schema["description"] = (
        "RAG Planner recommendation output contract. Generated from the runtime "
        "Pydantic models in app/schemas/recommendation.py; do not edit by hand."
    )
    schema["x-schema-version"] = "1.0.0"
    schema["x-reason-codes"] = [item.value for item in ExclusionReasonCode]
    schema["x-risk-codes"] = [item.value for item in RiskCode]
    schema["x-tier-names"] = [item.value for item in TierName]
    schema["x-cost-statuses"] = [item.value for item in CostStatus]
    schema["x-semantics"] = RECOMMENDATION_SEMANTICS
    return schema
