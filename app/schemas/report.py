"""Report output contract (T3).

The report is the structured, traceable presentation layer.  Like
``recommendation.py`` this module fixes *structure and invariants only*; no
HTML is rendered and no text is generated here.

Key invariants enforced by Pydantic validators:

* Exactly the 13 plan section 5.9 sections, in canonical order, each once,
  each with non-empty content.  User-supplied text is stored verbatim; the
  renderer must escape it and must never inject raw HTML.
* ``status`` mirrors the recommendation: complete (3 tiers), partial (1-2
  tiers), no_solution (0 tiers) or blocked_by_hard_conflict (0 tiers).
* The minimum viable plan is the first generated tier in the order
  economic -> balanced -> high_quality; its full ``GeneratedSolution``,
  cost estimate and recalculation recipe are included.
* No-solution / blocked reports carry no plan and no cost; they carry an
  explicit no-solution conclusion with unlock conditions, and blocked
  reports carry the blocking input conflict codes.
* The original input snapshot is validated as a CompanyProfile and pinned by
  its canonical JSON SHA-256 digest.  Every id, version and trace is
  cross-checked across snapshot, traceability, version stamp, tiers and cost.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, field_validator, model_validator

from app.schemas.common import (
    ArtifactId,
    Confidence,
    Digest,
    FieldPath,
    FiniteNumber,
    FormulaReference,
    ISSUE_CODE_PATTERN,
    Issue,
    JsonObject,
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
from app.schemas.company_profile import (
    COMPANY_PROFILE_SCHEMA_ID,
    CompanyProfile,
)
from app.schemas.recommendation import (
    RECOMMENDATION_SCHEMA_ID,
    CostEstimate,
    CostStatus,
    ExcludedOption,
    GeneratedSolution,
    NoSolution,
    RecommendationReferences,
    Risk,
    TierGenerationStatus,
    TierName,
    TierResult,
)
from app.schemas.scoring import SoftScoreProfile
from app.schemas.benchmark_provenance import BenchmarkProvenance

__all__ = [
    "CalculationSnapshot",
    "CatalogSnapshot",
    "ConfirmationItem",
    "ConfirmationStatus",
    "DerivedParameter",
    "InputSnapshot",
    "OutputContractVersion",
    "PocStep",
    "REPORT_SCHEMA_ID",
    "RecalculationInfo",
    "Report",
    "ReportDisplay",
    "ReportNoSolution",
    "ReportSection",
    "ReportStatus",
    "ReportTraceability",
    "ReportUnknown",
    "ReportVersionStamp",
    "RuleSnapshot",
    "SECTION_ORDER",
    "SectionCode",
    "SoftScoreProfile",
    "SnapshotEnvelope",
    "export_report_schema",
]

REPORT_SCHEMA_ID = "https://rag-planner.local/contracts/report.schema.json"


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------
class ReportStatus(str, Enum):
    COMPLETE = "complete"
    PARTIAL_WITH_RATIONALE = "partial_with_rationale"
    NO_SOLUTION = "no_solution"
    BLOCKED_BY_HARD_CONFLICT = "blocked_by_hard_conflict"


class SectionCode(str, Enum):
    """The 13 required report sections from plan section 5.9, in order."""

    ENTERPRISE_REQUIREMENTS_SUMMARY = "enterprise_requirements_summary"
    DERIVED_TECHNICAL_PARAMETERS = "derived_technical_parameters"
    TIER_RECOMMENDATIONS_AND_DIFFERENCES = "tier_recommendations_and_differences"
    COMPONENTS_RESOURCES_AND_COSTS = "components_resources_and_costs"
    EXCLUDED_OPTIONS_AND_REASONS = "excluded_options_and_reasons"
    ASSUMPTIONS_AND_RISKS = "assumptions_and_risks"
    MISSING_INFORMATION = "missing_information"
    POC_VALIDATION_STEPS = "poc_validation_steps"
    VERSIONS = "versions"
    INPUT_TRISTATE_AND_CONFIRMATIONS = "input_tristate_and_confirmations"
    COST_BASIS_AND_PRICE_SNAPSHOT = "cost_basis_and_price_snapshot"
    ESTIMATE_STATUS_CONFIDENCE_AND_RECALCULATION = (
        "estimate_status_confidence_and_recalculation"
    )
    NO_SOLUTION_CONCLUSION_AND_UNLOCK_CONDITIONS = (
        "no_solution_conclusion_and_unlock_conditions"
    )


SECTION_ORDER: tuple[SectionCode, ...] = tuple(SectionCode)
SECTION_DISPLAY_ORDER: dict[SectionCode, int] = {
    code: index + 1 for index, code in enumerate(SECTION_ORDER)
}
SECTION_DEFAULT_TITLES: dict[SectionCode, str] = {
    SectionCode.ENTERPRISE_REQUIREMENTS_SUMMARY: "企业需求摘要",
    SectionCode.DERIVED_TECHNICAL_PARAMETERS: "系统推导的技术参数",
    SectionCode.TIER_RECOMMENDATIONS_AND_DIFFERENCES: "三档推荐方案及差异",
    SectionCode.COMPONENTS_RESOURCES_AND_COSTS: "组件、资源与成本",
    SectionCode.EXCLUDED_OPTIONS_AND_REASONS: "不推荐方案及原因",
    SectionCode.ASSUMPTIONS_AND_RISKS: "已知假设与风险",
    SectionCode.MISSING_INFORMATION: "缺失信息",
    SectionCode.POC_VALIDATION_STEPS: "PoC 验证步骤",
    SectionCode.VERSIONS: "输入、规则、目录和报告版本",
    SectionCode.INPUT_TRISTATE_AND_CONFIRMATIONS: "输入三态清单与待确认项",
    SectionCode.COST_BASIS_AND_PRICE_SNAPSHOT: "成本口径与价格快照",
    SectionCode.ESTIMATE_STATUS_CONFIDENCE_AND_RECALCULATION: (
        "估算/实测标识、置信度与复算方式"
    ),
    SectionCode.NO_SOLUTION_CONCLUSION_AND_UNLOCK_CONDITIONS: (
        "无合适方案时的结论与解除条件"
    ),
}


class ConfirmationStatus(str, Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    DECLINED = "declined"


# ---------------------------------------------------------------------------
# Structural blocks
# ---------------------------------------------------------------------------
class ReportSection(StrictModel):
    """One of the 13 required sections.

    ``content_markdown`` is plain user-facing text (Markdown allowed); the
    HTML renderer must escape untrusted text and must not inject raw HTML.
    """

    section_code: SectionCode
    title: non_blank_text(200)
    display_order: StrictInt
    content_markdown: non_blank_text(20000)
    key_points: list[non_blank_text(1000)] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _check_order(self) -> "ReportSection":
        expected = SECTION_DISPLAY_ORDER[self.section_code]
        if self.display_order != expected:
            raise ValueError(
                f"display_order for {self.section_code.value} must be {expected}"
            )
        return self


class DerivedParameter(StrictModel):
    """A system-derived technical parameter (never a silent default)."""

    name: non_blank_text(100)
    symbol: non_blank_text(32) | None = None
    value_status: ValueStatus
    value: FiniteNumber | None = None
    unit: non_blank_text(32)
    basis: non_blank_text(500)
    formula: non_blank_text(500) | None = None
    assumptions: list[non_blank_text(300)] = Field(default_factory=list, max_length=20)
    source_field_paths: list[FieldPath] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _check_value(self) -> "DerivedParameter":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.value is not None:
                raise ValueError("an unknown derived parameter must have value=null")
        else:
            if self.value is None:
                raise ValueError("a known derived parameter requires a value")
            if self.value < 0:
                raise ValueError("derived parameter value must not be negative")
        return self


class PocStep(StrictModel):
    step_no: StrictInt
    title: non_blank_text(200)
    goal: non_blank_text(500)
    method: non_blank_text(1000)
    pass_criteria: non_blank_text(500)
    data_needed: list[non_blank_text(300)] = Field(default_factory=list, max_length=20)

    @field_validator("step_no")
    @classmethod
    def _positive_step(cls, value: int) -> int:
        if value < 1:
            raise ValueError("step_no must be at least 1")
        return value


class RecalculationInfo(StrictModel):
    """How the reported cost can be reproduced from the same snapshot."""

    cost_status: CostStatus
    formula_id: ArtifactId
    formula_version: VersionString
    price_snapshot_id: ArtifactId
    regime: non_blank_text(300)
    formula_parameters: JsonObject
    steps: list[non_blank_text(500)] = Field(min_length=1, max_length=30)
    deterministic: StrictBool

    @field_validator("formula_parameters")
    @classmethod
    def _finite_parameters(cls, value: JsonObject) -> JsonObject:
        ensure_finite_json_value(value)
        return value

    @model_validator(mode="after")
    def _deterministic(self) -> "RecalculationInfo":
        if self.deterministic is not True:
            raise ValueError("cost recalculation must be deterministic")
        return self


class ConfirmationItem(StrictModel):
    """A pending/answered confirmation carried into the report."""

    code: Annotated[
        str, StringConstraints(pattern=ISSUE_CODE_PATTERN, min_length=1, max_length=128)
    ]
    message: non_blank_text(1000)
    field_paths: list[FieldPath] = Field(default_factory=list, max_length=50)
    status: ConfirmationStatus
    suggestion: non_blank_text(1000) | None = None

    @field_validator("field_paths")
    @classmethod
    def _unique_paths(cls, value: list[str]) -> list[str]:
        ensure_unique(value)
        return value


class ReportUnknown(StrictModel):
    """An explicitly unknown input; it must never be displayed as 0/false."""

    field_path: FieldPath
    value: Literal["unknown"]
    message: non_blank_text(500)
    impact: non_blank_text(500)
    requires_confirmation: StrictBool


class InputSnapshot(StrictModel):
    """The raw input as received, pinned by its canonical JSON SHA-256 digest."""

    snapshot_id: ArtifactId
    trace_id: TraceId
    schema_version: Literal["1.0.0"]
    captured_at: UtcDatetime
    canonical_sha256: Digest
    profile: JsonObject

    @field_validator("profile")
    @classmethod
    def _finite_profile(cls, value: JsonObject) -> JsonObject:
        ensure_finite_json_value(value)
        return value

    @model_validator(mode="after")
    def _check_snapshot(self) -> "InputSnapshot":
        parsed = CompanyProfile.model_validate(self.profile)
        if parsed.schema_version != self.schema_version:
            raise ValueError("snapshot schema_version does not match profile")
        if parsed.trace_id != self.trace_id:
            raise ValueError("snapshot trace_id does not match profile trace_id")
        digest = canonical_json_digest(self.profile)
        if digest != self.canonical_sha256:
            raise ValueError(
                "canonical_sha256 does not match the canonical JSON digest of profile"
            )
        return self


class SnapshotEnvelope(StrictModel):
    """Generic, strongly typed envelope for rule/catalog snapshots.

    The concrete snapshot body is owned by the data layer (T4); the report
    contract only pins the identity, version and integrity fields so the two
    layers never import each other.  ``content_sha256`` is the SHA-256 of the
    canonical JSON of ``content``.
    """

    snapshot_id: ArtifactId
    schema_version: Literal["1.0.0"]
    source: non_blank_text(300)
    content_sha256: Digest
    content: JsonObject

    @field_validator("content")
    @classmethod
    def _finite_content(cls, value: JsonObject) -> JsonObject:
        ensure_finite_json_value(value)
        return value

    @model_validator(mode="after")
    def _check_content_digest(self) -> "SnapshotEnvelope":
        if canonical_json_digest(self.content) != self.content_sha256:
            raise ValueError(
                "content_sha256 does not match the canonical JSON digest of content"
            )
        return self


class RuleSnapshot(SnapshotEnvelope):
    """The rule-set snapshot the recommendation/report was derived from."""

    rule_set_id: ArtifactId
    rule_set_version: VersionString


class CatalogSnapshot(SnapshotEnvelope):
    """The catalog snapshot (architectures, models, hardware, prices)."""

    catalog_version: VersionString


class CalculationSnapshot(StrictModel):
    """The cost calculation snapshot: formula, inputs, parameters, unit, result.

    ``result_status=unknown`` forces ``result=null``; it is never 0.  A known
    result is non-negative and finite.  ``price_snapshot_id`` pins the price
    snapshot the calculation used.
    """

    snapshot_id: ArtifactId
    schema_version: Literal["1.0.0"]
    source: non_blank_text(300)
    formula_id: ArtifactId
    formula_version: VersionString
    input_references: list[non_blank_text(200)] = Field(min_length=1, max_length=100)
    parameters: JsonObject
    unit: non_blank_text(32)
    result_status: ValueStatus
    result: FiniteNumber | None = None
    price_snapshot_id: ArtifactId | None = None

    @field_validator("parameters")
    @classmethod
    def _finite_parameters(cls, value: JsonObject) -> JsonObject:
        ensure_finite_json_value(value)
        return value

    @field_validator("input_references")
    @classmethod
    def _unique_references(cls, value: list[str]) -> list[str]:
        ensure_unique(value)
        return value

    @model_validator(mode="after")
    def _check_result(self) -> "CalculationSnapshot":
        if self.result_status is ValueStatus.UNKNOWN:
            if self.result is not None:
                raise ValueError("an unknown calculation result must have result=null")
        else:
            if self.result is None:
                raise ValueError("a known calculation result requires a result")
            if self.result < 0:
                raise ValueError("calculation result must not be negative")
        return self


class ReportTraceability(StrictModel):
    profile_snapshot_id: ArtifactId
    recommendation_id: ArtifactId
    recommendation_references: RecommendationReferences
    rule_digest: Digest
    catalog_digest: Digest


class OutputContractVersion(StrictModel):
    contract: Literal["company_profile", "recommendation", "report"]
    schema_version: Literal["1.0.0"]
    schema_id: non_blank_text(300)


class ReportVersionStamp(StrictModel):
    """Input, rule, catalog and report versions (plan 5.9 item 9)."""

    contracts: list[OutputContractVersion] = Field(min_length=3, max_length=3)
    rule_set_id: ArtifactId
    rule_set_version: VersionString
    catalog_snapshot_id: ArtifactId
    quality_gate_id: ArtifactId
    quality_gate_version: VersionString
    formula_versions: list[FormulaReference] = Field(max_length=50)

    @model_validator(mode="after")
    def _check_contracts(self) -> "ReportVersionStamp":
        seen = [entry.contract for entry in self.contracts]
        if sorted(seen) != ["company_profile", "recommendation", "report"]:
            raise ValueError(
                "contracts must list company_profile, recommendation and report exactly once"
            )
        expected_ids = {
            "company_profile": COMPANY_PROFILE_SCHEMA_ID,
            "recommendation": RECOMMENDATION_SCHEMA_ID,
            "report": REPORT_SCHEMA_ID,
        }
        for entry in self.contracts:
            if entry.schema_id != expected_ids[entry.contract]:
                raise ValueError(
                    f"schema_id for {entry.contract} must be {expected_ids[entry.contract]}"
                )
        keys = [(ref.formula_id, ref.formula_version) for ref in self.formula_versions]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate formula references are not allowed")
        return self


class ReportDisplay(StrictModel):
    """Display conventions for the HTML/JSON renderer (金额/百分比格式)."""

    amount_decimals: StrictInt
    percent_decimals: StrictInt
    thousands_separator: Literal[",", "_", " ", "none"]
    currency_display: Literal["code", "symbol", "code_and_symbol"]
    missing_value_text: non_blank_text(50)
    date_format: Literal["YYYY-MM-DD", "YYYY-MM-DDTHH:mm:ssZ"]
    html_escape_required: Literal[True]

    @model_validator(mode="after")
    def _ranges(self) -> "ReportDisplay":
        if not 0 <= self.amount_decimals <= 2:
            raise ValueError("amount_decimals must be between 0 and 2")
        if not 0 <= self.percent_decimals <= 3:
            raise ValueError("percent_decimals must be between 0 and 3")
        return self


ReportNoSolution = NoSolution


# ---------------------------------------------------------------------------
# Report root
# ---------------------------------------------------------------------------
class Report(StrictModel):
    id: ArtifactId
    schema_version: Literal["1.0.0"]
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: list[non_blank_text(500)] = Field(max_length=50)
    confidence: Confidence
    trace_id: TraceId
    recommendation_id: ArtifactId
    status: ReportStatus
    title: non_blank_text(300)
    tiers: list[TierResult] = Field(min_length=3, max_length=3)
    minimum_viable_tier: TierName | None = None
    minimum_plan: GeneratedSolution | None = None
    cost_summary: CostEstimate | None = None
    recalculation: RecalculationInfo | None = None
    sections: list[ReportSection] = Field(min_length=13, max_length=13)
    derived_parameters: list[DerivedParameter] = Field(max_length=100)
    poc_validation_steps: list[PocStep] = Field(max_length=50)
    input_snapshot: InputSnapshot
    rule_snapshot: RuleSnapshot
    catalog_snapshot: CatalogSnapshot
    calculation_snapshot: CalculationSnapshot
    confirmations: list[ConfirmationItem] = Field(max_length=100)
    unknowns: list[ReportUnknown] = Field(max_length=200)
    excluded_options: list[ExcludedOption] = Field(max_length=200)
    risks: list[Risk] = Field(max_length=200)
    missing_information: list[Issue] = Field(max_length=100)
    no_solution: NoSolution | None = None
    traceability: ReportTraceability
    version_stamp: ReportVersionStamp
    display: ReportDisplay
    soft_scores: list[SoftScoreProfile] = Field(default_factory=list, max_length=100)
    provenance: BenchmarkProvenance | None = None

    # ---- cross-field checks -------------------------------------------------
    @model_validator(mode="after")
    def _check_consistency(self) -> "Report":
        # Trace ids and snapshot ids must agree everywhere.
        score_keys = [(item.subject_type, item.subject_id) for item in self.soft_scores]
        if len(score_keys) != len(set(score_keys)):
            raise ValueError("soft_scores must not repeat subject_type + subject_id")
        refs = self.traceability.recommendation_references
        if self.traceability.recommendation_id != self.recommendation_id:
            raise ValueError("traceability.recommendation_id must equal recommendation_id")
        if self.traceability.profile_snapshot_id != self.input_snapshot.snapshot_id:
            raise ValueError(
                "traceability.profile_snapshot_id must equal input_snapshot.snapshot_id"
            )
        if refs.input_snapshot_id != self.input_snapshot.snapshot_id:
            raise ValueError(
                "recommendation_references.input_snapshot_id must equal "
                "input_snapshot.snapshot_id"
            )
        if self.trace_id != self.input_snapshot.trace_id or self.trace_id != refs.input_trace_id:
            raise ValueError("trace_id must agree across the report, snapshot and references")

        # The four snapshots must be the exact ones the recommendation used.
        if refs.rule_snapshot_id != self.rule_snapshot.snapshot_id:
            raise ValueError(
                "recommendation_references.rule_snapshot_id must equal "
                "rule_snapshot.snapshot_id"
            )
        if refs.catalog_snapshot_id != self.catalog_snapshot.snapshot_id:
            raise ValueError(
                "recommendation_references.catalog_snapshot_id must equal "
                "catalog_snapshot.snapshot_id"
            )
        if refs.calculation_snapshot_id != self.calculation_snapshot.snapshot_id:
            raise ValueError(
                "recommendation_references.calculation_snapshot_id must equal "
                "calculation_snapshot.snapshot_id"
            )
        if self.traceability.rule_digest != self.rule_snapshot.content_sha256:
            raise ValueError(
                "traceability.rule_digest must equal rule_snapshot.content_sha256"
            )
        if self.traceability.catalog_digest != self.catalog_snapshot.content_sha256:
            raise ValueError(
                "traceability.catalog_digest must equal catalog_snapshot.content_sha256"
            )

        parsed_profile = CompanyProfile.model_validate(self.input_snapshot.profile)
        if parsed_profile.source_versions != self.source_versions:
            raise ValueError("report source_versions must equal the input snapshot's")
        if parsed_profile.created_at != self.input_snapshot.captured_at:
            # The canonical snapshot keeps the original creation time.
            raise ValueError(
                "input_snapshot.captured_at must equal the profile's created_at"
            )

        # Version stamp must agree with traceability.
        stamp = self.version_stamp
        if stamp.rule_set_id != refs.rule_set_id or stamp.rule_set_version != refs.rule_set_version:
            raise ValueError("version_stamp rule set id/version must equal references")
        if stamp.catalog_snapshot_id != refs.catalog_snapshot_id:
            raise ValueError("version_stamp.catalog_snapshot_id must equal references")
        if (
            stamp.rule_set_id != self.rule_snapshot.rule_set_id
            or stamp.rule_set_version != self.rule_snapshot.rule_set_version
        ):
            raise ValueError(
                "version_stamp rule set id/version must equal rule_snapshot"
            )
        if stamp.catalog_snapshot_id != self.catalog_snapshot.snapshot_id:
            raise ValueError(
                "version_stamp.catalog_snapshot_id must equal "
                "catalog_snapshot.snapshot_id"
            )

        # Sections: exactly the 13 canonical codes in canonical order.
        codes = [section.section_code for section in self.sections]
        if codes != list(SECTION_ORDER):
            raise ValueError(
                "sections must contain the 13 required sections in canonical order"
            )

        # Tiers: exactly economic, balanced, high_quality in canonical order.
        tier_names = [tier.tier for tier in self.tiers]
        if tier_names != [TierName.ECONOMIC, TierName.BALANCED, TierName.HIGH_QUALITY]:
            raise ValueError(
                "tiers must be in the order economic, balanced, high_quality"
            )

        generated = [
            tier for tier in self.tiers if tier.status is TierGenerationStatus.GENERATED
        ]
        generated_count = len(generated)
        expected_counts = {
            ReportStatus.COMPLETE: {3},
            ReportStatus.PARTIAL_WITH_RATIONALE: {1, 2},
            ReportStatus.NO_SOLUTION: {0},
            ReportStatus.BLOCKED_BY_HARD_CONFLICT: {0},
        }
        if generated_count not in expected_counts[self.status]:
            raise ValueError(
                f"status={self.status.value} is inconsistent with "
                f"{generated_count} generated tier(s)"
            )

        # Generated tiers share one price snapshot, currency and quality gate,
        # and must not repeat the same solution payload.
        seen_solutions: dict[str, str] = {}
        for tier in generated:
            assert tier.solution is not None
            signature = canonical_json_digest(tier.solution.model_dump(mode="json"))
            if signature in seen_solutions:
                raise ValueError(
                    "generated tiers must not repeat the same solution payload"
                )
            seen_solutions[signature] = tier.tier.value
        if generated:
            costs = [tier.solution.cost_estimate for tier in generated if tier.solution]
            if len({cost.price_snapshot_id for cost in costs}) != 1:
                raise ValueError(
                    "all generated tiers must share the same price_snapshot_id"
                )
            currencies = {
                (cost.currency.code, cost.currency.other_text) for cost in costs
            }
            if len(currencies) != 1:
                raise ValueError("all generated tiers must share the same currency")
            gates = {
                (tier.solution.quality_gate.gate_id, tier.solution.quality_gate.gate_version)
                for tier in generated
                if tier.solution
            }
            if len(gates) != 1:
                raise ValueError(
                    "all generated tiers must reference the same quality gate id/version"
                )

        # Minimum viable plan = first generated tier in canonical order.
        first_generated = generated[0].tier if generated else None
        if self.minimum_viable_tier is not first_generated:
            raise ValueError(
                "minimum_viable_tier must be the first generated tier "
                "(economic -> balanced -> high_quality), or null when none exists"
            )
        if first_generated is None:
            if self.minimum_plan is not None:
                raise ValueError("minimum_plan must be null when no tier is generated")
            if self.cost_summary is not None or self.recalculation is not None:
                raise ValueError(
                    "cost_summary and recalculation must be null when no tier is generated"
                )
        else:
            chosen = next(tier for tier in generated if tier.tier is first_generated)
            assert chosen.solution is not None
            if self.minimum_plan != chosen.solution:
                raise ValueError(
                    "minimum_plan must equal the minimum_viable_tier's generated solution"
                )
            if self.cost_summary != chosen.solution.cost_estimate:
                raise ValueError(
                    "cost_summary must equal the minimum plan's cost_estimate"
                )
            recalc = self.recalculation
            if recalc is None:
                raise ValueError("recalculation is required when a plan is generated")
            plan_cost = chosen.solution.cost_estimate
            if (
                recalc.cost_status is not plan_cost.status
                or recalc.formula_id != plan_cost.formula_id
                or recalc.formula_version != plan_cost.formula_version
                or recalc.price_snapshot_id != plan_cost.price_snapshot_id
            ):
                raise ValueError(
                    "recalculation must match the minimum plan's cost status, "
                    "formula id/version and price snapshot"
                )
            gate = chosen.solution.quality_gate
            if (stamp.quality_gate_id, stamp.quality_gate_version) != (
                gate.gate_id,
                gate.gate_version,
            ):
                raise ValueError(
                    "version_stamp quality gate id/version must equal the minimum plan's"
                )
            formula_keys = {
                (ref.formula_id, ref.formula_version) for ref in stamp.formula_versions
            }
            if (plan_cost.formula_id, plan_cost.formula_version) not in formula_keys:
                raise ValueError(
                    "version_stamp.formula_versions must include the minimum plan's formula"
                )
            calc = self.calculation_snapshot
            if (calc.formula_id, calc.formula_version) != (
                plan_cost.formula_id,
                plan_cost.formula_version,
            ):
                raise ValueError(
                    "calculation_snapshot formula id/version must equal the "
                    "minimum plan's cost formula"
                )
            if (
                calc.price_snapshot_id is not None
                and calc.price_snapshot_id != plan_cost.price_snapshot_id
            ):
                raise ValueError(
                    "calculation_snapshot.price_snapshot_id must equal the "
                    "minimum plan's price_snapshot_id"
                )
            if plan_cost.status is CostStatus.UNKNOWN:
                if (
                    calc.result_status is not ValueStatus.UNKNOWN
                    or calc.result is not None
                ):
                    raise ValueError(
                        "an unknown minimum-plan cost requires an unknown calculation "
                        "result"
                    )
            elif (
                calc.result_status is ValueStatus.UNKNOWN or calc.result is None
            ):
                raise ValueError(
                    "a known minimum-plan cost requires a known calculation result"
                )

        # No-solution conclusion required exactly for no-solution/blocked.
        requires_no_solution = self.status in {
            ReportStatus.NO_SOLUTION,
            ReportStatus.BLOCKED_BY_HARD_CONFLICT,
        }
        if requires_no_solution and self.no_solution is None:
            raise ValueError(f"status={self.status.value} requires no_solution")
        if not requires_no_solution and self.no_solution is not None:
            raise ValueError(
                f"no_solution must be null or absent for status={self.status.value}"
            )
        if self.no_solution is not None:
            if (
                self.status is ReportStatus.BLOCKED_BY_HARD_CONFLICT
                and not self.no_solution.blocking_conflict_codes
            ):
                raise ValueError(
                    "blocked_by_hard_conflict requires non-empty "
                    "no_solution.blocking_conflict_codes"
                )
            if (
                self.status is not ReportStatus.BLOCKED_BY_HARD_CONFLICT
                and self.no_solution.blocking_conflict_codes
            ):
                raise ValueError(
                    "blocking_conflict_codes must be empty unless "
                    "status=blocked_by_hard_conflict"
                )

        # PoC validation steps: required and sequentially numbered for reports
        # with at least one generated plan; optional for no-solution/blocked.
        if self.poc_validation_steps:
            numbers = [step.step_no for step in self.poc_validation_steps]
            if numbers != list(range(1, len(numbers) + 1)):
                raise ValueError("poc_validation_steps must be numbered 1..n in order")
        elif self.status in {
            ReportStatus.COMPLETE,
            ReportStatus.PARTIAL_WITH_RATIONALE,
        }:
            raise ValueError("a report with a generated plan requires PoC validation steps")

        # Stable confirmation codes and unknown paths make the report auditable.
        codes_seen = [item.code for item in self.confirmations]
        if len(codes_seen) != len(set(codes_seen)):
            raise ValueError("confirmation codes must be unique")
        paths = [item.field_path for item in self.unknowns]
        if len(paths) != len(set(paths)):
            raise ValueError("unknown field paths must be unique")
        return self


# ---------------------------------------------------------------------------
# Schema export (single source of truth)
# ---------------------------------------------------------------------------
REPORT_SEMANTICS: dict[str, Any] = {
    "status": {
        "complete": "3 generated tiers, full plan and cost",
        "partial_with_rationale": (
            "1-2 generated tiers; every missing tier explains why and lists unlock conditions"
        ),
        "no_solution": "0 tiers; no_solution conclusion with reasons and unlock conditions",
        "blocked_by_hard_conflict": (
            "0 tiers; no_solution carries the blocking input conflict codes; unsafe to recommend"
        ),
    },
    "sections": (
        "Exactly the 13 plan section 5.9 sections in canonical order, once each, "
        "display_order 1..13 set accordingly. Content is plain user-facing text/"
        "Markdown; the HTML renderer MUST escape all untrusted text and MUST NOT "
        "inject raw HTML."
    ),
    "minimum_viable_plan": (
        "The first generated tier in order economic -> balanced -> high_quality. "
        "minimum_plan repeats that tier's complete GeneratedSolution (components, "
        "resources, costs, rationale, risks, assumptions, quality gate); "
        "cost_summary equals its cost_estimate and recalculation matches its "
        "formula/price snapshot."
    ),
    "cost": (
        "Cost keeps unknown distinct from zero. cost_summary and recalculation are "
        "null when no tier is generated. For a generated plan they are present even "
        "when the cost status is unknown; unknown ranges have null bounds."
    ),
    "input_snapshot": (
        "InputSnapshot.profile is the original JSON as received, validated as a "
        "CompanyProfile; canonical_sha256 is sha256 over the canonical JSON "
        "(sorted keys, UTF-8, compact separators, ensure_ascii=false, no NaN). "
        "captured_at equals the profile's created_at."
    ),
    "snapshots": (
        "The report carries all four snapshots: input_snapshot, rule_snapshot, "
        "catalog_snapshot and calculation_snapshot. Their ids must equal the "
        "recommendation references; rule/catalog content digests must equal "
        "traceability.rule_digest/catalog_digest; rule set id/version and catalog "
        "snapshot id must equal version_stamp. calculation_snapshot carries the "
        "formula id/version, input references, parameters, unit and result; "
        "result_status=unknown forces result=null (never 0), and unknown cost / "
        "unknown calculation result must agree."
    ),
    "versions": (
        "version_stamp lists the company_profile/recommendation/report contract "
        "schema versions and ids, the rule set id/version, catalog snapshot id, "
        "quality gate id/version and the formula versions used by the report."
    ),
    "display": (
        "Renderer conventions: amount/percent decimals, thousands separator, "
        "currency display, missing value text (unknown is never rendered as 0 or "
        "false), date format and html_escape_required=true."
    ),
    "tristate": (
        "Tristate inputs are listed with their explicit true/false/unknown values; "
        "unknown values must be shown as unknown with their impact and whether a "
        "confirmation is still required."
    ),
}


def export_report_schema() -> dict[str, Any]:
    """Build the Report JSON Schema (Draft 2020-12) from runtime models."""
    schema = Report.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = REPORT_SCHEMA_ID
    schema["title"] = "Report"
    schema["description"] = (
        "RAG Planner report output contract. Generated from the runtime Pydantic "
        "models in app/schemas/report.py; do not edit by hand."
    )
    schema["x-schema-version"] = "1.0.0"
    schema["x-statuses"] = [item.value for item in ReportStatus]
    schema["x-section-order"] = [
        {
            "display_order": SECTION_DISPLAY_ORDER[code],
            "section_code": code.value,
            "default_title": SECTION_DEFAULT_TITLES[code],
        }
        for code in SECTION_ORDER
    ]
    schema["x-semantics"] = REPORT_SEMANTICS
    return schema
