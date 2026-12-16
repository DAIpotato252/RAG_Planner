"""Derived workload / document-profiling result contract (stage 4).

This module only describes the *derived* output of the pure planning service in
``app/services/workload_profiling.py``.  It does not change any existing
CompanyProfile / Recommendation / Report schema and all models are standalone
``StrictModel`` subclasses built from the shared primitives in ``common.py``.

Every derived metric follows the same auditable envelope (:class:`DerivedEstimate`):

* explicit ``value_status`` (``known`` / ``unknown``) and, when known, a
  non-negative ``value_range`` (an open upper bound stays ``None`` - it is never
  replaced by a very large number);
* ``unit``, ``formula_id`` / ``formula_version``;
* the input fields actually used, each with its own value / status / source;
* human-readable ``assumptions`` and a ``confidence`` plus ``source``;
* ``snapshot_id`` / ``trace_id`` correlation identifiers.

Planned-value conversions in this module are *planning* assumptions, not
benchmarks or hardware performance promises.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, field_validator, model_validator

from app.schemas.common import (
    ArtifactId,
    Confidence,
    FieldPath,
    FiniteNumber,
    JsonValue,
    StrictBool,
    StrictInt,
    StrictModel,
    TraceId,
    UtcDatetime,
    ValueStatus,
    VersionString,
)

WORKLOAD_PROFILE_SCHEMA_VERSION = "1.0.0"

EstimateText = Annotated[
    str, StringConstraints(min_length=1, max_length=500, pattern=r"^[^\r\n]*\S[^\r\n]*$")
]
MetricName = Annotated[
    str, StringConstraints(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_]*$")
]
UnitName = Annotated[
    str, StringConstraints(min_length=1, max_length=40, pattern=r"^[A-Za-z][A-Za-z0-9_./-]*$")
]
SourceName = Annotated[
    str, StringConstraints(min_length=1, max_length=200, pattern=r"^[^\r\n]*\S[^\r\n]*$")
]


class EstimateSource(str, Enum):
    """Where a derived value or an input value comes from."""

    MANUAL = "manual"
    ACCESS_LOG = "access_log"
    DOCUMENT_SAMPLING = "document_sampling"
    MEASURED = "measured"
    EXTRAPOLATED = "extrapolated"
    ASSUMPTION = "assumption"
    DERIVED = "derived"


class PeakQpsSource(str, Enum):
    ACCESS_LOG = "access_log"
    MANUAL_ESTIMATE = "manual_estimate"


# ---------------------------------------------------------------------------
# Generic envelope
# ---------------------------------------------------------------------------
class ValueRange(StrictModel):
    """Closed planning interval; a missing bound means "not known".

    Derived estimates are non-negative.  ``value_status="unknown"`` must not
    carry a range at all (enforced by :class:`DerivedEstimate`).
    """

    lower: FiniteNumber | None = None
    upper: FiniteNumber | None = None
    lower_inclusive: StrictBool = True
    upper_inclusive: StrictBool = True

    @model_validator(mode="before")
    @classmethod
    def _normalize_bounds(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        for bound_key, inclusive_key in (("lower", "lower_inclusive"), ("upper", "upper_inclusive")):
            if raw.get(bound_key) is None:
                if raw.get(inclusive_key) is True:
                    raise ValueError(f"{inclusive_key} must be false when {bound_key} is null")
                raw[inclusive_key] = False
            elif raw.get(inclusive_key) is None:
                raw[inclusive_key] = True
        return raw

    @model_validator(mode="after")
    def _check_bounds(self) -> "ValueRange":
        for name in ("lower", "upper"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} must be non-negative")
        if self.lower is not None and self.upper is not None:
            if self.lower > self.upper:
                raise ValueError("lower must not exceed upper")
            if self.lower == self.upper and not (self.lower_inclusive and self.upper_inclusive):
                raise ValueError("equal bounds describe an empty interval unless both are inclusive")
        return self


class InputFieldRef(StrictModel):
    """One input actually consumed by a derived estimate."""

    field_path: FieldPath
    value: JsonValue = None
    value_status: ValueStatus
    source: EstimateSource


class DerivedEstimate(StrictModel):
    """Auditable envelope shared by every derived metric."""

    metric: MetricName
    value_status: ValueStatus
    value_range: ValueRange | None = None
    unit: UnitName
    formula_id: ArtifactId
    formula_version: VersionString
    input_fields: tuple[InputFieldRef, ...] = ()
    assumptions: tuple[EstimateText, ...] = ()
    confidence: Confidence
    source: EstimateSource
    snapshot_id: ArtifactId | None = None
    trace_id: TraceId | None = None

    @model_validator(mode="after")
    def _check_range(self) -> "DerivedEstimate":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.value_range is not None:
                raise ValueError("an unknown estimate must not carry a value_range")
            return self
        if self.value_range is None:
            raise ValueError("a known estimate requires a value_range")
        if self.value_range.lower is None and self.value_range.upper is None:
            raise ValueError("a known estimate requires at least one bound")
        return self


# ---------------------------------------------------------------------------
# Optional observation inputs (statistics only, never raw logs / raw documents)
# ---------------------------------------------------------------------------
class AccessLogStats(StrictModel):
    """Desensitised, aggregated statistics from a gateway access log."""

    source_name: SourceName
    window_start: UtcDatetime
    window_end: UtcDatetime
    observed_peak_requests: StrictInt = Field(ge=0)
    observed_peak_window_seconds: FiniteNumber = Field(gt=0)
    coverage: FiniteNumber = Field(gt=0, le=1)
    total_requests: StrictInt | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_window(self) -> "AccessLogStats":
        span = (self.window_end - self.window_start).total_seconds()
        if span <= 0:
            raise ValueError("access log window_end must be after window_start")
        if self.observed_peak_window_seconds > span:
            raise ValueError(
                "observed_peak_window_seconds must not exceed the access log window span"
            )
        if self.total_requests is not None and self.observed_peak_requests > self.total_requests:
            raise ValueError("observed_peak_requests must not exceed total_requests")
        return self


class DocumentSamplingStats(StrictModel):
    """Aggregated statistics of a document sample (no file contents)."""

    sampled_files: StrictInt = Field(ge=0)
    sampled_pages: StrictInt = Field(ge=0)
    sampled_text_chars: StrictInt = Field(ge=0)
    sampled_chunks: StrictInt | None = Field(default=None, ge=0)
    sampled_tokens: StrictInt | None = Field(default=None, ge=0)
    encrypted_files: StrictInt | None = Field(default=None, ge=0)
    corrupt_files: StrictInt | None = Field(default=None, ge=0)
    failed_files: StrictInt | None = Field(default=None, ge=0)
    unknown_format_files: StrictInt | None = Field(default=None, ge=0)
    coverage: FiniteNumber = Field(gt=0, le=1)
    sample_selection: SourceName | None = Field(default=None)

    @field_validator("coverage")
    @classmethod
    def _coverage_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("coverage must be finite")
        return value


# ---------------------------------------------------------------------------
# Stage-5 document analysis extrapolation input (optional, statistics only)
# ---------------------------------------------------------------------------
class DocumentAnalysisCounts(StrictModel):
    """Bounded file counts copied from the imported DocumentProfile."""

    discovered: StrictInt = Field(ge=0)
    selected: StrictInt = Field(ge=0)
    succeeded: StrictInt = Field(ge=0)
    failed: StrictInt = Field(ge=0)
    skipped: StrictInt = Field(ge=0)


class DocumentAnalysisTokenEstimate(StrictModel):
    """Trial token estimate interval (lower <= estimate <= upper)."""

    lower: FiniteNumber = Field(ge=0)
    estimate: FiniteNumber = Field(ge=0)
    upper: FiniteNumber = Field(ge=0)

    @model_validator(mode="after")
    def _check_interval(self) -> "DocumentAnalysisTokenEstimate":
        if not (self.lower <= self.estimate <= self.upper):
            raise ValueError("token estimate must satisfy lower <= estimate <= upper")
        return self


class DocumentAnalysisChunkTrial(StrictModel):
    """Trial chunking result measured on the analyzed sample files."""

    basis: Literal["measured", "inferred", "unknown"]
    sampled_file_count: StrictInt = Field(ge=0)
    total_chunks: StrictInt | None = Field(default=None, ge=0)
    chunks_per_file_mean: FiniteNumber | None = Field(default=None, ge=0)
    token_estimate: DocumentAnalysisTokenEstimate | None = None

    @model_validator(mode="after")
    def _check_basis(self) -> "DocumentAnalysisChunkTrial":
        if self.basis == "unknown":
            if (
                self.total_chunks is not None
                or self.chunks_per_file_mean is not None
                or self.token_estimate is not None
            ):
                raise ValueError("chunk trial results must be null when basis is unknown")
            return self
        if self.sampled_file_count < 1:
            raise ValueError(
                "sampled_file_count must be at least 1 when chunk basis is measured or inferred"
            )
        if self.total_chunks is None or self.chunks_per_file_mean is None:
            raise ValueError(
                "total_chunks and chunks_per_file_mean are required for a known chunk basis"
            )
        return self


class DocumentAnalysisSampling(StrictModel):
    """Sanitized sample descriptor copied from the DocumentProfile."""

    source_label: SourceName
    source_mode: Literal["files", "directory"]
    representativeness: Literal[
        "covers_main_types", "partial_types", "temporary_sample", "unknown"
    ]
    selection_method: Literal[
        "enterprise_selected", "stratified_sampling", "full_small_directory"
    ]


class DocumentAnalysisInput(StrictModel):
    """Aggregated, sanitized stage-5 analysis statistics.

    Built from an immutable imported DocumentProfile. It carries no document
    text, chunk text, file names or local paths and is used only as an
    additional input for the sample-extrapolated document analysis block.
    """

    analysis_id: ArtifactId
    analysis_trace_id: TraceId
    analyzer_formula_id: ArtifactId
    analyzer_formula_version: VersionString
    analyzer_expression: EstimateText
    analyzer_assumptions: tuple[EstimateText, ...] = ()
    counts: DocumentAnalysisCounts
    coverage_ratio: FiniteNumber = Field(ge=0, le=1)
    sampling: DocumentAnalysisSampling
    confidence: Confidence
    chunk_trial: DocumentAnalysisChunkTrial
    sample_text_chars: FiniteNumber = Field(ge=0)
    sample_page_count: StrictInt = Field(ge=0)
    sample_successful_files: StrictInt = Field(ge=0)
    language_key: Literal[
        "chinese", "english", "chinese_english_mixed", "other"
    ] | None = None

    @field_validator("coverage_ratio", "sample_text_chars")
    @classmethod
    def _finite_number(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("number must be finite")
        return value

    @model_validator(mode="after")
    def _check_counts(self) -> "DocumentAnalysisInput":
        counts = self.counts
        if counts.selected != counts.succeeded + counts.failed + counts.skipped:
            raise ValueError("selected must equal succeeded + failed + skipped")
        if counts.selected > counts.discovered:
            raise ValueError("selected must not exceed discovered")
        if self.sample_successful_files > counts.succeeded:
            raise ValueError("sample_successful_files must not exceed counts.succeeded")
        if self.chunk_trial.sampled_file_count > counts.succeeded:
            raise ValueError("chunk_trial.sampled_file_count must not exceed counts.succeeded")
        return self


# ---------------------------------------------------------------------------
# Request volume / access-log summary
# ---------------------------------------------------------------------------
class AccessLogUsageSummary(StrictModel):
    used: StrictBool
    source_name: SourceName | None = None
    window_start: UtcDatetime | None = None
    window_end: UtcDatetime | None = None
    coverage: FiniteNumber | None = Field(default=None, ge=0, le=1)
    observed_peak_requests: StrictInt | None = Field(default=None, ge=0)
    observed_peak_window_seconds: FiniteNumber | None = Field(default=None, gt=0)
    note: EstimateText | None = None


class RequestVolumeEstimates(StrictModel):
    daily_requests: DerivedEstimate
    monthly_requests: DerivedEstimate
    active_seconds_per_day: DerivedEstimate
    average_qps: DerivedEstimate
    peak_factor: DerivedEstimate
    manual_peak_qps: DerivedEstimate
    peak_qps: DerivedEstimate
    peak_qps_source: PeakQpsSource
    access_log: AccessLogUsageSummary | None = None


# ---------------------------------------------------------------------------
# Latency / concurrency
# ---------------------------------------------------------------------------
class LatencyEstimates(StrictModel):
    latency_metric: Literal["first_token", "full_response", "unknown"]
    acceptable_wait_target: DerivedEstimate
    first_token_p95: DerivedEstimate
    full_response_p95: DerivedEstimate
    generation_duration: DerivedEstimate
    queue_wait_p95: DerivedEstimate
    request_residency_p95: DerivedEstimate


class ConcurrencyEstimates(StrictModel):
    peak_concurrency: DerivedEstimate
    duration_basis: Literal["request_residency_p95"] = "request_residency_p95"
    queue_wait_included: StrictBool
    uses_daily_average_qps: Literal[False] = False
    uses_first_token_target_directly: Literal[False] = False


# ---------------------------------------------------------------------------
# Token consumption
# ---------------------------------------------------------------------------
class TokenEstimates(StrictModel):
    input_tokens_per_request: DerivedEstimate
    output_tokens_per_request: DerivedEstimate
    total_tokens_per_request: DerivedEstimate
    daily_input_tokens: DerivedEstimate
    daily_output_tokens: DerivedEstimate
    monthly_input_tokens: DerivedEstimate
    monthly_output_tokens: DerivedEstimate


# ---------------------------------------------------------------------------
# Document / chunk / token / storage estimates
# ---------------------------------------------------------------------------
class DocumentMetric(StrictModel):
    """Manual full-corpus estimate or sample extrapolation, kept separately."""

    metric: MetricName
    manual: DerivedEstimate
    sample_extrapolated: DerivedEstimate | None = None


class DocumentFailureEstimates(StrictModel):
    encrypted_files: DerivedEstimate
    corrupt_files: DerivedEstimate
    failed_files: DerivedEstimate
    unknown_format_files: DerivedEstimate


class DocumentSamplingSummary(StrictModel):
    coverage: FiniteNumber = Field(gt=0, le=1)
    sampled_files: StrictInt = Field(ge=0)
    sampled_pages: StrictInt = Field(ge=0)
    sampled_text_chars: StrictInt = Field(ge=0)
    sampled_chunks: StrictInt | None = Field(default=None, ge=0)
    sampled_tokens: StrictInt | None = Field(default=None, ge=0)
    sample_selection: SourceName | None = None
    failures: DocumentFailureEstimates


class DocumentEstimates(StrictModel):
    total_size_gb: DocumentMetric
    file_count: DocumentMetric
    page_count: DocumentMetric
    text_characters: DocumentMetric
    chunk_count: DocumentMetric
    token_count: DocumentMetric
    text_storage_bytes: DocumentMetric
    vector_raw_storage_bytes: DocumentMetric
    metadata_storage_bytes: DocumentMetric
    index_storage_bytes: DocumentMetric
    total_storage_bytes: DocumentMetric
    incremental_chunks_per_update: DocumentMetric
    monthly_incremental_chunks: DocumentMetric
    monthly_incremental_tokens: DocumentMetric
    monthly_incremental_storage_bytes: DocumentMetric
    sampling: DocumentSamplingSummary | None = None


# ---------------------------------------------------------------------------
# Stage-5 document analysis extrapolation result (optional)
# ---------------------------------------------------------------------------
class DocumentAnalysisEstimates(StrictModel):
    """Extrapolated document-analysis block built from an imported analysis.

    Kept separate from :class:`DocumentEstimates` so the stage-1..4 manual /
    document-sampling estimates and their formula ids stay byte-for-byte
    unchanged. Every metric is sourced as ``extrapolated`` with its own
    formula id/version and never overwrites a manual or measured value.
    """

    analysis_id: ArtifactId
    analysis_trace_id: TraceId
    snapshot_id: ArtifactId | None = None
    trace_id: TraceId | None = None
    analyzer_formula_id: ArtifactId
    analyzer_formula_version: VersionString
    coverage_ratio: FiniteNumber = Field(ge=0, le=1)
    confidence: Confidence
    completion_status: Literal["complete", "partial_failure", "failed"]
    chunk_count: DerivedEstimate
    token_count: DerivedEstimate
    text_characters: DerivedEstimate
    vector_raw_storage_bytes: DerivedEstimate
    metadata_storage_bytes: DerivedEstimate
    index_storage_bytes: DerivedEstimate
    total_storage_bytes: DerivedEstimate


# ---------------------------------------------------------------------------
# Top-level result
# ---------------------------------------------------------------------------
class WorkloadProfileResult(StrictModel):
    schema_version: Literal["1.0.0"] = WORKLOAD_PROFILE_SCHEMA_VERSION
    snapshot_id: ArtifactId | None = None
    trace_id: TraceId | None = None
    formula_registry_version: VersionString
    request_volume: RequestVolumeEstimates
    latency: LatencyEstimates
    concurrency: ConcurrencyEstimates
    tokens: TokenEstimates
    documents: DocumentEstimates | None = None
    document_analysis: DocumentAnalysisEstimates | None = None
    warnings: tuple[EstimateText, ...] = ()
