"""Optional Stage-7 PoC provenance links attached to recommendations/reports.

The provenance document is purely additive to the stage-1..6 contracts: old
recommendations and reports keep ``provenance = null`` and every previously
persisted object still validates.  A calibrated recommendation/report carries
the benchmark run / trace links, the per-metric source before and after
calibration (``estimate`` / ``document_sample`` / ``poc_measured``), the
calibration before/after values and whether the recommendation ranking was
affected.

Only qualified, explicitly calibrated real measurements ever appear as
``poc_measured``; simulated measurements are never applied and therefore never
reach this document.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import Field, model_validator

from app.schemas.benchmark import EstimateValue, MetricValue
from app.schemas.common import (
    ArtifactId,
    StrictBool,
    StrictModel,
    TraceId,
    VersionString,
    ensure_unique,
    non_blank_text,
)

__all__ = [
    "BENCHMARK_PROVENANCE_SCHEMA_ID",
    "BENCHMARK_PROVENANCE_SCHEMA_VERSION",
    "AggregateStatistic",
    "BenchmarkProvenance",
    "EstimateDomain",
    "MetricProvenanceEntry",
    "MetricSource",
    "RankingImpact",
    "export_benchmark_provenance_schema",
]

BENCHMARK_PROVENANCE_SCHEMA_VERSION = "1.0.0"
BENCHMARK_PROVENANCE_SCHEMA_ID = (
    "https://rag-planner.local/contracts/benchmark_provenance.schema.json"
)


class MetricSource(str, Enum):
    """Where a displayed estimate value comes from."""

    ESTIMATE = "estimate"
    DOCUMENT_SAMPLE = "document_sample"
    POC_MEASURED = "poc_measured"


AggregateStatistic = Literal[
    "mean", "p50", "p95", "p99", "min", "max", "success_rate", "value"
]
EstimateDomain = Literal["latency", "cost", "throughput", "quality", "capacity"]


class MetricProvenanceEntry(StrictModel):
    """One mapped estimate field: calibration input, decision and result."""

    entry_id: ArtifactId | None = None
    estimate_field: non_blank_text(160)
    benchmark_metric: non_blank_text(200) | None = None
    aggregate_statistic: AggregateStatistic | None = None
    estimate_domain: EstimateDomain | None = None
    source_before: MetricSource
    source_after: MetricSource
    unit: non_blank_text(64)
    baseline_estimate: EstimateValue | None = None
    measured: MetricValue | None = None
    calibrated_estimate: EstimateValue | None = None
    applied: StrictBool = False
    rejection_reason: non_blank_text(200) | None = None
    calibration_id: ArtifactId | None = None
    run_id: ArtifactId
    trace_id: TraceId
    notes: list[non_blank_text(500)] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _check_decision(self) -> "MetricProvenanceEntry":
        if self.source_before is MetricSource.POC_MEASURED:
            raise ValueError("a pre-calibration source cannot already be poc_measured")
        if self.applied:
            if self.source_after is not MetricSource.POC_MEASURED:
                raise ValueError("an applied calibration must set source_after=poc_measured")
            if self.calibration_id is None:
                raise ValueError("an applied calibration requires calibration_id")
            if self.calibrated_estimate is None:
                raise ValueError("an applied calibration requires calibrated_estimate")
            if self.rejection_reason is not None:
                raise ValueError("an applied calibration cannot carry a rejection_reason")
        else:
            if self.source_after is not self.source_before:
                raise ValueError("a non-applied entry must keep the baseline source")
            if self.calibrated_estimate is not None:
                raise ValueError("a non-applied entry cannot carry a calibrated_estimate")
        return self


class RankingImpact(StrictModel):
    """Whether calibration changed the recommendation ranking or tier selection."""

    affects_ranking: StrictBool
    summary: non_blank_text(1000)
    baseline_status: non_blank_text(80) | None = None
    calibrated_status: non_blank_text(80) | None = None
    baseline_minimum_viable_tier: non_blank_text(40) | None = None
    calibrated_minimum_viable_tier: non_blank_text(40) | None = None
    baseline_tier_templates: dict[str, str | None] = Field(default_factory=dict)
    calibrated_tier_templates: dict[str, str | None] = Field(default_factory=dict)
    baseline_tier_statuses: dict[str, str] = Field(default_factory=dict)
    calibrated_tier_statuses: dict[str, str] = Field(default_factory=dict)
    changed_fields: list[non_blank_text(120)] = Field(default_factory=list, max_length=30)


class BenchmarkProvenance(StrictModel):
    """Traceable link from a calibrated recommendation/report to Stage-7 data."""

    schema_version: Literal["1.0.0"] = BENCHMARK_PROVENANCE_SCHEMA_VERSION
    schema_id: Literal[
        "https://rag-planner.local/contracts/benchmark_provenance.schema.json"
    ] = BENCHMARK_PROVENANCE_SCHEMA_ID
    calibration_version_id: ArtifactId
    calibration_ids: list[ArtifactId] = Field(default_factory=list, max_length=100)
    mapping_id: ArtifactId
    mapping_version: VersionString
    baseline_report_id: ArtifactId
    baseline_recommendation_id: ArtifactId
    target_template_id: ArtifactId | None = None
    run_ids: list[ArtifactId] = Field(min_length=1, max_length=100)
    benchmark_trace_ids: list[TraceId] = Field(min_length=1, max_length=100)
    baseline_metric_sources: dict[str, MetricSource] = Field(default_factory=dict)
    calibrated_metric_sources: dict[str, MetricSource] = Field(default_factory=dict)
    metric_changes: list[MetricProvenanceEntry] = Field(default_factory=list, max_length=100)
    ranking_impact: RankingImpact
    notes: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _check_links(self) -> "BenchmarkProvenance":
        ensure_unique(list(self.calibration_ids))
        ensure_unique(list(self.run_ids))
        ensure_unique(list(self.benchmark_trace_ids))
        if set(self.baseline_metric_sources) != set(self.calibrated_metric_sources):
            raise ValueError(
                "calibrated_metric_sources must cover exactly the baseline estimate fields"
            )
        for field_name, source in self.calibrated_metric_sources.items():
            baseline_source = self.baseline_metric_sources[field_name]
            if source is MetricSource.POC_MEASURED:
                if baseline_source is MetricSource.POC_MEASURED:
                    raise ValueError(
                        f"field {field_name!r} cannot be poc_measured before calibration"
                    )
            elif source is not baseline_source:
                raise ValueError(
                    f"field {field_name!r} may only change source to poc_measured"
                )

        seen_fields: set[str] = set()
        for entry in self.metric_changes:
            if entry.estimate_field in seen_fields:
                raise ValueError(
                    "metric_changes must not repeat estimate_field "
                    f"({entry.estimate_field!r})"
                )
            seen_fields.add(entry.estimate_field)
            baseline_source = self.baseline_metric_sources.get(entry.estimate_field)
            calibrated_source = self.calibrated_metric_sources.get(entry.estimate_field)
            if baseline_source is not None and entry.source_before is not baseline_source:
                raise ValueError(
                    f"metric entry {entry.estimate_field!r} source_before disagrees "
                    "with baseline_metric_sources"
                )
            if entry.applied:
                if calibrated_source is not MetricSource.POC_MEASURED:
                    raise ValueError(
                        f"applied metric entry {entry.estimate_field!r} must be "
                        "poc_measured in calibrated_metric_sources"
                    )
                if entry.calibration_id not in self.calibration_ids:
                    raise ValueError(
                        f"applied metric entry {entry.estimate_field!r} references "
                        "a calibration id absent from calibration_ids"
                    )
            if entry.run_id not in self.run_ids:
                raise ValueError(
                    f"metric entry {entry.estimate_field!r} references an unlisted run id"
                )
            if entry.trace_id not in self.benchmark_trace_ids:
                raise ValueError(
                    f"metric entry {entry.estimate_field!r} references an unlisted trace id"
                )
        for field_name, source in self.calibrated_metric_sources.items():
            if source is MetricSource.POC_MEASURED:
                if field_name not in seen_fields:
                    raise ValueError(
                        f"poc_measured field {field_name!r} has no metric_changes entry"
                    )
        applied_ids = {e.calibration_id for e in self.metric_changes if e.applied}
        if applied_ids != set(self.calibration_ids):
            raise ValueError(
                "calibration_ids must list exactly the applied metric calibrations"
            )
        return self


def export_benchmark_provenance_schema() -> dict[str, Any]:
    """Build the Stage-7 provenance JSON Schema (Draft 2020-12)."""
    schema = BenchmarkProvenance.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = BENCHMARK_PROVENANCE_SCHEMA_ID
    schema["title"] = "BenchmarkProvenance"
    schema["description"] = (
        "Optional Stage-7 PoC provenance link attached to calibrated "
        "recommendations and reports. Only applied qualified real measurements "
        "are marked poc_measured; simulated runs are never applied."
    )
    schema["x-schema-version"] = BENCHMARK_PROVENANCE_SCHEMA_VERSION
    return schema
