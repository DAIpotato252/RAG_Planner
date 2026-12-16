"""Stage 4 workload / document-profiling conversion service.

Pure, deterministic planning functions.  This module never touches the web
layer, the API layer, a database, an LLM or a GPU.  ``snapshot_id`` / ``trace_id``
are simply propagated into each derived estimate; the caller owns persistence.

Design rules (see the stage-4 plan, A.4):

* ranges in, ranges / explicit ``unknown`` out - never a fabricated precise
  number and never a very large sentinel for an open upper bound;
* request volume = daily active users x questions per user per day, monthly
  volume = daily volume x days per month (workdays / calendar days / custom);
* peak QPS = average QPS over the *active window* x a versioned empirical
  peak-factor range, or directly from desensitised access-log statistics when
  available; daily-average QPS is never used as peak QPS;
* first-token P95, full-response P95, generation time, queue wait and request
  residency are separate metrics; the first-token target is never substituted
  into the request-residency formula used for concurrency;
* document scale, text, chunks, tokens, storage and incremental index size are
  estimated from explicit, versioned conversion parameters; sample
  extrapolations are stored separately from manual full-corpus estimates and
  never replace them;
* encrypted / corrupt / failed / unknown-format files are recorded explicitly
  and are never treated as zero;
* the service makes no GPU-throughput / node-count / performance promise.

All tuples accepted as range parameters are ``(lower, upper)`` pairs.  Invalid
inputs (negative, NaN/infinite, inverted range, empty window, zero denominator,
unknown enum) are rejected with :class:`WorkloadProfilingError` (or a Pydantic
``ValidationError`` when a contract input model is invalid).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from app.schemas.common import Confidence, FieldPath, ValueStatus
from app.schemas.company_profile import (
    AnswerLength,
    CompanyProfile,
    Documents,
    LatencyMetric,
    Language,
    RequestConcentration,
    ScaleBasis,
    UpdateFrequency,
    UsagePeriodPattern,
    Workload,
    WorkingDays,
)
from app.schemas.workload_profile import (
    AccessLogStats,
    AccessLogUsageSummary,
    ConcurrencyEstimates,
    DerivedEstimate,
    DocumentAnalysisEstimates,
    DocumentAnalysisInput,
    DocumentEstimates,
    DocumentFailureEstimates,
    DocumentMetric,
    DocumentSamplingStats,
    DocumentSamplingSummary,
    EstimateSource,
    InputFieldRef,
    LatencyEstimates,
    PeakQpsSource,
    RequestVolumeEstimates,
    TokenEstimates,
    ValueRange,
    WorkloadProfileResult,
)

__all__ = [
    "FORMULA_REGISTRY_VERSION",
    "FORMULA_VERSION",
    "CALENDAR_DAYS_PER_MONTH",
    "WORKDAYS_PER_MONTH",
    "WEEKS_PER_MONTH",
    "HOURS_PER_MONTH",
    "UPDATE_FREQUENCY_PER_MONTH",
    "ANSWER_LENGTH_CHARS",
    "PeakFactorEntry",
    "PeakFactorTable",
    "DEFAULT_PEAK_FACTOR_TABLE",
    "LanguageConversion",
    "DocumentConversionParams",
    "DEFAULT_DOCUMENT_CONVERSION_PARAMS",
    "LatencyAssumptionParams",
    "DEFAULT_LATENCY_ASSUMPTION_PARAMS",
    "TokenEstimationParams",
    "DEFAULT_TOKEN_ESTIMATION_PARAMS",
    "WorkloadProfilingError",
    "profile_workload",
    "profile_company_profile",
]


class WorkloadProfilingError(ValueError):
    """Raised when a conversion parameter or low-level input is invalid."""


# ---------------------------------------------------------------------------
# Versions and auditable constants
# ---------------------------------------------------------------------------
FORMULA_REGISTRY_VERSION = "1.0.0"
FORMULA_VERSION = "1.0.0"

CALENDAR_DAYS_PER_MONTH = 365.25 / 12.0  # 30.4375
WORKDAYS_PER_MONTH = 21.75  # planning average; ignores statutory holidays
WEEKS_PER_MONTH = CALENDAR_DAYS_PER_MONTH / 7.0
HOURS_PER_MONTH = CALENDAR_DAYS_PER_MONTH * 24.0  # 730.5
SECONDS_PER_DAY = 86_400.0

#: Number of updates per month per update-frequency option.  ``None`` means the
#: monthly cadence cannot be derived from the profile option alone (explicit
#: unknown instead of a guessed number).
UPDATE_FREQUENCY_PER_MONTH: Mapping[UpdateFrequency, float | None] = {
    UpdateFrequency.STATIC: 0.0,
    UpdateFrequency.MONTHLY: 1.0,
    UpdateFrequency.WEEKLY: WEEKS_PER_MONTH,
    UpdateFrequency.DAILY: CALENDAR_DAYS_PER_MONTH,
    UpdateFrequency.HOURLY: HOURS_PER_MONTH,
    UpdateFrequency.NEAR_REALTIME: None,
    UpdateFrequency.MIXED: None,
    UpdateFrequency.UNKNOWN: None,
}

#: Answer-length presets in Chinese characters (expected answer length).
ANSWER_LENGTH_CHARS: Mapping[AnswerLength, tuple[float, float] | None] = {
    AnswerLength.SHORT: (100.0, 200.0),
    AnswerLength.STANDARD: (300.0, 500.0),
    AnswerLength.DETAILED: (800.0, 1200.0),
    AnswerLength.CUSTOM: None,
    AnswerLength.UNKNOWN: None,
}

# Formula identifiers (all versioned by FORMULA_VERSION unless noted).
FORMULA_DAILY_REQUESTS = "daily_requests_product_v1"
FORMULA_MONTHLY_REQUESTS = "monthly_requests_calendar_v1"
FORMULA_ACTIVE_WINDOW = "active_window_union_v1"
FORMULA_AVERAGE_QPS = "average_qps_active_window_v1"
FORMULA_PEAK_FACTOR = "peak_factor_table_v1"
FORMULA_PEAK_QPS_MANUAL = "peak_qps_from_factor_v1"
FORMULA_PEAK_QPS_LOG = "peak_qps_from_access_log_v1"
FORMULA_LATENCY_TARGET = "latency_target_input_v1"
FORMULA_FIRST_TOKEN_TARGET = "latency_target_first_token_v1"
FORMULA_FULL_RESPONSE_TARGET = "latency_target_full_response_v1"
FORMULA_FIRST_TOKEN_ASSUMPTION = "first_token_assumption_ttft_v1"
FORMULA_GENERATION_DURATION = "generation_duration_from_answer_length_v1"
FORMULA_FULL_RESPONSE_FROM_TTFT = "full_response_from_ttft_generation_v1"
FORMULA_QUEUE_WAIT_INPUT = "queue_wait_input_v1"
FORMULA_QUEUE_WAIT_NOT_PROVIDED = "queue_wait_not_provided_v1"
FORMULA_RESIDENCY_FULL = "residency_from_full_response_v1"
FORMULA_RESIDENCY_FULL_PLUS_QUEUE = "residency_from_full_response_plus_queue_v1"
FORMULA_PEAK_CONCURRENCY = "peak_concurrency_from_peak_residency_v1"
FORMULA_INPUT_TOKENS = "input_tokens_per_request_v1"
FORMULA_OUTPUT_TOKENS = "output_tokens_per_request_v1"
FORMULA_TOTAL_TOKENS = "total_tokens_per_request_v1"
FORMULA_DAILY_INPUT_TOKENS = "daily_input_tokens_from_requests_v1"
FORMULA_DAILY_OUTPUT_TOKENS = "daily_output_tokens_from_requests_v1"
FORMULA_MONTHLY_INPUT_TOKENS = "monthly_input_tokens_from_requests_v1"
FORMULA_MONTHLY_OUTPUT_TOKENS = "monthly_output_tokens_from_requests_v1"
FORMULA_DOC_BASIS_INPUT = "doc_scale_basis_input_v1"
FORMULA_DOC_PAGES_FROM_SIZE = "doc_pages_from_size_v1"
FORMULA_DOC_PAGES_FROM_FILES = "doc_pages_from_files_v1"
FORMULA_DOC_FILES_FROM_PAGES = "doc_files_from_pages_v1"
FORMULA_DOC_SIZE_FROM_PAGES = "doc_size_gb_from_pages_v1"
FORMULA_DOC_TEXT_CHARS = "doc_text_chars_v1"
FORMULA_DOC_CHUNKS = "doc_text_chunks_v1"
FORMULA_DOC_TOKENS = "doc_text_tokens_v1"
FORMULA_DOC_TEXT_STORAGE = "doc_text_storage_bytes_v1"
FORMULA_DOC_VECTOR_RAW = "doc_vector_raw_bytes_v1"
FORMULA_DOC_METADATA = "doc_metadata_bytes_v1"
FORMULA_DOC_INDEX_STORAGE = "doc_index_storage_bytes_v1"
FORMULA_DOC_TOTAL_STORAGE = "doc_total_storage_bytes_v1"
FORMULA_DOC_INCREMENTAL_CHUNKS = "doc_incremental_chunks_per_update_v1"
FORMULA_DOC_MONTHLY_INCREMENTAL_CHUNKS = "doc_monthly_incremental_chunks_v1"
FORMULA_DOC_MONTHLY_INCREMENTAL_TOKENS = "doc_monthly_incremental_tokens_v1"
FORMULA_DOC_MONTHLY_INCREMENTAL_STORAGE = "doc_monthly_incremental_storage_v1"
FORMULA_DOC_SAMPLE_TEXT = "doc_sample_text_extrapolation_v1"
FORMULA_DOC_SAMPLE_CHUNKS = "doc_sample_chunks_extrapolation_v1"
FORMULA_DOC_SAMPLE_TOKENS = "doc_sample_tokens_extrapolation_v1"
FORMULA_DOC_SAMPLE_VECTOR = "doc_sample_vector_raw_extrapolation_v1"
FORMULA_DOC_SAMPLE_TOTAL_STORAGE = "doc_sample_total_storage_extrapolation_v1"
FORMULA_DOC_FAILURE_COUNT = "doc_sampling_failure_count_v1"

# Stage-5 document-analysis extrapolation formulas. They form their own
# versioned block (``document_analysis``) and never replace the stage-4
# manual / document_sampling formulas above.
DOCUMENT_ANALYSIS_FORMULA_VERSION = "1.1.0"
FORMULA_DOC_ANALYSIS_TEXT = "doc_analysis_text_extrapolation_v1"
FORMULA_DOC_ANALYSIS_CHUNKS = "doc_analysis_chunks_extrapolation_v1"
FORMULA_DOC_ANALYSIS_TOKENS = "doc_analysis_tokens_extrapolation_v1"
FORMULA_DOC_ANALYSIS_VECTOR = "doc_analysis_vector_raw_extrapolation_v1"
FORMULA_DOC_ANALYSIS_METADATA = "doc_analysis_metadata_extrapolation_v1"
FORMULA_DOC_ANALYSIS_INDEX = "doc_analysis_index_storage_extrapolation_v1"
FORMULA_DOC_ANALYSIS_TOTAL_STORAGE = "doc_analysis_total_storage_extrapolation_v1"

#: Read-only registry for audit tooling and tests.
FORMULA_REGISTRY: Mapping[str, tuple[str, str]] = {
    "daily_requests": (FORMULA_DAILY_REQUESTS, FORMULA_VERSION),
    "monthly_requests": (FORMULA_MONTHLY_REQUESTS, FORMULA_VERSION),
    "active_window": (FORMULA_ACTIVE_WINDOW, FORMULA_VERSION),
    "average_qps": (FORMULA_AVERAGE_QPS, FORMULA_VERSION),
    "peak_factor": (FORMULA_PEAK_FACTOR, FORMULA_VERSION),
    "peak_qps_manual": (FORMULA_PEAK_QPS_MANUAL, FORMULA_VERSION),
    "peak_qps_access_log": (FORMULA_PEAK_QPS_LOG, FORMULA_VERSION),
    "latency_target": (FORMULA_LATENCY_TARGET, FORMULA_VERSION),
    "first_token_target": (FORMULA_FIRST_TOKEN_TARGET, FORMULA_VERSION),
    "full_response_target": (FORMULA_FULL_RESPONSE_TARGET, FORMULA_VERSION),
    "first_token_assumption": (FORMULA_FIRST_TOKEN_ASSUMPTION, FORMULA_VERSION),
    "generation_duration": (FORMULA_GENERATION_DURATION, FORMULA_VERSION),
    "full_response_from_ttft": (FORMULA_FULL_RESPONSE_FROM_TTFT, FORMULA_VERSION),
    "queue_wait_input": (FORMULA_QUEUE_WAIT_INPUT, FORMULA_VERSION),
    "queue_wait_unknown": (FORMULA_QUEUE_WAIT_NOT_PROVIDED, FORMULA_VERSION),
    "residency_full": (FORMULA_RESIDENCY_FULL, FORMULA_VERSION),
    "residency_full_plus_queue": (FORMULA_RESIDENCY_FULL_PLUS_QUEUE, FORMULA_VERSION),
    "peak_concurrency": (FORMULA_PEAK_CONCURRENCY, FORMULA_VERSION),
    "input_tokens": (FORMULA_INPUT_TOKENS, FORMULA_VERSION),
    "output_tokens": (FORMULA_OUTPUT_TOKENS, FORMULA_VERSION),
    "total_tokens": (FORMULA_TOTAL_TOKENS, FORMULA_VERSION),
    "daily_input_tokens": (FORMULA_DAILY_INPUT_TOKENS, FORMULA_VERSION),
    "daily_output_tokens": (FORMULA_DAILY_OUTPUT_TOKENS, FORMULA_VERSION),
    "monthly_input_tokens": (FORMULA_MONTHLY_INPUT_TOKENS, FORMULA_VERSION),
    "monthly_output_tokens": (FORMULA_MONTHLY_OUTPUT_TOKENS, FORMULA_VERSION),
    "doc_basis_input": (FORMULA_DOC_BASIS_INPUT, FORMULA_VERSION),
    "doc_pages_from_size": (FORMULA_DOC_PAGES_FROM_SIZE, FORMULA_VERSION),
    "doc_pages_from_files": (FORMULA_DOC_PAGES_FROM_FILES, FORMULA_VERSION),
    "doc_files_from_pages": (FORMULA_DOC_FILES_FROM_PAGES, FORMULA_VERSION),
    "doc_size_from_pages": (FORMULA_DOC_SIZE_FROM_PAGES, FORMULA_VERSION),
    "doc_text_chars": (FORMULA_DOC_TEXT_CHARS, FORMULA_VERSION),
    "doc_chunks": (FORMULA_DOC_CHUNKS, FORMULA_VERSION),
    "doc_tokens": (FORMULA_DOC_TOKENS, FORMULA_VERSION),
    "doc_text_storage": (FORMULA_DOC_TEXT_STORAGE, FORMULA_VERSION),
    "doc_vector_raw": (FORMULA_DOC_VECTOR_RAW, FORMULA_VERSION),
    "doc_metadata": (FORMULA_DOC_METADATA, FORMULA_VERSION),
    "doc_index_storage": (FORMULA_DOC_INDEX_STORAGE, FORMULA_VERSION),
    "doc_total_storage": (FORMULA_DOC_TOTAL_STORAGE, FORMULA_VERSION),
    "doc_incremental_chunks": (FORMULA_DOC_INCREMENTAL_CHUNKS, FORMULA_VERSION),
    "doc_monthly_incremental_chunks": (FORMULA_DOC_MONTHLY_INCREMENTAL_CHUNKS, FORMULA_VERSION),
    "doc_monthly_incremental_tokens": (FORMULA_DOC_MONTHLY_INCREMENTAL_TOKENS, FORMULA_VERSION),
    "doc_monthly_incremental_storage": (FORMULA_DOC_MONTHLY_INCREMENTAL_STORAGE, FORMULA_VERSION),
    "doc_sample_text": (FORMULA_DOC_SAMPLE_TEXT, FORMULA_VERSION),
    "doc_sample_chunks": (FORMULA_DOC_SAMPLE_CHUNKS, FORMULA_VERSION),
    "doc_sample_tokens": (FORMULA_DOC_SAMPLE_TOKENS, FORMULA_VERSION),
    "doc_sample_vector": (FORMULA_DOC_SAMPLE_VECTOR, FORMULA_VERSION),
    "doc_sample_total_storage": (FORMULA_DOC_SAMPLE_TOTAL_STORAGE, FORMULA_VERSION),
    "doc_failure_count": (FORMULA_DOC_FAILURE_COUNT, FORMULA_VERSION),
    "doc_analysis_text": (FORMULA_DOC_ANALYSIS_TEXT, DOCUMENT_ANALYSIS_FORMULA_VERSION),
    "doc_analysis_chunks": (FORMULA_DOC_ANALYSIS_CHUNKS, DOCUMENT_ANALYSIS_FORMULA_VERSION),
    "doc_analysis_tokens": (FORMULA_DOC_ANALYSIS_TOKENS, DOCUMENT_ANALYSIS_FORMULA_VERSION),
    "doc_analysis_vector": (FORMULA_DOC_ANALYSIS_VECTOR, DOCUMENT_ANALYSIS_FORMULA_VERSION),
    "doc_analysis_metadata": (FORMULA_DOC_ANALYSIS_METADATA, DOCUMENT_ANALYSIS_FORMULA_VERSION),
    "doc_analysis_index": (FORMULA_DOC_ANALYSIS_INDEX, DOCUMENT_ANALYSIS_FORMULA_VERSION),
    "doc_analysis_total_storage": (
        FORMULA_DOC_ANALYSIS_TOTAL_STORAGE,
        DOCUMENT_ANALYSIS_FORMULA_VERSION,
    ),
}


# ---------------------------------------------------------------------------
# Versioned parameter tables
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PeakFactorEntry:
    lower: float
    upper: float
    rationale: str


@dataclass(frozen=True)
class PeakFactorTable:
    version: str
    entries: Mapping[RequestConcentration, PeakFactorEntry]


DEFAULT_PEAK_FACTOR_TABLE = PeakFactorTable(
    version="1.0.0",
    entries={
        RequestConcentration.UNIFORM: PeakFactorEntry(
            1.0,
            1.2,
            "requests spread across the active window; slight burst allowance",
        ),
        RequestConcentration.MODERATE: PeakFactorEntry(
            1.2,
            2.0,
            "moderate concentration with a visible daily peak",
        ),
        RequestConcentration.HIGH: PeakFactorEntry(
            2.0,
            4.0,
            "strong concentration (e.g. short peak window / bursty usage)",
        ),
    },
)


@dataclass(frozen=True)
class LanguageConversion:
    chars_per_page: tuple[float, float]
    tokens_per_char: tuple[float, float]
    bytes_per_char: tuple[float, float]


_CHINESE = LanguageConversion(
    chars_per_page=(350.0, 700.0),
    tokens_per_char=(0.6, 1.0),
    bytes_per_char=(2.5, 3.0),
)
_ENGLISH = LanguageConversion(
    chars_per_page=(1800.0, 3200.0),
    tokens_per_char=(0.2, 0.35),
    bytes_per_char=(1.0, 1.2),
)
_MIXED = LanguageConversion(
    chars_per_page=(800.0, 1800.0),
    tokens_per_char=(0.35, 0.65),
    bytes_per_char=(1.5, 2.5),
)
_OTHER = LanguageConversion(
    chars_per_page=(600.0, 2500.0),
    tokens_per_char=(0.25, 0.8),
    bytes_per_char=(1.0, 3.0),
)


@dataclass(frozen=True)
class DocumentConversionParams:
    version: str = FORMULA_VERSION
    chinese: LanguageConversion = _CHINESE
    english: LanguageConversion = _ENGLISH
    chinese_english_mixed: LanguageConversion = _MIXED
    other: LanguageConversion = _OTHER
    scan_text_factor: tuple[float, float] = (0.5, 1.0)
    complex_layout_text_factor: tuple[float, float] = (0.7, 1.0)
    chars_per_chunk: tuple[float, float] = (600.0, 1200.0)
    vector_dimension: tuple[float, float] = (768.0, 1536.0)
    vector_bytes_per_dimension: float = 4.0
    index_overhead_ratio: tuple[float, float] = (0.2, 0.6)
    metadata_bytes_per_chunk: tuple[float, float] = (512.0, 2048.0)
    bytes_per_page: tuple[float, float] = (30_000.0, 400_000.0)
    pages_per_file: tuple[float, float] = (1.0, 30.0)

    def language(self, key: str) -> LanguageConversion:
        mapping = {
            "chinese": self.chinese,
            "english": self.english,
            "chinese_english_mixed": self.chinese_english_mixed,
            "other": self.other,
        }
        try:
            return mapping[key]
        except KeyError as exc:  # pragma: no cover - guarded by caller
            raise WorkloadProfilingError(f"unknown language conversion key: {key!r}") from exc


DEFAULT_DOCUMENT_CONVERSION_PARAMS = DocumentConversionParams()


@dataclass(frozen=True)
class LatencyAssumptionParams:
    version: str = FORMULA_VERSION
    ttft_p95_seconds: tuple[float, float] = (0.5, 2.0)
    tokens_per_char: tuple[float, float] = (0.6, 1.0)
    seconds_per_output_token: tuple[float, float] = (0.02, 0.08)


DEFAULT_LATENCY_ASSUMPTION_PARAMS = LatencyAssumptionParams()


@dataclass(frozen=True)
class TokenEstimationParams:
    version: str = FORMULA_VERSION
    system_prompt_tokens: tuple[float, float] = (200.0, 600.0)
    retrieval_context_tokens: tuple[float, float] = (800.0, 3000.0)
    user_question_tokens: tuple[float, float] = (20.0, 120.0)
    answer_tokens_per_char: tuple[float, float] = (0.6, 1.0)
    retry_overhead_factor: tuple[float, float] = (1.0, 1.3)


DEFAULT_TOKEN_ESTIMATION_PARAMS = TokenEstimationParams()


# ---------------------------------------------------------------------------
# Internal range arithmetic
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _R:
    """A planning range with an explicit known flag (bounds may be open)."""

    lower: float | None
    upper: float | None
    known: bool = True


def _unknown_r() -> _R:
    return _R(None, None, False)


def _known_r(lower: float | None, upper: float | None, *, known: bool = True) -> _R:
    if not known:
        return _unknown_r()
    if lower is None and upper is None:
        return _unknown_r()
    return _R(lower, upper, True)


def _require_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WorkloadProfilingError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise WorkloadProfilingError(f"{name} must be finite")
    return number


def _validate_pair(
    value: Sequence[float] | None,
    name: str,
    *,
    allow_zero: bool = True,
    positive_lower: bool = False,
) -> tuple[float, float]:
    if value is None or isinstance(value, (str, bytes)):
        raise WorkloadProfilingError(f"{name} must be a (lower, upper) pair")
    try:
        items = list(value)
    except TypeError as exc:
        raise WorkloadProfilingError(f"{name} must be a (lower, upper) pair") from exc
    if len(items) != 2:
        raise WorkloadProfilingError(f"{name} must contain exactly two bounds")
    lower = _require_finite(items[0], f"{name}.lower")
    upper = _require_finite(items[1], f"{name}.upper")
    if lower < 0 or upper < 0:
        raise WorkloadProfilingError(f"{name} bounds must be non-negative")
    if not allow_zero and lower <= 0:
        raise WorkloadProfilingError(f"{name}.lower must be positive")
    if positive_lower and lower <= 0:
        raise WorkloadProfilingError(f"{name}.lower must be positive")
    if lower > upper:
        raise WorkloadProfilingError(f"{name} lower must not exceed upper")
    return lower, upper


def _r_from_normalized(value: Any) -> _R:
    if value.value_status is ValueStatus.UNKNOWN:
        return _unknown_r()
    lower = float(value.lower) if value.lower is not None else None
    upper = float(value.upper) if value.upper is not None else None
    return _known_r(lower, upper)


def _r_from_estimate(value: DerivedEstimate) -> _R:
    if value.value_status is ValueStatus.UNKNOWN or value.value_range is None:
        return _unknown_r()
    return _known_r(value.value_range.lower, value.value_range.upper)


def _r_pair(value: tuple[float, float]) -> _R:
    return _R(float(value[0]), float(value[1]), True)


def _r_mul(a: _R, b: _R) -> _R:
    if not a.known or not b.known:
        return _unknown_r()
    lower = None if a.lower is None or b.lower is None else a.lower * b.lower
    upper = None if a.upper is None or b.upper is None else a.upper * b.upper
    return _known_r(lower, upper)


def _r_mul_scalar(a: _R, scalar: float) -> _R:
    scalar = _require_finite(scalar, "scalar")
    if scalar < 0:
        raise WorkloadProfilingError("scalar must be non-negative")
    if not a.known:
        return _unknown_r()
    lower = None if a.lower is None else a.lower * scalar
    upper = None if a.upper is None else a.upper * scalar
    return _known_r(lower, upper)


def _r_add(a: _R, b: _R) -> _R:
    if not a.known or not b.known:
        return _unknown_r()
    lower = None if a.lower is None or b.lower is None else a.lower + b.lower
    upper = None if a.upper is None or b.upper is None else a.upper + b.upper
    return _known_r(lower, upper)


def _r_div_scalar(a: _R, scalar: float, name: str = "scalar") -> _R:
    scalar = _require_finite(scalar, name)
    if scalar <= 0:
        raise WorkloadProfilingError(f"zero or negative denominator for {name}")
    if not a.known:
        return _unknown_r()
    lower = None if a.lower is None else a.lower / scalar
    upper = None if a.upper is None else a.upper / scalar
    return _known_r(lower, upper)


def _r_div_ranges(a: _R, b: _R, name: str = "divisor") -> _R:
    if not b.known or b.lower is None or b.upper is None or b.lower <= 0:
        raise WorkloadProfilingError(f"positive lower and upper bounds required for {name}")
    if not a.known:
        return _unknown_r()
    lower = None if a.lower is None else a.lower / b.upper
    upper = None if a.upper is None else a.upper / b.lower
    return _known_r(lower, upper)


# ---------------------------------------------------------------------------
# Estimate / input-reference builders
# ---------------------------------------------------------------------------
def _estimate(
    *,
    metric: str,
    unit: str,
    r: _R,
    formula_id: str,
    formula_version: str = FORMULA_VERSION,
    inputs: Sequence[InputFieldRef] = (),
    assumptions: Sequence[str] = (),
    confidence: Confidence,
    source: EstimateSource,
    snapshot_id: str | None,
    trace_id: str | None,
    unknown_reason: str | None = None,
) -> DerivedEstimate:
    if not r.known or (r.lower is None and r.upper is None):
        extra = list(assumptions)
        if unknown_reason:
            extra.append(unknown_reason)
        return DerivedEstimate(
            metric=metric,
            value_status=ValueStatus.UNKNOWN,
            value_range=None,
            unit=unit,
            formula_id=formula_id,
            formula_version=formula_version,
            input_fields=tuple(inputs),
            assumptions=tuple(extra),
            confidence=confidence,
            source=source,
            snapshot_id=snapshot_id,
            trace_id=trace_id,
        )
    if r.lower is not None and r.lower < 0 or r.upper is not None and r.upper < 0:
        raise WorkloadProfilingError(f"derived estimate {metric!r} would be negative")
    return DerivedEstimate(
        metric=metric,
        value_status=ValueStatus.KNOWN,
        value_range=ValueRange(lower=r.lower, upper=r.upper),
        unit=unit,
        formula_id=formula_id,
        formula_version=formula_version,
        input_fields=tuple(inputs),
        assumptions=tuple(assumptions),
        confidence=confidence,
        source=source,
        snapshot_id=snapshot_id,
        trace_id=trace_id,
    )


def _range_json(r: _R) -> Any:
    if not r.known:
        return None
    return {"lower": r.lower, "upper": r.upper}


def _ref(path: str, r: _R, source: EstimateSource) -> InputFieldRef:
    return InputFieldRef(
        field_path=path,
        value=_range_json(r),
        value_status=ValueStatus.KNOWN if r.known else ValueStatus.UNKNOWN,
        source=source,
    )


def _pair_ref(path: str, pair: tuple[float, float], source: EstimateSource = EstimateSource.ASSUMPTION) -> InputFieldRef:
    return InputFieldRef(
        field_path=path,
        value={"lower": float(pair[0]), "upper": float(pair[1])},
        value_status=ValueStatus.KNOWN,
        source=source,
    )


def _scalar_ref(path: str, value: Any, source: EstimateSource) -> InputFieldRef:
    return InputFieldRef(field_path=path, value=value, value_status=ValueStatus.KNOWN, source=source)


def _unknown_ref(path: str, source: EstimateSource) -> InputFieldRef:
    return InputFieldRef(field_path=path, value=None, value_status=ValueStatus.UNKNOWN, source=source)


def _enum_ref(path: str, value: Any, source: EstimateSource = EstimateSource.MANUAL) -> InputFieldRef:
    raw = value.value if hasattr(value, "value") else value
    status = ValueStatus.UNKNOWN if raw == "unknown" else ValueStatus.KNOWN
    return InputFieldRef(field_path=path, value=raw, value_status=status, source=source)


def _tristate_ref(path: str, value: Any) -> InputFieldRef:
    if value == "unknown":
        return InputFieldRef(
            field_path=path, value="unknown", value_status=ValueStatus.UNKNOWN, source=EstimateSource.MANUAL
        )
    return InputFieldRef(
        field_path=path, value=bool(value), value_status=ValueStatus.KNOWN, source=EstimateSource.MANUAL
    )


def _enum_list_ref(path: str, values: Sequence[Any], source: EstimateSource = EstimateSource.MANUAL) -> InputFieldRef:
    raw = [item.value if hasattr(item, "value") else item for item in values]
    status = ValueStatus.UNKNOWN if raw == ["unknown"] else ValueStatus.KNOWN
    return InputFieldRef(field_path=path, value=raw, value_status=status, source=source)


def _dedupe(items: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return tuple(result)


# ---------------------------------------------------------------------------
# Parameter validation
# ---------------------------------------------------------------------------
def _validate_peak_factor_table(table: PeakFactorTable) -> None:
    if not isinstance(table.version, str) or not table.version.strip():
        raise WorkloadProfilingError("peak factor table version must be non-empty")
    required = (
        RequestConcentration.UNIFORM,
        RequestConcentration.MODERATE,
        RequestConcentration.HIGH,
    )
    for key in required:
        entry = table.entries.get(key)
        if entry is None:
            raise WorkloadProfilingError(f"peak factor table is missing {key.value!r}")
        lower, upper = _validate_pair((entry.lower, entry.upper), f"peak_factor_table.{key.value}")
        if lower <= 0:
            raise WorkloadProfilingError(f"peak factor for {key.value!r} must be positive")
        if not isinstance(entry.rationale, str) or not entry.rationale.strip():
            raise WorkloadProfilingError(f"peak factor rationale for {key.value!r} must be non-empty")


def _validate_language_conversion(value: LanguageConversion, name: str) -> None:
    chars = _validate_pair(value.chars_per_page, f"{name}.chars_per_page")
    tokens = _validate_pair(value.tokens_per_char, f"{name}.tokens_per_char")
    byte_rates = _validate_pair(value.bytes_per_char, f"{name}.bytes_per_char")
    if chars[0] <= 0:
        raise WorkloadProfilingError(f"{name}.chars_per_page.lower must be positive")
    if tokens[0] <= 0:
        raise WorkloadProfilingError(f"{name}.tokens_per_char.lower must be positive")
    if byte_rates[0] <= 0:
        raise WorkloadProfilingError(f"{name}.bytes_per_char.lower must be positive")


def _validate_document_conversion_params(params: DocumentConversionParams) -> None:
    if not isinstance(params.version, str) or not params.version.strip():
        raise WorkloadProfilingError("document conversion params version must be non-empty")
    for name in ("chinese", "english", "chinese_english_mixed", "other"):
        _validate_language_conversion(getattr(params, name), f"document_conversion_params.{name}")
    scan_factor = _validate_pair(
        params.scan_text_factor, "document_conversion_params.scan_text_factor"
    )
    layout_factor = _validate_pair(
        params.complex_layout_text_factor, "document_conversion_params.complex_layout_text_factor"
    )
    if scan_factor[1] > 1.0:
        raise WorkloadProfilingError("document_conversion_params.scan_text_factor.upper must not exceed 1.0")
    if layout_factor[1] > 1.0:
        raise WorkloadProfilingError(
            "document_conversion_params.complex_layout_text_factor.upper must not exceed 1.0"
        )
    _validate_pair(params.chars_per_chunk, "document_conversion_params.chars_per_chunk")
    if params.chars_per_chunk[0] <= 0:
        raise WorkloadProfilingError("chars_per_chunk.lower must be positive")
    _validate_pair(params.vector_dimension, "document_conversion_params.vector_dimension")
    if params.vector_dimension[0] <= 0:
        raise WorkloadProfilingError("vector_dimension.lower must be positive")
    bytes_per_dim = _require_finite(
        params.vector_bytes_per_dimension, "document_conversion_params.vector_bytes_per_dimension"
    )
    if bytes_per_dim <= 0:
        raise WorkloadProfilingError("vector_bytes_per_dimension must be positive")
    _validate_pair(params.index_overhead_ratio, "document_conversion_params.index_overhead_ratio")
    _validate_pair(
        params.metadata_bytes_per_chunk, "document_conversion_params.metadata_bytes_per_chunk"
    )
    _validate_pair(params.bytes_per_page, "document_conversion_params.bytes_per_page")
    if params.bytes_per_page[0] <= 0:
        raise WorkloadProfilingError("bytes_per_page.lower must be positive")
    _validate_pair(params.pages_per_file, "document_conversion_params.pages_per_file")
    if params.pages_per_file[0] <= 0:
        raise WorkloadProfilingError("pages_per_file.lower must be positive")


def _validate_latency_params(params: LatencyAssumptionParams) -> None:
    if not isinstance(params.version, str) or not params.version.strip():
        raise WorkloadProfilingError("latency params version must be non-empty")
    _validate_pair(params.ttft_p95_seconds, "latency_params.ttft_p95_seconds")
    tokens_per_char = _validate_pair(params.tokens_per_char, "latency_params.tokens_per_char")
    seconds_per_token = _validate_pair(
        params.seconds_per_output_token, "latency_params.seconds_per_output_token"
    )
    if tokens_per_char[0] <= 0:
        raise WorkloadProfilingError("latency_params.tokens_per_char.lower must be positive")
    if seconds_per_token[0] <= 0:
        raise WorkloadProfilingError(
            "latency_params.seconds_per_output_token.lower must be positive"
        )


def _validate_token_params(params: TokenEstimationParams) -> None:
    if not isinstance(params.version, str) or not params.version.strip():
        raise WorkloadProfilingError("token params version must be non-empty")
    _validate_pair(params.system_prompt_tokens, "token_params.system_prompt_tokens")
    _validate_pair(params.retrieval_context_tokens, "token_params.retrieval_context_tokens")
    _validate_pair(params.user_question_tokens, "token_params.user_question_tokens")
    _validate_pair(params.answer_tokens_per_char, "token_params.answer_tokens_per_char")
    _validate_pair(params.retry_overhead_factor, "token_params.retry_overhead_factor")
    if params.retry_overhead_factor[0] < 1.0:
        raise WorkloadProfilingError("retry_overhead_factor.lower must be at least 1.0")


# ---------------------------------------------------------------------------
# Small domain helpers
# ---------------------------------------------------------------------------
def _minutes(hhmm: Any) -> int:
    if not isinstance(hhmm, str) or len(hhmm) != 5 or hhmm[2] != ":":
        raise WorkloadProfilingError(f"invalid time of day: {hhmm!r}")
    try:
        hours = int(hhmm[:2])
        minutes = int(hhmm[3:])
    except ValueError as exc:
        raise WorkloadProfilingError(f"invalid time of day: {hhmm!r}") from exc
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise WorkloadProfilingError(f"invalid time of day: {hhmm!r}")
    return hours * 60 + minutes


def _union_minutes(windows: Sequence[Any]) -> int:
    if not windows:
        raise WorkloadProfilingError("at least one time window is required")
    intervals: list[tuple[int, int]] = []
    for window in windows:
        start = _minutes(getattr(window, "start", None))
        end = _minutes(getattr(window, "end", None))
        if start == end:
            raise WorkloadProfilingError("time window must not be empty (start == end)")
        if start < end:
            intervals.append((start, end))
        else:  # crosses midnight
            intervals.append((start, 24 * 60))
            intervals.append((0, end))
    intervals.sort()
    total = 0
    current_start, current_end = intervals[0]
    for start, end in intervals[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            total += current_end - current_start
            current_start, current_end = start, end
    total += current_end - current_start
    if total <= 0:  # pragma: no cover - windows are non-empty
        raise WorkloadProfilingError("active window duration must be positive")
    return total


def _answer_length_ranges(workload: Workload) -> tuple[_R, list[InputFieldRef]]:
    inputs = [_enum_ref("workload.answer_length", workload.answer_length)]
    preset = ANSWER_LENGTH_CHARS[workload.answer_length]
    if workload.answer_length is AnswerLength.CUSTOM:
        custom_source = workload.custom_answer_length_chars
        custom = _r_from_normalized(custom_source) if custom_source is not None else _unknown_r()
        inputs.append(_ref("workload.custom_answer_length_chars", custom, EstimateSource.MANUAL))
        return custom, inputs
    if preset is None:
        return _unknown_r(), inputs
    return _r_pair(preset), inputs


def _ratio_adjust(ratio_r: _R, factor_pair: tuple[float, float]) -> _R:
    """Effective text factor for a share ratio and per-share yield factor."""

    if not ratio_r.known:
        return _unknown_r()
    lower = None
    upper = None
    if ratio_r.upper is not None:
        high_share = min(1.0, max(0.0, ratio_r.upper / 100.0))
        lower = (1.0 - high_share) + high_share * factor_pair[0]
    if ratio_r.lower is not None:
        low_share = min(1.0, max(0.0, ratio_r.lower / 100.0))
        upper = (1.0 - low_share) + low_share * factor_pair[1]
    return _known_r(lower, upper)


def _language_key(documents: Documents) -> str | None:
    langs = {language.value for language in documents.languages}
    if "unknown" in langs:
        return None
    non_unknown = langs - {"unknown"}
    if not non_unknown:
        return None
    if "other" in non_unknown:
        return "other"
    if "chinese_english_mixed" in non_unknown or (
        "chinese" in non_unknown and "english" in non_unknown
    ):
        return "chinese_english_mixed"
    if "chinese" in non_unknown:
        return "chinese"
    if "english" in non_unknown:
        return "english"
    return None


def _sampling_confidence(coverage: float, sampled_pages: int) -> Confidence:
    if coverage >= 0.8 and sampled_pages >= 100:
        return Confidence.HIGH
    if coverage >= 0.3 and sampled_pages >= 30:
        return Confidence.MEDIUM
    return Confidence.LOW


# ---------------------------------------------------------------------------
# Request volume
# ---------------------------------------------------------------------------
def _build_request_volume(
    workload: Workload,
    access_log_stats: AccessLogStats | None,
    custom_working_days: tuple[float, float] | None,
    peak_factor_table: PeakFactorTable,
    snapshot_id: str | None,
    trace_id: str | None,
    warnings: list[str],
) -> RequestVolumeEstimates:
    def mk(
        metric: str,
        unit: str,
        r: _R,
        formula_id: str,
        *,
        inputs: Sequence[InputFieldRef],
        assumptions: Sequence[str] = (),
        confidence: Confidence = Confidence.LOW,
        source: EstimateSource = EstimateSource.DERIVED,
        formula_version: str = FORMULA_VERSION,
        unknown_reason: str | None = None,
    ) -> DerivedEstimate:
        return _estimate(
            metric=metric,
            unit=unit,
            r=r,
            formula_id=formula_id,
            formula_version=formula_version,
            inputs=inputs,
            assumptions=assumptions,
            confidence=confidence,
            source=source,
            snapshot_id=snapshot_id,
            trace_id=trace_id,
            unknown_reason=unknown_reason,
        )

    # -- daily requests ----------------------------------------------------
    dau_r = _r_from_normalized(workload.daily_active_users)
    qpd_r = _r_from_normalized(workload.questions_per_user_per_day)
    daily_r = _r_mul(dau_r, qpd_r)
    daily_inputs = [
        _ref("workload.daily_active_users", dau_r, EstimateSource.MANUAL),
        _ref("workload.questions_per_user_per_day", qpd_r, EstimateSource.MANUAL),
    ]
    daily = mk(
        "daily_requests",
        "requests",
        daily_r,
        FORMULA_DAILY_REQUESTS,
        inputs=daily_inputs,
        assumptions=["每日请求量 = 每日活跃使用人数 × 每人每天提问次数（区间端点分别相乘）。"],
        confidence=Confidence.MEDIUM if daily_r.known else Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="每日活跃人数或每人每天提问次数未知，每日请求量按未知记录（不按 0 计）。",
    )

    # -- monthly requests --------------------------------------------------
    monthly_inputs: list[InputFieldRef] = []
    monthly_days: _R = _unknown_r()
    monthly_assumptions: list[str] = []
    wd = workload.working_days
    monthly_unknown_reason: str | None = None
    if wd is None:
        monthly_inputs.append(_unknown_ref("workload.working_days", EstimateSource.MANUAL))
        monthly_unknown_reason = "未提供工作日/自然日口径，月度请求量按未知记录。"
    else:
        monthly_inputs.append(_enum_ref("workload.working_days", wd))
        if wd is WorkingDays.WORKDAYS:
            monthly_days = _R(WORKDAYS_PER_MONTH, WORKDAYS_PER_MONTH, True)
            monthly_assumptions.append(
                "按月工作日口径：21.75 天/月（规划平均值，忽略法定节假日与调休）。"
            )
        elif wd is WorkingDays.EVERY_DAY:
            monthly_days = _R(CALENDAR_DAYS_PER_MONTH, CALENDAR_DAYS_PER_MONTH, True)
            monthly_assumptions.append("按自然日口径：30.4375 天/月（365.25÷12）。")
        elif wd is WorkingDays.CUSTOM_CALENDAR:
            if custom_working_days is None:
                monthly_inputs.append(
                    _unknown_ref("params.custom_working_days_per_month", EstimateSource.MANUAL)
                )
                monthly_unknown_reason = (
                    "工作口径为自定义日历，但未提供 custom_working_days_per_month，月度请求量按未知记录。"
                )
            else:
                monthly_days = _r_pair(custom_working_days)
                monthly_inputs.append(
                    _pair_ref(
                        "params.custom_working_days_per_month",
                        custom_working_days,
                        EstimateSource.MANUAL,
                    )
                )
                monthly_assumptions.append(
                    f"按自定义日历：每月 {custom_working_days[0]}–{custom_working_days[1]} 天。"
                )
        else:  # pragma: no cover - enum is exhaustive
            monthly_unknown_reason = f"不支持的工作日口径：{wd!r}"
        if workload.working_days_custom is not None:
            monthly_inputs.append(
                _scalar_ref(
                    "workload.working_days_custom",
                    workload.working_days_custom,
                    EstimateSource.MANUAL,
                )
            )
    monthly_inputs.append(_ref("request_volume.daily_requests", daily_r, EstimateSource.DERIVED))
    monthly_r = _r_mul(daily_r, monthly_days)
    monthly = mk(
        "monthly_requests",
        "requests",
        monthly_r,
        FORMULA_MONTHLY_REQUESTS,
        inputs=monthly_inputs,
        assumptions=[*monthly_assumptions, "月度请求量 = 每日请求量 × 每月使用天数（区间端点分别相乘）。"],
        confidence=Confidence.MEDIUM if monthly_r.known else Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason=monthly_unknown_reason
        or "每日请求量或每月使用天数未知，月度请求量按未知记录。",
    )

    # -- active window -----------------------------------------------------
    pattern = workload.main_usage_periods
    active_inputs = [_enum_ref("workload.main_usage_periods", pattern)]
    active_assumptions: list[str] = []
    active_seconds: float | None = None
    active_unknown_reason: str | None = None
    if pattern is UsagePeriodPattern.FIXED_WORK_HOURS:
        windows = workload.fixed_periods or []
        active_inputs.append(
            InputFieldRef(
                field_path="workload.fixed_periods",
                value=[{"start": w.start, "end": w.end} for w in windows],
                value_status=ValueStatus.KNOWN,
                source=EstimateSource.MANUAL,
            )
        )
        active_seconds = float(_union_minutes(windows) * 60)
        active_assumptions.append(
            "主要使用时段按固定时段并集计算（重叠部分去重，支持跨天窗口），平均 QPS 仅在该时段内取平均。"
        )
    elif pattern is UsagePeriodPattern.UNIFORM_ALL_DAY:
        active_seconds = SECONDS_PER_DAY
        active_assumptions.append("主要使用时段按全天 86400 秒计算。")
    elif pattern is UsagePeriodPattern.CLEAR_PEAK:
        if workload.peak_hours is None:  # pragma: no cover - model validator guards
            raise WorkloadProfilingError("peak_hours is required when main_usage_periods=clear_peak")
        active_inputs.append(
            InputFieldRef(
                field_path="workload.peak_hours",
                value={"start": workload.peak_hours.start, "end": workload.peak_hours.end},
                value_status=ValueStatus.KNOWN,
                source=EstimateSource.MANUAL,
            )
        )
        active_seconds = float(_union_minutes([workload.peak_hours]) * 60)
        active_assumptions.append(
            "主要使用时段按高峰窗口计算（保守口径：全天请求量集中在高峰窗口内，忽略窗口内不均匀）。"
        )
    else:
        active_unknown_reason = "主要使用时段不规则且未知，无法确定有效使用秒数，平均 QPS 与峰值 QPS 按未知记录。"

    active_r = _known_r(active_seconds, active_seconds) if active_seconds is not None else _unknown_r()
    active = mk(
        "active_seconds_per_day",
        "seconds",
        active_r,
        FORMULA_ACTIVE_WINDOW,
        inputs=active_inputs,
        assumptions=active_assumptions,
        confidence=Confidence.MEDIUM if active_r.known else Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason=active_unknown_reason or "主要使用时段未知，有效使用秒数按未知记录。",
    )

    # -- average QPS -------------------------------------------------------
    if daily_r.known and active_seconds is not None:
        average_r = _r_div_scalar(daily_r, active_seconds, "active_seconds_per_day")
    else:
        average_r = _unknown_r()
    average_assumptions = [
        *active_assumptions,
        "平均 QPS = 每日请求量 ÷ 主要使用时段秒数；它是时段平均值，不是峰值 QPS，也不用于并发公式。",
    ]
    if pattern is UsagePeriodPattern.CLEAR_PEAK:
        average_assumptions.append(
            "由于使用时段按高峰窗口计算，该平均 QPS 已偏保守；峰值 QPS 仍需乘以峰值系数。"
        )
    average = mk(
        "average_qps",
        "requests_per_second",
        average_r,
        FORMULA_AVERAGE_QPS,
        inputs=[*daily_inputs, _ref("request_volume.active_seconds_per_day", active_r, EstimateSource.DERIVED)],
        assumptions=average_assumptions,
        confidence=Confidence.MEDIUM if average_r.known else Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="每日请求量或主要使用时段秒数未知，平均 QPS 按未知记录（不按 0 计）。",
    )

    # -- peak factor -------------------------------------------------------
    concentration = workload.request_concentration
    factor_assumptions = [
        "峰值系数是经验规划区间（peak_factor_table@" + peak_factor_table.version
        + "），不是本企业实测值；有脱敏访问日志时应优先使用日志峰值。",
    ]
    if concentration is RequestConcentration.UNKNOWN:
        factor_r = _unknown_r()
        factor_entry: PeakFactorEntry | None = None
    else:
        factor_entry = peak_factor_table.entries[concentration]
        factor_r = _R(float(factor_entry.lower), float(factor_entry.upper), True)
        factor_assumptions.append(f"集中程度={concentration.value}：{factor_entry.rationale}。")
        if (
            pattern is UsagePeriodPattern.FIXED_WORK_HOURS
            and concentration is RequestConcentration.UNIFORM
        ):
            factor_assumptions.append(
                "存在固定使用时段且集中程度为 uniform：峰值系数仍按集中程度取值，请结合实际日志校准。"
            )
    peak_factor = mk(
        "peak_factor",
        "ratio",
        factor_r,
        FORMULA_PEAK_FACTOR,
        inputs=[
            _enum_ref("workload.request_concentration", concentration),
            _scalar_ref(
                "params.peak_factor_table.version",
                peak_factor_table.version,
                EstimateSource.ASSUMPTION,
            ),
        ],
        assumptions=factor_assumptions,
        confidence=Confidence.LOW,
        source=EstimateSource.ASSUMPTION,
        formula_version=peak_factor_table.version,
        unknown_reason="请求集中程度未知，无法选择经验峰值系数（不默认按 uniform 处理），峰值 QPS 按未知记录。",
    )

    # -- manual peak QPS ---------------------------------------------------
    manual_peak_r = _r_mul(average_r, factor_r)
    manual_peak_assumptions = [
        "峰值 QPS = 平均 QPS（主要使用时段）× 峰值系数区间；不得用每日平均 QPS 代替峰值 QPS。",
        *factor_assumptions,
    ]
    has_logs = workload.has_access_logs
    if has_logs is True:
        manual_peak_assumptions.append(
            "用户声明已有访问日志但本次未提供统计，当前仍按经验峰值系数估算；导入日志后应改用日志峰值。"
        )
        warnings.append("用户声明已有访问日志但未提供 access_log_stats，峰值 QPS 暂按经验峰值系数估算。")
    elif has_logs == "unknown":
        manual_peak_assumptions.append(
            "是否已有访问日志未知（不视为没有日志）；当前仅按经验峰值系数估算，提供日志后可校准。"
        )
    manual_peak_inputs = [
        _ref("request_volume.average_qps", average_r, EstimateSource.DERIVED),
        _ref("request_volume.peak_factor", factor_r, EstimateSource.ASSUMPTION),
        _tristate_ref("workload.has_access_logs", has_logs),
    ]
    manual_peak = mk(
        "peak_qps_manual",
        "requests_per_second",
        manual_peak_r,
        FORMULA_PEAK_QPS_MANUAL,
        inputs=manual_peak_inputs,
        assumptions=manual_peak_assumptions,
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="平均 QPS 或峰值系数未知，峰值 QPS 按未知记录（不以日均 QPS 代替）。",
    )

    # -- access-log peak (priority when supplied) --------------------------
    access_log_summary: AccessLogUsageSummary | None = None
    if access_log_stats is not None:
        if has_logs is False:
            raise WorkloadProfilingError(
                "access_log_stats was provided but workload.has_access_logs is false"
            )
        if has_logs == "unknown":
            warnings.append(
                "workload.has_access_logs 为 unknown，但提供了访问日志统计；按日志统计计算峰值 QPS。"
            )
        peak_qps_value = access_log_stats.observed_peak_requests / access_log_stats.observed_peak_window_seconds
        log_r = _R(peak_qps_value, peak_qps_value, True)
        if access_log_stats.coverage >= 0.95:
            log_confidence = Confidence.HIGH
        elif access_log_stats.coverage >= 0.6:
            log_confidence = Confidence.MEDIUM
        else:
            log_confidence = Confidence.LOW
        coverage_text = f"{access_log_stats.coverage:.2%}"
        log_assumptions = [
            (
                "峰值 QPS 取自脱敏访问日志统计：observed_peak_requests ÷ observed_peak_window_seconds；"
                f"来源 {access_log_stats.source_name}，统计窗口 {access_log_stats.window_start.isoformat()} ～ "
                f"{access_log_stats.window_end.isoformat()}，峰值窗口 {access_log_stats.observed_peak_window_seconds} 秒，"
                f"覆盖率 {coverage_text}。"
            ),
            "访问日志峰值优先于经验峰值系数；本结果不输出未实测的 GPU 吞吐、节点数或性能承诺。",
        ]
        log_inputs = [
            InputFieldRef(
                field_path="access_log_stats.source_name",
                value=access_log_stats.source_name,
                value_status=ValueStatus.KNOWN,
                source=EstimateSource.ACCESS_LOG,
            ),
            InputFieldRef(
                field_path="access_log_stats.window_start",
                value=access_log_stats.window_start.isoformat(),
                value_status=ValueStatus.KNOWN,
                source=EstimateSource.ACCESS_LOG,
            ),
            InputFieldRef(
                field_path="access_log_stats.window_end",
                value=access_log_stats.window_end.isoformat(),
                value_status=ValueStatus.KNOWN,
                source=EstimateSource.ACCESS_LOG,
            ),
            _scalar_ref(
                "access_log_stats.observed_peak_requests",
                access_log_stats.observed_peak_requests,
                EstimateSource.ACCESS_LOG,
            ),
            _scalar_ref(
                "access_log_stats.observed_peak_window_seconds",
                access_log_stats.observed_peak_window_seconds,
                EstimateSource.ACCESS_LOG,
            ),
            _scalar_ref("access_log_stats.coverage", access_log_stats.coverage, EstimateSource.ACCESS_LOG),
            _tristate_ref("workload.has_access_logs", has_logs),
        ]
        if access_log_stats.total_requests is not None:
            log_inputs.append(
                _scalar_ref(
                    "access_log_stats.total_requests",
                    access_log_stats.total_requests,
                    EstimateSource.ACCESS_LOG,
                )
            )
        selected_peak = mk(
            "peak_qps",
            "requests_per_second",
            log_r,
            FORMULA_PEAK_QPS_LOG,
            inputs=log_inputs,
            assumptions=log_assumptions,
            confidence=log_confidence,
            source=EstimateSource.ACCESS_LOG,
        )
        peak_qps_source = PeakQpsSource.ACCESS_LOG
        access_log_summary = AccessLogUsageSummary(
            used=True,
            source_name=access_log_stats.source_name,
            window_start=access_log_stats.window_start,
            window_end=access_log_stats.window_end,
            coverage=access_log_stats.coverage,
            observed_peak_requests=access_log_stats.observed_peak_requests,
            observed_peak_window_seconds=access_log_stats.observed_peak_window_seconds,
            note=None,
        )
    else:
        selected_peak = manual_peak.model_copy(update={"metric": "peak_qps"})
        peak_qps_source = PeakQpsSource.MANUAL_ESTIMATE
        if has_logs is False:
            access_log_summary = AccessLogUsageSummary(
                used=False, note="has_access_logs=false，未使用访问日志，峰值按经验峰值系数估算。"
            )
        elif has_logs is True:
            access_log_summary = AccessLogUsageSummary(
                used=False, note="声明已有访问日志但未提供 access_log_stats，峰值暂按经验峰值系数估算。"
            )
        elif has_logs == "unknown":
            access_log_summary = AccessLogUsageSummary(
                used=False, note="has_access_logs=unknown，未视为有或没有日志；峰值按经验峰值系数估算。"
            )

    return RequestVolumeEstimates(
        daily_requests=daily,
        monthly_requests=monthly,
        active_seconds_per_day=active,
        average_qps=average,
        peak_factor=peak_factor,
        manual_peak_qps=manual_peak,
        peak_qps=selected_peak,
        peak_qps_source=peak_qps_source,
        access_log=access_log_summary,
    )


# ---------------------------------------------------------------------------
# Latency
# ---------------------------------------------------------------------------
def _build_latency(
    workload: Workload,
    latency_params: LatencyAssumptionParams,
    queue_wait: tuple[float, float] | None,
    snapshot_id: str | None,
    trace_id: str | None,
) -> LatencyEstimates:
    def mk(
        metric: str,
        unit: str,
        r: _R,
        formula_id: str,
        *,
        inputs: Sequence[InputFieldRef],
        assumptions: Sequence[str] = (),
        confidence: Confidence = Confidence.LOW,
        source: EstimateSource = EstimateSource.DERIVED,
        unknown_reason: str | None = None,
    ) -> DerivedEstimate:
        return _estimate(
            metric=metric,
            unit=unit,
            r=r,
            formula_id=formula_id,
            inputs=inputs,
            assumptions=assumptions,
            confidence=confidence,
            source=source,
            snapshot_id=snapshot_id,
            trace_id=trace_id,
            unknown_reason=unknown_reason,
        )

    metric = workload.latency_metric
    metric_value = metric.value
    wait_r = _r_from_normalized(workload.acceptable_wait_time)
    wait_inputs = [
        _ref("workload.acceptable_wait_time", wait_r, EstimateSource.MANUAL),
        _enum_ref("workload.latency_metric", metric),
    ]
    wait_assumptions = [
        f"可接受等待时间为设计目标 P95（秒），口径 latency_metric={metric_value}；"
        "它只代入对应口径（首字或完整回答），不直接作为请求驻留时长。"
    ]
    wait_target = mk(
        "acceptable_wait_p95",
        "seconds",
        wait_r,
        FORMULA_LATENCY_TARGET,
        inputs=wait_inputs,
        assumptions=wait_assumptions,
        confidence=Confidence.MEDIUM if wait_r.known else Confidence.LOW,
        source=EstimateSource.MANUAL,
        unknown_reason="可接受等待时间未知，无法判断设计目标 P95。",
    )

    # Answer length -> output generation duration (planning assumption only).
    answer_r, answer_inputs = _answer_length_ranges(workload)
    gen_params_inputs = [
        _pair_ref("params.latency_assumptions.tokens_per_char", latency_params.tokens_per_char),
        _pair_ref(
            "params.latency_assumptions.seconds_per_output_token",
            latency_params.seconds_per_output_token,
        ),
        _scalar_ref(
            "params.latency_assumptions.version",
            latency_params.version,
            EstimateSource.ASSUMPTION,
        ),
    ]
    gen_assumptions = [
        (
            "输出生成时长 = 期望回答字数 × 每字符输出 Token 数 × 每输出 Token 生成秒数，"
            f"参数为规划假设 latency_assumptions@{latency_params.version}；并非 GPU 吞吐或性能承诺，需 PoC 实测校准。"
        )
    ]
    if answer_r.known:
        generation_r = _r_mul(
            _r_mul(answer_r, _R(*latency_params.tokens_per_char)),
            _R(*latency_params.seconds_per_output_token),
        )
    else:
        generation_r = _unknown_r()
    generation = mk(
        "generation_duration",
        "seconds",
        generation_r,
        FORMULA_GENERATION_DURATION,
        inputs=[*answer_inputs, *gen_params_inputs],
        assumptions=gen_assumptions,
        confidence=Confidence.LOW,
        source=EstimateSource.ASSUMPTION,
        unknown_reason="期望回答长度未知，无法估算输出生成时长。",
    )

    # First-token P95 / full-response P95 by explicit latency metric.
    if metric is LatencyMetric.FIRST_TOKEN:
        first_r = wait_r
        first = mk(
            "first_token_p95",
            "seconds",
            first_r,
            FORMULA_FIRST_TOKEN_TARGET,
            inputs=wait_inputs,
            assumptions=["等待目标口径=首字响应：首字 P95 直接使用可接受等待时间目标区间。"],
            confidence=Confidence.MEDIUM if first_r.known else Confidence.LOW,
            source=EstimateSource.MANUAL,
            unknown_reason="可接受等待时间未知，首字 P95 按未知记录。",
        )
        full_r = _r_add(first_r, generation_r)
        full = mk(
            "full_response_p95",
            "seconds",
            full_r,
            FORMULA_FULL_RESPONSE_FROM_TTFT,
            inputs=[
                _ref("latency.first_token_p95", first_r, EstimateSource.MANUAL),
                _ref("latency.generation_duration", generation_r, EstimateSource.ASSUMPTION),
            ],
            assumptions=[
                "等待目标口径=首字响应：完整回答 P95 = 首字等待目标 + 输出生成时长（规划假设和），"
                "首字目标不直接充当完整回答或请求驻留时长。",
                *gen_assumptions,
            ],
            confidence=Confidence.LOW,
            source=EstimateSource.DERIVED,
            unknown_reason="首字等待目标或输出生成时长未知，完整回答 P95 按未知记录。",
        )
    elif metric is LatencyMetric.FULL_RESPONSE:
        full_r = wait_r
        full = mk(
            "full_response_p95",
            "seconds",
            full_r,
            FORMULA_FULL_RESPONSE_TARGET,
            inputs=wait_inputs,
            assumptions=["等待目标口径=完整回答：完整回答 P95 直接使用可接受等待时间目标区间。"],
            confidence=Confidence.MEDIUM if full_r.known else Confidence.LOW,
            source=EstimateSource.MANUAL,
            unknown_reason="可接受等待时间未知，完整回答 P95 按未知记录。",
        )
        ttft_r = _r_pair(latency_params.ttft_p95_seconds)
        cap_note = "首字 P95 按规划假设区间 TTFT（未单独提供实测值），且不超过完整回答 P95 上限；需实测校准。"
        first_lower = ttft_r.lower
        first_upper = ttft_r.upper
        if full_r.known and full_r.upper is not None:
            if first_lower is not None:
                first_lower = min(first_lower, full_r.upper)
            if first_upper is not None:
                first_upper = min(first_upper, full_r.upper)
            cap_note = (
                "首字 P95 按规划假设区间 TTFT（未单独提供实测值），并按完整回答 P95 上限截断"
                "（首字等待不可能长于完整回答）；需实测校准。"
            )
        first_r = _known_r(first_lower, first_upper)
        first = mk(
            "first_token_p95",
            "seconds",
            first_r,
            FORMULA_FIRST_TOKEN_ASSUMPTION,
            inputs=[
                _pair_ref(
                    "params.latency_assumptions.ttft_p95_seconds",
                    latency_params.ttft_p95_seconds,
                ),
                _scalar_ref(
                    "params.latency_assumptions.version",
                    latency_params.version,
                    EstimateSource.ASSUMPTION,
                ),
                _ref("latency.full_response_p95", full_r, EstimateSource.MANUAL),
            ],
            assumptions=[cap_note],
            confidence=Confidence.LOW,
            source=EstimateSource.ASSUMPTION,
        )
    else:
        first_r = _unknown_r()
        full_r = _unknown_r()
        first = mk(
            "first_token_p95",
            "seconds",
            first_r,
            FORMULA_FIRST_TOKEN_TARGET,
            inputs=wait_inputs,
            assumptions=["时延口径未知，无法把可接受等待时间映射到首字 P95；首字 P95 按未知记录，不猜测口径。"],
            confidence=Confidence.LOW,
            source=EstimateSource.MANUAL,
            unknown_reason="时延口径未知，首字 P95 按未知记录。",
        )
        full = mk(
            "full_response_p95",
            "seconds",
            full_r,
            FORMULA_FULL_RESPONSE_TARGET,
            inputs=wait_inputs,
            assumptions=["时延口径未知，无法把可接受等待时间映射到完整回答 P95；完整回答 P95 按未知记录，不猜测口径。"],
            confidence=Confidence.LOW,
            source=EstimateSource.MANUAL,
            unknown_reason="时延口径未知，完整回答 P95 按未知记录。",
        )

    # Queue wait: only known when explicitly supplied.
    if queue_wait is not None:
        queue_r = _r_pair(queue_wait)
        queue_ref = _pair_ref("params.queue_wait_p95_seconds", queue_wait, EstimateSource.MANUAL)
        queue_wait_est = mk(
            "queue_wait_p95",
            "seconds",
            queue_r,
            FORMULA_QUEUE_WAIT_INPUT,
            inputs=[queue_ref],
            assumptions=["排队等待 P95 由调用方显式提供，作为请求驻留时长的附加项。"],
            confidence=Confidence.MEDIUM,
            source=EstimateSource.MANUAL,
        )
    else:
        queue_r = _unknown_r()
        queue_ref = _unknown_ref("params.queue_wait_p95_seconds", EstimateSource.ASSUMPTION)
        queue_wait_est = mk(
            "queue_wait_p95",
            "seconds",
            queue_r,
            FORMULA_QUEUE_WAIT_NOT_PROVIDED,
            inputs=[queue_ref],
            assumptions=[
                "未提供排队等待 P95：排队等待按未知记录，不按 0 计入；请求驻留时长仅按完整回答 P95 口径，"
                "若实际存在排队，所需并发高于估算。"
            ],
            confidence=Confidence.LOW,
            source=EstimateSource.ASSUMPTION,
            unknown_reason="未提供排队等待 P95，排队等待按未知记录。",
        )

    # Request residency (the duration basis for concurrency).
    if full_r.known and queue_wait is not None:
        residency_r = _r_add(full_r, queue_r)
        residency = mk(
            "request_residency_p95",
            "seconds",
            residency_r,
            FORMULA_RESIDENCY_FULL_PLUS_QUEUE,
            inputs=[
                _ref("latency.full_response_p95", full_r, EstimateSource.DERIVED),
                queue_ref,
                _scalar_ref(
                    "concurrency.duration_basis",
                    "request_residency_p95",
                    EstimateSource.ASSUMPTION,
                ),
            ],
            assumptions=[
                "请求驻留 P95 = 完整回答 P95 + 排队等待 P95；首字等待目标不直接代入请求驻留时长。",
            ],
            confidence=Confidence.MEDIUM if residency_r.known else Confidence.LOW,
            source=EstimateSource.DERIVED,
            unknown_reason="完整回答 P95 或排队等待 P95 未知，请求驻留时长按未知记录。",
        )
    elif full_r.known:
        residency_r = full_r
        residency = mk(
            "request_residency_p95",
            "seconds",
            residency_r,
            FORMULA_RESIDENCY_FULL,
            inputs=[
                _ref("latency.full_response_p95", full_r, EstimateSource.DERIVED),
                queue_ref,
                _scalar_ref(
                    "concurrency.duration_basis",
                    "request_residency_p95",
                    EstimateSource.ASSUMPTION,
                ),
            ],
            assumptions=[
                "未提供排队等待：请求驻留 P95 按完整回答 P95 口径（不包含排队；queue_wait_included=false），"
                "首字等待目标不直接代入请求驻留时长；若存在排队，实际并发需求更高。",
            ],
            confidence=full.confidence,
            source=EstimateSource.DERIVED,
        )
    else:
        residency_r = _unknown_r()
        residency = mk(
            "request_residency_p95",
            "seconds",
            residency_r,
            FORMULA_RESIDENCY_FULL,
            inputs=[
                _ref("latency.full_response_p95", full_r, EstimateSource.DERIVED),
                queue_ref,
            ],
            assumptions=[
                "完整回答 P95 未知：请求驻留 P95 按未知记录，不以首字等待目标替代完整请求驻留时长。"
            ],
            confidence=Confidence.LOW,
            source=EstimateSource.DERIVED,
            unknown_reason="完整回答 P95 未知，请求驻留时长按未知记录。",
        )

    return LatencyEstimates(
        latency_metric=metric_value,
        acceptable_wait_target=wait_target,
        first_token_p95=first,
        full_response_p95=full,
        generation_duration=generation,
        queue_wait_p95=queue_wait_est,
        request_residency_p95=residency,
    )


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------
def _build_concurrency(
    request_volume: RequestVolumeEstimates,
    latency: LatencyEstimates,
    snapshot_id: str | None,
    trace_id: str | None,
) -> ConcurrencyEstimates:
    peak = request_volume.peak_qps
    residency = latency.request_residency_p95
    queue_included = latency.queue_wait_p95.value_status is ValueStatus.KNOWN

    peak_r = (
        _known_r(peak.value_range.lower, peak.value_range.upper) if peak.value_status is ValueStatus.KNOWN else _unknown_r()
    )
    residence_r = (
        _known_r(
            residency.value_range.lower,
            residency.value_range.upper,
        )
        if residency.value_status is ValueStatus.KNOWN
        else _unknown_r()
    )
    concurrency_r = _r_mul(peak_r, residence_r)

    assumptions = [
        "峰值并发请求数 ≈ 峰值 QPS × 请求驻留 P95（秒），采用 Little 定律规划口径；明确不使用每日平均 QPS。",
        "持续时间口径为 request_residency_p95（完整回答 P95"
        + (" + 排队等待 P95" if queue_included else "，未含排队")
        + "）；不将首字响应目标直接代入并发公式。",
        "这是并发请求量规划估算，不是 GPU 吞吐、节点数或端到端性能承诺；PoC 需实测校准。",
    ]
    if not queue_included:
        assumptions.append("排队等待未提供：实际并发需求可能高于估算。")

    if concurrency_r.known:
        if peak.source is EstimateSource.ACCESS_LOG and residency.confidence in (
            Confidence.MEDIUM,
            Confidence.HIGH,
        ):
            confidence = Confidence.MEDIUM
        else:
            confidence = Confidence.LOW
    else:
        confidence = Confidence.LOW

    concurrency = _estimate(
        metric="peak_concurrency",
        unit="requests",
        r=concurrency_r,
        formula_id=FORMULA_PEAK_CONCURRENCY,
        formula_version=FORMULA_VERSION,
        inputs=[
            _ref("request_volume.peak_qps", peak_r, peak.source),
            _ref("latency.request_residency_p95", residence_r, EstimateSource.DERIVED),
            _scalar_ref(
                "concurrency.duration_basis", "request_residency_p95", EstimateSource.ASSUMPTION
            ),
            _scalar_ref("concurrency.uses_daily_average_qps", False, EstimateSource.ASSUMPTION),
        ],
        assumptions=assumptions,
        confidence=confidence,
        source=EstimateSource.DERIVED,
        snapshot_id=snapshot_id,
        trace_id=trace_id,
        unknown_reason="峰值 QPS 或请求驻留 P95 未知，峰值并发按未知记录（不以日均 QPS 或首字目标替代）。",
    )

    return ConcurrencyEstimates(
        peak_concurrency=concurrency,
        duration_basis="request_residency_p95",
        queue_wait_included=queue_included,
        uses_daily_average_qps=False,
        uses_first_token_target_directly=False,
    )


# ---------------------------------------------------------------------------
# Token consumption
# ---------------------------------------------------------------------------
def _build_tokens(
    workload: Workload,
    token_params: TokenEstimationParams,
    request_volume: RequestVolumeEstimates,
    snapshot_id: str | None,
    trace_id: str | None,
) -> TokenEstimates:
    def mk(
        metric: str,
        unit: str,
        r: _R,
        formula_id: str,
        *,
        inputs: Sequence[InputFieldRef],
        assumptions: Sequence[str] = (),
        confidence: Confidence = Confidence.LOW,
        source: EstimateSource = EstimateSource.ASSUMPTION,
        unknown_reason: str | None = None,
    ) -> DerivedEstimate:
        return _estimate(
            metric=metric,
            unit=unit,
            r=r,
            formula_id=formula_id,
            inputs=inputs,
            assumptions=assumptions,
            confidence=confidence,
            source=source,
            snapshot_id=snapshot_id,
            trace_id=trace_id,
            unknown_reason=unknown_reason,
        )

    retry_r = _r_pair(token_params.retry_overhead_factor)
    retry_ref = _pair_ref(
        "params.token_estimation.retry_overhead_factor", token_params.retry_overhead_factor
    )
    base_inputs = [
        _pair_ref("params.token_estimation.system_prompt_tokens", token_params.system_prompt_tokens),
        _pair_ref(
            "params.token_estimation.retrieval_context_tokens",
            token_params.retrieval_context_tokens,
        ),
        _pair_ref(
            "params.token_estimation.user_question_tokens", token_params.user_question_tokens
        ),
        retry_ref,
        _scalar_ref("params.token_estimation.version", token_params.version, EstimateSource.ASSUMPTION),
    ]
    base_input_r = _r_add(
        _r_add(
            _r_pair(token_params.system_prompt_tokens),
            _r_pair(token_params.retrieval_context_tokens),
        ),
        _r_pair(token_params.user_question_tokens),
    )
    input_r = _r_mul(base_input_r, retry_r)
    input_assumptions = [
        (
            "输入 Token/请求 =（系统提示 + 检索上下文 + 用户问题）× 重试开销系数，"
            f"参数为规划假设 token_estimation@{token_params.version}；输入/输出 Token 分开记录，便于成本层分别套用输入、输出单价。"
        ),
        "检索上下文 Token 为规划区间（未指定 top-k/Chunk 数），应结合最终检索配置与实测 Tokenizer 校准。",
    ]
    input_tokens = mk(
        "input_tokens_per_request",
        "tokens",
        input_r,
        FORMULA_INPUT_TOKENS,
        inputs=base_inputs,
        assumptions=input_assumptions,
        confidence=Confidence.LOW,
        source=EstimateSource.ASSUMPTION,
    )

    answer_r, answer_inputs = _answer_length_ranges(workload)
    output_base = _r_mul(answer_r, _r_pair(token_params.answer_tokens_per_char))
    output_r = _r_mul(output_base, retry_r)
    output_tokens = mk(
        "output_tokens_per_request",
        "tokens",
        output_r,
        FORMULA_OUTPUT_TOKENS,
        inputs=[
            *answer_inputs,
            _pair_ref(
                "params.token_estimation.answer_tokens_per_char",
                token_params.answer_tokens_per_char,
            ),
            retry_ref,
            _scalar_ref(
                "params.token_estimation.version", token_params.version, EstimateSource.ASSUMPTION
            ),
        ],
        assumptions=[
            (
                "输出 Token/请求 = 期望回答字数 × 每字符输出 Token 数 × 重试开销系数，"
                f"参数为规划假设 token_estimation@{token_params.version}。"
            ),
            "输出 Token 含重试重复生成的规划余量；重试开销同样计入输入侧。",
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.ASSUMPTION,
        unknown_reason="期望回答长度未知，输出 Token/请求按未知记录。",
    )
    total_r = _r_add(input_r, output_r)
    total_tokens = mk(
        "total_tokens_per_request",
        "tokens",
        total_r,
        FORMULA_TOTAL_TOKENS,
        inputs=[
            _ref("tokens.input_tokens_per_request", input_r, EstimateSource.ASSUMPTION),
            _ref("tokens.output_tokens_per_request", output_r, EstimateSource.ASSUMPTION),
        ],
        assumptions=["总 Token/请求 = 输入 Token/请求 + 输出 Token/请求。"],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="输入或输出 Token/请求未知，总 Token/请求按未知记录。",
    )

    daily_r = _r_from_estimate(request_volume.daily_requests)
    monthly_r = _r_from_estimate(request_volume.monthly_requests)

    def usage(
        metric: str,
        formula_id: str,
        request_r: _R,
        per_request_r: _R,
        request_metric: str,
        request_path: str,
    ) -> DerivedEstimate:
        r = _r_mul(request_r, per_request_r)
        return mk(
            metric,
            "tokens",
            r,
            formula_id,
            inputs=[
                _ref(request_path, request_r, EstimateSource.DERIVED),
                _ref(
                    f"tokens.{request_metric}",
                    per_request_r,
                    EstimateSource.ASSUMPTION,
                ),
            ],
            assumptions=[
                "Token 用量 = 请求量 × 每请求 Token 区间（端点分别相乘），输入/输出分别返回以便套用各自单价。"
            ],
            confidence=Confidence.LOW,
            source=EstimateSource.DERIVED,
            unknown_reason="请求量或每请求 Token 未知，Token 用量按未知记录（不按 0 计）。",
        )

    return TokenEstimates(
        input_tokens_per_request=input_tokens,
        output_tokens_per_request=output_tokens,
        total_tokens_per_request=total_tokens,
        daily_input_tokens=usage(
            "daily_input_tokens",
            FORMULA_DAILY_INPUT_TOKENS,
            daily_r,
            input_r,
            "input_tokens_per_request",
            "request_volume.daily_requests",
        ),
        daily_output_tokens=usage(
            "daily_output_tokens",
            FORMULA_DAILY_OUTPUT_TOKENS,
            daily_r,
            output_r,
            "output_tokens_per_request",
            "request_volume.daily_requests",
        ),
        monthly_input_tokens=usage(
            "monthly_input_tokens",
            FORMULA_MONTHLY_INPUT_TOKENS,
            monthly_r,
            input_r,
            "input_tokens_per_request",
            "request_volume.monthly_requests",
        ),
        monthly_output_tokens=usage(
            "monthly_output_tokens",
            FORMULA_MONTHLY_OUTPUT_TOKENS,
            monthly_r,
            output_r,
            "output_tokens_per_request",
            "request_volume.monthly_requests",
        ),
    )


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------
def _storage_ranges(
    text_r: _R,
    chunks_r: _R,
    language_entry: LanguageConversion | None,
    params: DocumentConversionParams,
) -> tuple[_R, _R, _R, _R, _R]:
    """Return (text_storage, vector_raw, metadata, index, total) ranges."""

    if language_entry is not None:
        text_storage_r = _r_mul(text_r, _R(*language_entry.bytes_per_char))
    else:
        text_storage_r = _unknown_r()
    vector_r = _r_mul_scalar(
        _r_mul(chunks_r, _R(*params.vector_dimension)), params.vector_bytes_per_dimension
    )
    metadata_r = _r_mul(chunks_r, _R(*params.metadata_bytes_per_chunk))
    index_r = _r_mul(vector_r, _R(*params.index_overhead_ratio))
    total_r = _r_add(
        _r_add(text_storage_r, vector_r), _r_add(metadata_r, index_r)
    )
    return text_storage_r, vector_r, metadata_r, index_r, total_r


def _document_analysis_estimates(
    analysis: DocumentAnalysisInput,
    files_r: _R,
    pages_r: _R,
    lang_key: str | None,
    params: DocumentConversionParams,
    snapshot_id: str | None,
    trace_id: str | None,
) -> DocumentAnalysisEstimates:
    """Extrapolate the imported stage-5 analysis into an auditable block.

    The sample's measured chunking/text statistics are scaled by the
    full-corpus file/page ranges from the manual documents profile. The
    interval is widened by the sample coverage and failure ratio, and the
    whole extrapolation becomes ``unknown`` when the sample is unusable
    (no success, chunk basis unknown, coverage too low, or failures >= 50%).
    Nothing here reads or replaces manual or stage-4 sample estimates.
    """

    counts = analysis.counts
    trial = analysis.chunk_trial
    coverage = float(analysis.coverage_ratio)
    selected = counts.selected
    failure_ratio = (counts.failed / selected) if selected else 1.0
    completion_status = (
        "failed"
        if counts.succeeded == 0
        else ("partial_failure" if counts.failed > 0 else "complete")
    )
    base_conf = Confidence(analysis.confidence)
    if (
        completion_status == "failed"
        or selected == 0
        or failure_ratio >= 0.5
        or coverage < 0.1
    ):
        eff_conf = Confidence.LOW
    elif (counts.failed > 0 or coverage < 0.3) and base_conf is Confidence.HIGH:
        eff_conf = Confidence.MEDIUM
    else:
        eff_conf = base_conf
    spread = min(
        0.95,
        0.15
        + 0.6 * (1.0 - coverage)
        + 0.4 * failure_ratio
        + {Confidence.LOW: 0.2, Confidence.MEDIUM: 0.1, Confidence.HIGH: 0.0}[eff_conf],
    )
    usable = (
        trial.basis != "unknown"
        and counts.succeeded > 0
        and trial.sampled_file_count > 0
        and analysis.sample_successful_files > 0
        and completion_status != "failed"
        and failure_ratio < 0.5
        and coverage >= 0.1
    )

    fv = DOCUMENT_ANALYSIS_FORMULA_VERSION
    shared_inputs: list[InputFieldRef] = [
        InputFieldRef(
            field_path="document_analysis.analysis_id",
            value=analysis.analysis_id,
            value_status=ValueStatus.KNOWN,
            source=EstimateSource.MEASURED,
        ),
        _enum_ref(
            "document_analysis.chunk_trial.basis",
            trial.basis,
            EstimateSource.MEASURED,
        ),
        _scalar_ref(
            "document_analysis.counts.selected",
            selected,
            EstimateSource.MEASURED,
        ),
        _scalar_ref(
            "document_analysis.counts.succeeded",
            counts.succeeded,
            EstimateSource.MEASURED,
        ),
        _scalar_ref(
            "document_analysis.counts.failed",
            counts.failed,
            EstimateSource.MEASURED,
        ),
        _scalar_ref(
            "document_analysis.coverage_ratio",
            coverage,
            EstimateSource.MEASURED,
        ),
        _scalar_ref(
            "document_analysis.sample_successful_files",
            analysis.sample_successful_files,
            EstimateSource.MEASURED,
        ),
        _scalar_ref(
            "document_analysis.chunk_trial.sampled_file_count",
            trial.sampled_file_count,
            EstimateSource.MEASURED,
        ),
        _scalar_ref(
            "document_analysis.sample_text_chars",
            float(analysis.sample_text_chars),
            EstimateSource.MEASURED,
        ),
        _scalar_ref(
            "document_analysis.sample_page_count",
            analysis.sample_page_count,
            EstimateSource.MEASURED,
        ),
    ]
    if trial.total_chunks is not None:
        shared_inputs.append(
            _scalar_ref(
                "document_analysis.chunk_trial.total_chunks",
                trial.total_chunks,
                EstimateSource.MEASURED,
            )
        )
    if trial.token_estimate is not None:
        shared_inputs.extend(
            [
                _scalar_ref(
                    "document_analysis.chunk_trial.token_estimate.lower",
                    float(trial.token_estimate.lower),
                    EstimateSource.MEASURED,
                ),
                _scalar_ref(
                    "document_analysis.chunk_trial.token_estimate.upper",
                    float(trial.token_estimate.upper),
                    EstimateSource.MEASURED,
                ),
            ]
        )

    base_assumptions = [
        (
            "本区块由已导入的本地文档分析（analysis_id="
            + analysis.analysis_id
            + "，分析公式 "
            + analysis.analyzer_formula_id
            + "@"
            + analysis.analyzer_formula_version
            + "，表达式："
            + analysis.analyzer_expression
            + "）的样本实测分块/文本统计外推到全量；来源标记为 extrapolated，"
            "与 manual 及旧 document_sampling 区块独立，不覆盖其值。"
        ),
        (
            f"样本覆盖率 {coverage:.0%}，失败文件 {counts.failed}/{selected}，"
            f"综合置信度 {eff_conf.value}；外推区间按覆盖率与失败比例向两侧扩大 "
            f"±{spread:.0%}，是区间而非精确值。"
        ),
        *analysis.analyzer_assumptions,
    ]

    use_files = files_r.known
    file_scale_ref = (
        _ref("derived.file_count", files_r, EstimateSource.DERIVED)
        if use_files
        else (
            _ref("derived.page_count", pages_r, EstimateSource.DERIVED)
            if pages_r.known
            else _unknown_ref("derived.file_count", EstimateSource.DERIVED)
        )
    )
    scale_inputs = [*shared_inputs, file_scale_ref]

    unusable_reason = (
        "文档分析样本不足、偏斜或失败过多（成功率、覆盖率或失败比例不满足外推条件），"
        "该指标按未知记录。"
    )
    if not usable:
        chunks_r = _unknown_r()
        chunk_reason = unusable_reason
    elif use_files:
        mean = trial.total_chunks / trial.sampled_file_count
        chunks_r = _r_mul(
            _R(mean * (1.0 - spread), mean * (1.0 + spread)), files_r
        )
        chunk_reason = None
    elif pages_r.known and analysis.sample_page_count > 0:
        mean = trial.total_chunks / analysis.sample_page_count
        chunks_r = _r_mul(
            _R(mean * (1.0 - spread), mean * (1.0 + spread)), pages_r
        )
        chunk_reason = None
    else:
        chunks_r = _unknown_r()
        chunk_reason = "全量文件数/页数或样本计量基准缺失，分块数无法外推。"

    if not usable:
        tokens_r = _unknown_r()
        token_reason = unusable_reason
    elif trial.token_estimate is None:
        tokens_r = _unknown_r()
        token_reason = "分块试验未提供 token 估算，Token 数按未知记录。"
    else:
        denom = (
            trial.sampled_file_count
            if use_files
            else (
                analysis.sample_page_count
                if pages_r.known and analysis.sample_page_count > 0
                else 0
            )
        )
        if denom <= 0:
            tokens_r = _unknown_r()
            token_reason = "全量文件数/页数或样本计量基准缺失，Token 数无法外推。"
        else:
            low_rate = float(trial.token_estimate.lower) / denom * (1.0 - spread)
            high_rate = float(trial.token_estimate.upper) / denom * (1.0 + spread)
            tokens_r = _r_mul(
                _R(low_rate, high_rate), files_r if use_files else pages_r
            )
            token_reason = None

    if not usable or float(analysis.sample_text_chars) <= 0:
        text_r = _unknown_r()
        text_reason = (
            unusable_reason
            if not usable
            else "样本未测得可用文本，文本量按未知记录（不按 0 计）。"
        )
    elif pages_r.known and analysis.sample_page_count > 0:
        mean = float(analysis.sample_text_chars) / analysis.sample_page_count
        text_r = _r_mul(
            _R(mean * (1.0 - spread), mean * (1.0 + spread)), pages_r
        )
        text_reason = None
    elif files_r.known and analysis.sample_successful_files > 0:
        mean = float(analysis.sample_text_chars) / analysis.sample_successful_files
        text_r = _r_mul(
            _R(mean * (1.0 - spread), mean * (1.0 + spread)), files_r
        )
        text_reason = None
    else:
        text_r = _unknown_r()
        text_reason = "全量文件数/页数或样本计量基准缺失，文本量无法外推。"

    analysis_lang = lang_key or analysis.language_key
    lang_entry = params.language(analysis_lang) if analysis_lang else None
    _, vector_r, metadata_r, index_r, total_r = _storage_ranges(
        text_r, chunks_r, lang_entry, params
    )
    if not chunks_r.known:
        storage_reason = "分块数未知，向量/元数据/索引/总存储按未知记录。"
    elif not text_r.known:
        storage_reason = "文本量未知，文本存储与总存储按未知记录。"
    else:
        storage_reason = None
    storage_assumptions = [
        *base_assumptions,
        (
            "向量存储 = 分块数 × 向量维度区间 × 每维字节数；元数据存储 = 分块数 × "
            "每块元数据字节区间；索引存储 = 向量原始存储 × 索引开销区间；总存储 = "
            "文本存储 + 向量存储 + 元数据存储 + 索引存储；换算使用显式假设参数 "
            "document_conversion_params@" + params.version + "。"
        ),
    ]

    def mk(
        metric: str,
        unit: str,
        r: _R,
        formula_id: str,
        *,
        inputs: Sequence[InputFieldRef],
        assumptions: Sequence[str],
        unknown_reason: str | None = None,
    ) -> DerivedEstimate:
        return _estimate(
            metric=metric,
            unit=unit,
            r=r,
            formula_id=formula_id,
            formula_version=fv,
            inputs=inputs,
            assumptions=assumptions,
            confidence=eff_conf,
            source=EstimateSource.EXTRAPOLATED,
            snapshot_id=snapshot_id,
            trace_id=trace_id,
            unknown_reason=unknown_reason,
        )

    chunk_estimate = mk(
        "chunk_count",
        "chunks",
        chunks_r,
        FORMULA_DOC_ANALYSIS_CHUNKS,
        inputs=scale_inputs,
        assumptions=base_assumptions,
        unknown_reason=chunk_reason,
    )
    return DocumentAnalysisEstimates(
        analysis_id=analysis.analysis_id,
        analysis_trace_id=analysis.analysis_trace_id,
        snapshot_id=snapshot_id,
        trace_id=trace_id,
        analyzer_formula_id=analysis.analyzer_formula_id,
        analyzer_formula_version=analysis.analyzer_formula_version,
        coverage_ratio=analysis.coverage_ratio,
        confidence=eff_conf,
        completion_status=completion_status,
        chunk_count=chunk_estimate,
        token_count=mk(
            "token_count",
            "tokens",
            tokens_r,
            FORMULA_DOC_ANALYSIS_TOKENS,
            inputs=scale_inputs,
            assumptions=base_assumptions,
            unknown_reason=token_reason,
        ),
        text_characters=mk(
            "text_characters",
            "chars",
            text_r,
            FORMULA_DOC_ANALYSIS_TEXT,
            inputs=scale_inputs,
            assumptions=base_assumptions,
            unknown_reason=text_reason,
        ),
        vector_raw_storage_bytes=mk(
            "vector_raw_storage_bytes",
            "bytes",
            vector_r,
            FORMULA_DOC_ANALYSIS_VECTOR,
            inputs=scale_inputs,
            assumptions=storage_assumptions,
            unknown_reason=storage_reason,
        ),
        metadata_storage_bytes=mk(
            "metadata_storage_bytes",
            "bytes",
            metadata_r,
            FORMULA_DOC_ANALYSIS_METADATA,
            inputs=scale_inputs,
            assumptions=storage_assumptions,
            unknown_reason=storage_reason,
        ),
        index_storage_bytes=mk(
            "index_storage_bytes",
            "bytes",
            index_r,
            FORMULA_DOC_ANALYSIS_INDEX,
            inputs=scale_inputs,
            assumptions=storage_assumptions,
            unknown_reason=storage_reason,
        ),
        total_storage_bytes=mk(
            "total_storage_bytes",
            "bytes",
            total_r,
            FORMULA_DOC_ANALYSIS_TOTAL_STORAGE,
            inputs=scale_inputs,
            assumptions=storage_assumptions,
            unknown_reason=storage_reason,
        ),
    )


def _build_documents(
    documents: Documents | None,
    sampling: DocumentSamplingStats | None,
    params: DocumentConversionParams,
    snapshot_id: str | None,
    trace_id: str | None,
    warnings: list[str],
    analysis: DocumentAnalysisInput | None = None,
) -> tuple[DocumentEstimates, DocumentAnalysisEstimates | None]:
    def mk(
        metric: str,
        unit: str,
        r: _R,
        formula_id: str,
        *,
        inputs: Sequence[InputFieldRef],
        assumptions: Sequence[str] = (),
        confidence: Confidence = Confidence.LOW,
        source: EstimateSource = EstimateSource.DERIVED,
        unknown_reason: str | None = None,
    ) -> DerivedEstimate:
        return _estimate(
            metric=metric,
            unit=unit,
            r=r,
            formula_id=formula_id,
            inputs=inputs,
            assumptions=assumptions,
            confidence=confidence,
            source=source,
            snapshot_id=snapshot_id,
            trace_id=trace_id,
            unknown_reason=unknown_reason,
        )

    conversion_assumptions = [
        (
            "按显式换算参数 document_conversion_params@"
            + params.version
            + " 的规划假设区间换算；未经本企业样本校验的换算置信度低，需用文档采样校准。"
        )
    ]

    # -- manual scale: total_size / file_count / page_count ----------------
    if documents is None:
        no_docs_inputs = [_unknown_ref("documents", EstimateSource.MANUAL)]
        base_reason = "未提供文档画像（documents），无法估算文档容量、文件数或页数。"
        size_r = pages_r = files_r = _unknown_r()
        size_inputs = pages_inputs = files_inputs = no_docs_inputs
        size_assumptions = pages_assumptions = files_assumptions = [base_reason]
        size_formula = pages_formula = files_formula = FORMULA_DOC_BASIS_INPUT
        size_source = pages_source = files_source = EstimateSource.MANUAL
        size_conf = pages_conf = files_conf = Confidence.LOW
    else:
        basis = documents.scale_basis
        basis_ref = _enum_ref("documents.scale_basis", basis)
        size_r = pages_r = files_r = _unknown_r()
        size_inputs = pages_inputs = files_inputs = [basis_ref]
        size_assumptions = pages_assumptions = files_assumptions = []
        size_formula = pages_formula = files_formula = FORMULA_DOC_BASIS_INPUT
        size_source = pages_source = files_source = EstimateSource.DERIVED
        size_conf = pages_conf = files_conf = Confidence.LOW
        fields: dict[str, tuple[_R, InputFieldRef, str]] = {}
        if basis is ScaleBasis.TOTAL_SIZE and documents.document_total_size is not None:
            fields["size"] = (
                _r_from_normalized(documents.document_total_size),
                _ref(
                    "documents.document_total_size",
                    _r_from_normalized(documents.document_total_size),
                    EstimateSource.MANUAL,
                ),
                "GB",
            )
        elif basis is ScaleBasis.FILE_COUNT and documents.file_count_range is not None:
            fields["files"] = (
                _r_from_normalized(documents.file_count_range),
                _ref(
                    "documents.file_count_range",
                    _r_from_normalized(documents.file_count_range),
                    EstimateSource.MANUAL,
                ),
                "files",
            )
        elif basis is ScaleBasis.PAGE_COUNT and documents.page_count_range is not None:
            fields["pages"] = (
                _r_from_normalized(documents.page_count_range),
                _ref(
                    "documents.page_count_range",
                    _r_from_normalized(documents.page_count_range),
                    EstimateSource.MANUAL,
                ),
                "pages",
            )

        ppf = _R(*params.pages_per_file)
        bpp = _R(*params.bytes_per_page)
        ppf_ref = _pair_ref("params.document_conversion.pages_per_file", params.pages_per_file)
        bpp_ref = _pair_ref("params.document_conversion.bytes_per_page", params.bytes_per_page)
        basis_required_reason = {
            ScaleBasis.UNKNOWN: "文档规模表达方式未知，无法确定基准量，文档容量/文件数/页数按未知记录。",
            ScaleBasis.TOTAL_SIZE: "文档总容量缺失或未知，无法换算页数与文件数。",
            ScaleBasis.FILE_COUNT: "文件数量缺失或未知，无法换算页数与文档容量。",
            ScaleBasis.PAGE_COUNT: "页数缺失或未知，无法换算文件数与文档容量。",
        }

        if "size" in fields:
            size_r, size_field_ref, _ = fields["size"]
            size_inputs = [basis_ref, size_field_ref]
            size_assumptions = ["文档总容量来自手工估算区间（GB，1 TB = 1024 GB）。"]
            size_formula, size_source, size_conf = FORMULA_DOC_BASIS_INPUT, EstimateSource.MANUAL, Confidence.MEDIUM

            pages_r = _r_div_ranges(_r_mul_scalar(size_r, 1024.0**3), bpp, "bytes_per_page")
            pages_formula, pages_source, pages_conf = FORMULA_DOC_PAGES_FROM_SIZE, EstimateSource.DERIVED, Confidence.LOW
            pages_inputs = [basis_ref, size_field_ref, bpp_ref]
            pages_assumptions = [
                "页数 = 文档总容量（字节）÷ 每页二进制大小区间；每页大小是规划假设，需样本校准。",
                *conversion_assumptions,
            ]
            files_r = _r_div_ranges(pages_r, ppf, "pages_per_file")
            files_formula, files_source, files_conf = FORMULA_DOC_FILES_FROM_PAGES, EstimateSource.DERIVED, Confidence.LOW
            files_inputs = [
                basis_ref,
                size_field_ref,
                bpp_ref,
                ppf_ref,
                _ref("derived.page_count", pages_r, EstimateSource.DERIVED),
            ]
            files_assumptions = [
                "文件数 = 页数 ÷ 每文件页数区间（由容量换算出的页数再换算）；需样本校准。",
                *conversion_assumptions,
            ]
        elif "files" in fields:
            files_r, files_field_ref, _ = fields["files"]
            files_inputs = [basis_ref, files_field_ref]
            files_assumptions = ["文件数量来自手工估算区间。"]
            files_formula, files_source, files_conf = FORMULA_DOC_BASIS_INPUT, EstimateSource.MANUAL, Confidence.MEDIUM

            pages_r = _r_mul(files_r, ppf)
            pages_formula, pages_source, pages_conf = FORMULA_DOC_PAGES_FROM_FILES, EstimateSource.DERIVED, Confidence.LOW
            pages_inputs = [basis_ref, files_field_ref, ppf_ref]
            pages_assumptions = [
                "页数 = 文件数 × 每文件页数区间；每文件页数为规划假设，需样本校准。",
                *conversion_assumptions,
            ]
            size_r = _r_div_scalar(_r_mul(pages_r, bpp), 1024.0**3, "bytes_to_gb")
            size_formula, size_source, size_conf = FORMULA_DOC_SIZE_FROM_PAGES, EstimateSource.DERIVED, Confidence.LOW
            size_inputs = [
                basis_ref,
                files_field_ref,
                ppf_ref,
                bpp_ref,
                _ref("derived.page_count", pages_r, EstimateSource.DERIVED),
            ]
            size_assumptions = [
                "文档总容量（GB）= 页数 × 每页二进制大小区间 ÷ 1024³；非实测值，需样本校准。",
                *conversion_assumptions,
            ]
        elif "pages" in fields:
            pages_r, pages_field_ref, _ = fields["pages"]
            pages_inputs = [basis_ref, pages_field_ref]
            pages_assumptions = ["总页数来自手工估算区间。"]
            pages_formula, pages_source, pages_conf = FORMULA_DOC_BASIS_INPUT, EstimateSource.MANUAL, Confidence.MEDIUM

            files_r = _r_div_ranges(pages_r, ppf, "pages_per_file")
            files_formula, files_source, files_conf = FORMULA_DOC_FILES_FROM_PAGES, EstimateSource.DERIVED, Confidence.LOW
            files_inputs = [basis_ref, pages_field_ref, ppf_ref]
            files_assumptions = [
                "文件数 = 页数 ÷ 每文件页数区间；每文件页数为规划假设，需样本校准。",
                *conversion_assumptions,
            ]
            size_r = _r_div_scalar(_r_mul(pages_r, bpp), 1024.0**3, "bytes_to_gb")
            size_formula, size_source, size_conf = FORMULA_DOC_SIZE_FROM_PAGES, EstimateSource.DERIVED, Confidence.LOW
            size_inputs = [basis_ref, pages_field_ref, bpp_ref]
            size_assumptions = [
                "文档总容量（GB）= 页数 × 每页二进制大小区间 ÷ 1024³；非实测值，需样本校准。",
                *conversion_assumptions,
            ]
        else:
            reason = basis_required_reason.get(basis, "文档规模基准量未知，无法估算。")
            all_inputs = [basis_ref]
            size_inputs = pages_inputs = files_inputs = all_inputs
            size_assumptions = pages_assumptions = files_assumptions = [reason]
            size_formula = pages_formula = files_formula = FORMULA_DOC_BASIS_INPUT
            size_source = pages_source = files_source = EstimateSource.MANUAL

    size_base_estimate = mk(
        "total_size_gb",
        "GB",
        size_r,
        size_formula,
        inputs=size_inputs,
        assumptions=size_assumptions,
        confidence=size_conf if size_r.known else Confidence.LOW,
        source=size_source,
        unknown_reason="文档总容量未知，按未知记录（不按 0 计，也不用极大值代替）。",
    )
    pages_base_estimate = mk(
        "page_count",
        "pages",
        pages_r,
        pages_formula,
        inputs=pages_inputs,
        assumptions=pages_assumptions,
        confidence=pages_conf if pages_r.known else Confidence.LOW,
        source=pages_source,
        unknown_reason="总页数未知，按未知记录（不按 0 计）。",
    )
    files_base_estimate = mk(
        "file_count",
        "files",
        files_r,
        files_formula,
        inputs=files_inputs,
        assumptions=files_assumptions,
        confidence=files_conf if files_r.known else Confidence.LOW,
        source=files_source,
        unknown_reason="文件数未知，按未知记录（不按 0 计）。",
    )

    # -- language / text / chunks / tokens / storage (manual) --------------
    lang_key = _language_key(documents) if documents is not None else None
    lang_entry: LanguageConversion | None = params.language(lang_key) if lang_key else None
    if documents is not None:
        lang_input = _enum_list_ref("documents.languages", documents.languages)
        scan_r = _r_from_normalized(documents.scan_ratio)
        table_r = _r_from_normalized(documents.table_ratio)
        scan_input = _ref("documents.scan_ratio", scan_r, EstimateSource.MANUAL)
        table_input = _ref("documents.table_ratio", table_r, EstimateSource.MANUAL)
        text_inputs_common: list[InputFieldRef] = [
            _enum_ref("documents.scale_basis", documents.scale_basis),
            _ref("derived.page_count", pages_r, pages_source),
            lang_input,
            scan_input,
            table_input,
        ]
        if lang_key is not None:
            entry_for_ref = params.language(lang_key)
            text_inputs_common.extend(
                [
                    _pair_ref(
                        f"params.document_conversion.{lang_key}.chars_per_page",
                        entry_for_ref.chars_per_page,
                    ),
                    _pair_ref(
                        "params.document_conversion.scan_text_factor",
                        params.scan_text_factor,
                    ),
                    _pair_ref(
                        "params.document_conversion.complex_layout_text_factor",
                        params.complex_layout_text_factor,
                    ),
                ]
            )
    else:
        scan_r = table_r = _unknown_r()
        text_inputs_common = [_unknown_ref("documents", EstimateSource.MANUAL)]

    text_r = _unknown_r()
    text_reason = "文档文本量按未知记录。"
    text_assumptions = [*conversion_assumptions]
    if documents is None:
        text_reason = "未提供文档画像（documents），文本量按未知记录。"
    elif not pages_r.known:
        text_reason = "全量页数未知，无法换算文本量，按未知记录。"
    elif lang_key is None:
        text_reason = (
            "主要语言未知（documents.languages=unknown），无法可靠选择中文/英文/混合换算参数，"
            "文本量、Chunk、Token 按未知记录。"
        )
    elif not scan_r.known:
        text_reason = "扫描件/图片占比未知，无法可靠换算文本量（不按 0 计），文本量按未知记录。"
    elif not table_r.known:
        text_reason = "表格/复杂版面占比未知，无法可靠换算文本量（不按 0 计），文本量按未知记录。"
    else:
        assert lang_entry is not None
        scan_factor_r = _ratio_adjust(scan_r, params.scan_text_factor)
        table_factor_r = _ratio_adjust(table_r, params.complex_layout_text_factor)
        combined_factor_r = _r_mul(scan_factor_r, table_factor_r)
        text_r = _r_mul(_r_mul(pages_r, _R(*lang_entry.chars_per_page)), combined_factor_r)
        text_assumptions.append(
            "文本字符数 = 全量页数 × 每页字符数（按主要语言参数）× 扫描件文本折减系数 × 表格/复杂版面折减系数；"
            "扫描件 OCR 文本可能少于原版面文字，扫描件/复杂版面占比未知时不外推。"
        )
    text_estimate = mk(
        "text_characters",
        "characters",
        text_r,
        FORMULA_DOC_TEXT_CHARS,
        inputs=text_inputs_common,
        assumptions=text_assumptions,
        confidence=(
            Confidence.MEDIUM
            if text_r.known and pages_formula == FORMULA_DOC_BASIS_INPUT and documents is not None
            else Confidence.LOW
        ),
        source=EstimateSource.DERIVED,
        unknown_reason=text_reason,
    )

    chunks_r = _unknown_r()
    if text_r.known:
        chunks_r = _r_div_ranges(text_r, _R(*params.chars_per_chunk), "chars_per_chunk")
    chunks_estimate = mk(
        "chunk_count",
        "chunks",
        chunks_r,
        FORMULA_DOC_CHUNKS,
        inputs=[
            _ref("derived.text_characters", text_r, EstimateSource.DERIVED),
            _pair_ref("params.document_conversion.chars_per_chunk", params.chars_per_chunk),
        ],
        assumptions=[
            "Chunk 数 = 文本字符数 ÷ 每 Chunk 字符数区间（planning 假设）；未计 Chunk 重叠与表格/标题切分修正，"
            f"参数 document_conversion_params@{params.version}。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="文本量未知，Chunk 数按未知记录（不按 0 计）。",
    )

    tokens_r = _unknown_r()
    if lang_entry is not None:
        tokens_r = _r_mul(text_r, _R(*lang_entry.tokens_per_char))
    tokens_inputs: list[InputFieldRef] = [
        _ref("derived.text_characters", text_r, EstimateSource.DERIVED)
    ]
    if lang_key is not None:
        tokens_inputs.append(
            _pair_ref(
                f"params.document_conversion.{lang_key}.tokens_per_char",
                params.language(lang_key).tokens_per_char,
            )
        )
    tokens_estimate = mk(
        "token_count",
        "tokens",
        tokens_r,
        FORMULA_DOC_TOKENS,
        inputs=tokens_inputs,
        assumptions=[
            "Token 数 = 文本字符数 × 每字符 Token 数区间（按主要语言参数）；不同 Tokenizer 会有偏差，需实测校准，"
            f"参数 document_conversion_params@{params.version}。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="文本量或语言 Token 参数未知，Token 数按未知记录（不按 0 计）。",
    )

    text_storage_r = vector_r = metadata_r = index_r = total_storage_r = _unknown_r()
    if lang_entry is not None:
        text_storage_r = _r_mul(text_r, _R(*lang_entry.bytes_per_char))
    vector_r = _r_mul_scalar(
        _r_mul(chunks_r, _R(*params.vector_dimension)), params.vector_bytes_per_dimension
    )
    metadata_r = _r_mul(chunks_r, _R(*params.metadata_bytes_per_chunk))
    index_r = _r_mul(vector_r, _R(*params.index_overhead_ratio))
    total_storage_r = _r_add(_r_add(text_storage_r, vector_r), _r_add(metadata_r, index_r))

    text_storage_inputs: list[InputFieldRef] = [
        _ref("derived.text_characters", text_r, EstimateSource.DERIVED)
    ]
    if lang_key is not None:
        text_storage_inputs.append(
            _pair_ref(
                f"params.document_conversion.{lang_key}.bytes_per_char",
                params.language(lang_key).bytes_per_char,
            )
        )
    text_storage_estimate = mk(
        "text_storage_bytes",
        "bytes",
        text_storage_r,
        FORMULA_DOC_TEXT_STORAGE,
        inputs=text_storage_inputs,
        assumptions=[
            "原文文本存储 = 文本字符数 × 每字符 UTF-8 字节数（按主要语言参数）；为单副本原文文本，不含文件系统/副本开销。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="文本量或语言字节参数未知，原文文本存储按未知记录。",
    )
    vector_estimate = mk(
        "vector_raw_storage_bytes",
        "bytes",
        vector_r,
        FORMULA_DOC_VECTOR_RAW,
        inputs=[
            _ref("derived.chunk_count", chunks_r, EstimateSource.DERIVED),
            _pair_ref("params.document_conversion.vector_dimension", params.vector_dimension),
            _scalar_ref(
                "params.document_conversion.vector_bytes_per_dimension",
                params.vector_bytes_per_dimension,
                EstimateSource.ASSUMPTION,
            ),
        ],
        assumptions=[
            "原始向量字节数 = Chunk 数 × 向量维度区间 × 每维字节数；不含索引、原文、元数据、副本与临时空间。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="Chunk 数未知，原始向量字节数按未知记录（不按 0 计）。",
    )
    metadata_estimate = mk(
        "metadata_storage_bytes",
        "bytes",
        metadata_r,
        FORMULA_DOC_METADATA,
        inputs=[
            _ref("derived.chunk_count", chunks_r, EstimateSource.DERIVED),
            _pair_ref(
                "params.document_conversion.metadata_bytes_per_chunk",
                params.metadata_bytes_per_chunk,
            ),
        ],
        assumptions=[
            "元数据存储 = Chunk 数 × 每 Chunk 元数据字节区间（来源、权限、时间等规划假设）；不含数据库行/索引开销。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="Chunk 数未知，元数据存储按未知记录。",
    )
    index_estimate = mk(
        "index_storage_bytes",
        "bytes",
        index_r,
        FORMULA_DOC_INDEX_STORAGE,
        inputs=[
            _ref("derived.vector_raw_storage_bytes", vector_r, EstimateSource.DERIVED),
            _pair_ref(
                "params.document_conversion.index_overhead_ratio", params.index_overhead_ratio
            ),
        ],
        assumptions=[
            "向量索引额外开销 = 原始向量字节数 × 索引开销比例区间（ANN 图/列表等规划假设）；与原始向量分开列出，不重复计入。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="原始向量字节数未知，索引存储按未知记录。",
    )
    total_storage_estimate = mk(
        "total_storage_bytes",
        "bytes",
        total_storage_r,
        FORMULA_DOC_TOTAL_STORAGE,
        inputs=[
            _ref("derived.text_storage_bytes", text_storage_r, EstimateSource.DERIVED),
            _ref("derived.vector_raw_storage_bytes", vector_r, EstimateSource.DERIVED),
            _ref("derived.metadata_storage_bytes", metadata_r, EstimateSource.DERIVED),
            _ref("derived.index_storage_bytes", index_r, EstimateSource.DERIVED),
        ],
        assumptions=[
            "总存储 = 原文文本存储 + 原始向量 + 元数据 + 向量索引额外开销，单副本线性估算；"
            "不含临时空间、备份/高可用副本、压缩收益与对象存储 overhead。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="任一存储分项未知，总存储按未知记录（不按 0 计）。",
    )

    # -- incremental indexing ----------------------------------------------
    if documents is not None:
        scale_r = _r_from_normalized(documents.update_scale)
        scale_input = _ref("documents.update_scale", scale_r, EstimateSource.MANUAL)
        freq = documents.update_frequency
        freq_input = _enum_ref("documents.update_frequency", freq)
        updates_value = UPDATE_FREQUENCY_PER_MONTH.get(freq)
        updates_r = (
            _known_r(updates_value, updates_value) if updates_value is not None else _unknown_r()
        )
        freq_details_inputs: list[InputFieldRef] = []
        if documents.update_frequency_details is not None:
            freq_details_inputs.append(
                InputFieldRef(
                    field_path="documents.update_frequency_details",
                    value=list(documents.update_frequency_details),
                    value_status=ValueStatus.KNOWN,
                    source=EstimateSource.MANUAL,
                )
            )
        updates_ref = (
            _scalar_ref(
                "assumptions.update_frequency_per_month",
                updates_value,
                EstimateSource.ASSUMPTION,
            )
            if updates_value is not None
            else _unknown_ref("assumptions.update_frequency_per_month", EstimateSource.ASSUMPTION)
        )
        scale_frac_r = _r_div_scalar(scale_r, 100.0, "percent_to_fraction") if scale_r.known else _unknown_r()
        scale_frac_ref = _ref("derived.update_share_fraction", scale_frac_r, EstimateSource.DERIVED)
    else:
        scale_r = scale_frac_r = updates_r = _unknown_r()
        scale_input = _unknown_ref("documents.update_scale", EstimateSource.MANUAL)
        freq_input = _unknown_ref("documents.update_frequency", EstimateSource.MANUAL)
        updates_value = None
        updates_ref = _unknown_ref("assumptions.update_frequency_per_month", EstimateSource.ASSUMPTION)
        scale_frac_ref = _unknown_ref("derived.update_share_fraction", EstimateSource.DERIVED)
        freq_details_inputs = []

    incremental_per_update_r = _r_mul(chunks_r, scale_frac_r)
    incremental_per_update = mk(
        "incremental_chunks_per_update",
        "chunks",
        incremental_per_update_r,
        FORMULA_DOC_INCREMENTAL_CHUNKS,
        inputs=[
            _ref("derived.chunk_count", chunks_r, EstimateSource.DERIVED),
            scale_input,
            _scalar_ref(
                "documents.update_scale_rule",
                "share of corpus replaced per update",
                EstimateSource.MANUAL,
            ),
        ],
        assumptions=[
            "每次更新 Chunk 数 = 全量 Chunk 数 × 每次更新规模占比（占全量比例）线性换算；"
            "不含删除/重嵌入造成的重复写入与版本保留。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="Chunk 数或每次更新规模未知，每次更新 Chunk 数按未知记录。",
    )

    monthly_chunks_r = _r_mul(incremental_per_update_r, updates_r) if updates_r.known else _unknown_r()
    monthly_chunks = mk(
        "monthly_incremental_chunks",
        "chunks",
        monthly_chunks_r,
        FORMULA_DOC_MONTHLY_INCREMENTAL_CHUNKS,
        inputs=[
            _ref("derived.incremental_chunks_per_update", incremental_per_update_r, EstimateSource.DERIVED),
            freq_input,
            updates_ref,
            *freq_details_inputs,
        ],
        assumptions=[
            "月增量 Chunk 数 = 每次更新 Chunk 数 × 每月更新次数；static 明确为 0，near_realtime/mixed/unknown 无法确定月更新次数时返回未知。",
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="每次更新 Chunk 数或每月更新次数未知，月增量 Chunk 数按未知记录（不按 0 计）。",
    )

    monthly_tokens_r = (
        _r_mul(_r_mul(tokens_r, scale_frac_r), updates_r) if updates_r.known else _unknown_r()
    )
    monthly_tokens = mk(
        "monthly_incremental_tokens",
        "tokens",
        monthly_tokens_r,
        FORMULA_DOC_MONTHLY_INCREMENTAL_TOKENS,
        inputs=[
            _ref("derived.token_count", tokens_r, EstimateSource.DERIVED),
            scale_input,
            freq_input,
            updates_ref,
            *freq_details_inputs,
        ],
        assumptions=[
            "月增量 Token 数 = 全量 Token 数 × 每次更新规模占比 × 每月更新次数线性换算；不含重试/重嵌入偏差。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="全量 Token 数、每次更新规模或每月更新次数未知，月增量 Token 数按未知记录。",
    )

    monthly_storage_r = (
        _r_mul(_r_mul(total_storage_r, scale_frac_r), updates_r)
        if updates_r.known
        else _unknown_r()
    )
    monthly_storage = mk(
        "monthly_incremental_storage_bytes",
        "bytes",
        monthly_storage_r,
        FORMULA_DOC_MONTHLY_INCREMENTAL_STORAGE,
        inputs=[
            _ref("derived.total_storage_bytes", total_storage_r, EstimateSource.DERIVED),
            scale_input,
            freq_input,
            updates_ref,
            *freq_details_inputs,
        ],
        assumptions=[
            "月增量索引/存储 = 全量存储 × 每次更新规模占比 × 每月更新次数线性换算；"
            "保留期内的历史版本、临时空间与副本未计入。"
        ],
        confidence=Confidence.LOW,
        source=EstimateSource.DERIVED,
        unknown_reason="总存储、每次更新规模或每月更新次数未知，月增量存储按未知记录。",
    )

    # -- sample extrapolation (kept separate, never replaces manual) --------
    sample_text: DerivedEstimate | None = None
    sample_chunks: DerivedEstimate | None = None
    sample_tokens: DerivedEstimate | None = None
    sample_vector: DerivedEstimate | None = None
    sample_total_storage: DerivedEstimate | None = None
    sampling_summary: DocumentSamplingSummary | None = None

    if sampling is not None:
        sample_confidence = _sampling_confidence(sampling.coverage, sampling.sampled_pages)
        coverage_ref = _scalar_ref(
            "document_sampling.coverage", sampling.coverage, EstimateSource.DOCUMENT_SAMPLING
        )
        sample_page_ref = _scalar_ref(
            "document_sampling.sampled_pages", sampling.sampled_pages, EstimateSource.DOCUMENT_SAMPLING
        )
        sample_base_inputs: list[InputFieldRef] = [
            _ref("derived.page_count", pages_r, pages_source),
            coverage_ref,
            sample_page_ref,
        ]
        if sampling.sample_selection is not None:
            sample_base_inputs.append(
                _scalar_ref(
                    "document_sampling.sample_selection",
                    sampling.sample_selection,
                    EstimateSource.DOCUMENT_SAMPLING,
                )
            )
        coverage_note = (
            f"样本覆盖率={sampling.coverage:.2%}，样本页数={sampling.sampled_pages}，样本文件数={sampling.sampled_files}；"
            "样本外推仅作为独立字段保存，不替代全量手工估算；样本代表性（分层/随机）未验证，偏差未量化。"
        )
        sample_common_assumptions = [coverage_note, f"换算参数 document_conversion_params@{params.version}。"]

        # Sample text chars: full pages x sampled text chars per page.
        if documents is None or not pages_r.known:
            sample_text_r = _unknown_r()
            text_sample_reason = "全量页数未知，样本文本量无法外推到全量，按未知记录。"
        elif sampling.sampled_pages == 0:
            sample_text_r = _unknown_r()
            text_sample_reason = "样本页数为 0，无法计算每页文本量（避免零分母），样本文本量外推按未知记录。"
        else:
            sample_text_r = _r_mul_scalar(
                pages_r, sampling.sampled_text_chars / sampling.sampled_pages
            )
            text_sample_reason = "样本文本量外推按未知记录。"
        sample_text = mk(
            "text_characters",
            "characters",
            sample_text_r,
            FORMULA_DOC_SAMPLE_TEXT,
            inputs=[
                *sample_base_inputs,
                _scalar_ref(
                    "document_sampling.sampled_text_chars",
                    sampling.sampled_text_chars,
                    EstimateSource.DOCUMENT_SAMPLING,
                ),
            ],
            assumptions=[
                "样本外推文本量 = 全量页数 ×（样本文本字符数 ÷ 样本页数）；线性按页外推。",
                *sample_common_assumptions,
            ],
            confidence=sample_confidence,
            source=EstimateSource.DOCUMENT_SAMPLING,
            unknown_reason=text_sample_reason,
        )

        # Sample chunks: full pages x sampled chunks per page.
        if documents is None or not pages_r.known:
            sample_chunks_r = _unknown_r()
            chunks_sample_reason = "全量页数未知，样本 Chunk 数无法外推到全量，按未知记录。"
        elif sampling.sampled_pages == 0:
            sample_chunks_r = _unknown_r()
            chunks_sample_reason = "样本页数为 0，无法计算每页 Chunk 数（避免零分母），样本 Chunk 数外推按未知记录。"
        elif sampling.sampled_chunks is None:
            sample_chunks_r = _unknown_r()
            chunks_sample_reason = "样本未提供 Chunk 数，样本 Chunk 数外推按未知记录。"
        elif sampling.sampled_chunks == 0 and sampling.sampled_text_chars > 0:
            sample_chunks_r = _unknown_r()
            chunks_sample_reason = "样本 Chunk 数为 0 但样本文本量大于 0，数据不一致，不能外推，按未知记录。"
        else:
            sample_chunks_r = _r_mul_scalar(pages_r, sampling.sampled_chunks / sampling.sampled_pages)
            chunks_sample_reason = "样本 Chunk 数外推按未知记录。"
        chunks_sample_inputs = [*sample_base_inputs]
        if sampling.sampled_chunks is not None:
            chunks_sample_inputs.append(
                _scalar_ref(
                    "document_sampling.sampled_chunks",
                    sampling.sampled_chunks,
                    EstimateSource.DOCUMENT_SAMPLING,
                )
            )
        sample_chunks = mk(
            "chunk_count",
            "chunks",
            sample_chunks_r,
            FORMULA_DOC_SAMPLE_CHUNKS,
            inputs=chunks_sample_inputs,
            assumptions=[
                "样本外推 Chunk 数 = 全量页数 ×（样本 Chunk 数 ÷ 样本页数）；线性按页外推。",
                *sample_common_assumptions,
            ],
            confidence=sample_confidence,
            source=EstimateSource.DOCUMENT_SAMPLING,
            unknown_reason=chunks_sample_reason,
        )

        # Sample tokens: sampled tokens per page, or sample text x language tokens/char.
        if documents is None or not pages_r.known:
            sample_tokens_r = _unknown_r()
            tokens_sample_reason = "全量页数未知，样本 Token 数无法外推到全量，按未知记录。"
            sample_tokens_inputs = list(sample_base_inputs)
            tokens_method = "全量页数未知，样本 Token 数无法外推到全量，按未知记录。"
        elif sampling.sampled_tokens is not None:
            if sampling.sampled_pages == 0:
                sample_tokens_r = _unknown_r()
                tokens_sample_reason = "样本页数为 0，无法计算每页 Token 数（避免零分母），样本 Token 数外推按未知记录。"
            else:
                sample_tokens_r = _r_mul_scalar(
                    pages_r, sampling.sampled_tokens / sampling.sampled_pages
                )
                tokens_sample_reason = "样本 Token 数外推按未知记录。"
            sample_tokens_inputs = [
                *sample_base_inputs,
                _scalar_ref(
                    "document_sampling.sampled_tokens",
                    sampling.sampled_tokens,
                    EstimateSource.DOCUMENT_SAMPLING,
                ),
            ]
            tokens_method = "样本外推 Token 数 = 全量页数 ×（样本 Token 数 ÷ 样本页数）。"
        elif sampling.sampled_pages > 0 and lang_entry is not None:
            per_page_text = sampling.sampled_text_chars / sampling.sampled_pages
            sample_tokens_r = _r_mul_scalar(
                _r_mul_scalar(pages_r, per_page_text), 1.0
            )
            sample_tokens_r = _r_mul(sample_tokens_r, _R(*lang_entry.tokens_per_char))
            tokens_sample_reason = "样本 Token 数外推按未知记录。"
            sample_tokens_inputs = [
                *sample_base_inputs,
                _scalar_ref(
                    "document_sampling.sampled_text_chars",
                    sampling.sampled_text_chars,
                    EstimateSource.DOCUMENT_SAMPLING,
                ),
                _pair_ref(
                    f"params.document_conversion.{lang_key}.tokens_per_char",
                    lang_entry.tokens_per_char,
                ),
            ]
            tokens_method = (
                "样本未提供 Token 数：按 全量页数 ×（样本文本字符数 ÷ 样本页数）× 每字符 Token 数（主要语言参数）外推。"
            )
        else:
            sample_tokens_r = _unknown_r()
            tokens_sample_reason = "样本未提供 Token 数且无法由样本文本量与语言参数换算，样本 Token 数外推按未知记录。"
            sample_tokens_inputs = list(sample_base_inputs)
            tokens_method = "样本 Token 数外推按未知记录。"
        sample_tokens = mk(
            "token_count",
            "tokens",
            sample_tokens_r,
            FORMULA_DOC_SAMPLE_TOKENS,
            inputs=sample_tokens_inputs,
            assumptions=[tokens_method, *sample_common_assumptions],
            confidence=sample_confidence,
            source=EstimateSource.DOCUMENT_SAMPLING,
            unknown_reason=tokens_sample_reason,
        )

        # Sample vector raw / total storage.
        sample_vector_r = _r_mul_scalar(
            _r_mul(sample_chunks_r, _R(*params.vector_dimension)), params.vector_bytes_per_dimension
        )
        sample_vector = mk(
            "vector_raw_storage_bytes",
            "bytes",
            sample_vector_r,
            FORMULA_DOC_SAMPLE_VECTOR,
            inputs=[
                _ref("derived.sample_chunk_count", sample_chunks_r, EstimateSource.DOCUMENT_SAMPLING),
                _pair_ref("params.document_conversion.vector_dimension", params.vector_dimension),
                _scalar_ref(
                    "params.document_conversion.vector_bytes_per_dimension",
                    params.vector_bytes_per_dimension,
                    EstimateSource.ASSUMPTION,
                ),
            ],
            assumptions=[
                "样本外推原始向量字节数 = 样本外推 Chunk 数 × 向量维度区间 × 每维字节数；不含索引、原文、元数据、副本与临时空间。",
                *sample_common_assumptions,
            ],
            confidence=sample_confidence,
            source=EstimateSource.DOCUMENT_SAMPLING,
            unknown_reason="样本外推 Chunk 数未知，样本外推原始向量字节数按未知记录。",
        )
        (
            _sample_text_storage_r,
            _sample_vector_check_r,
            _sample_metadata_r,
            _sample_index_r,
            sample_total_storage_r,
        ) = _storage_ranges(sample_text_r, sample_chunks_r, lang_entry, params)
        sample_total_storage = mk(
            "total_storage_bytes",
            "bytes",
            sample_total_storage_r,
            FORMULA_DOC_SAMPLE_TOTAL_STORAGE,
            inputs=[
                _ref("derived.sample_text_characters", sample_text_r, EstimateSource.DOCUMENT_SAMPLING),
                _ref("derived.sample_chunk_count", sample_chunks_r, EstimateSource.DOCUMENT_SAMPLING),
                _ref("derived.sample_token_count", sample_tokens_r, EstimateSource.DOCUMENT_SAMPLING),
            ],
            assumptions=[
                "样本外推总存储 = 原文文本（样本外推文本×语言字节参数）+ 原始向量 + 元数据 + 索引额外开销（样本外推 Chunk 数换算）；"
                "单副本线性估算，不含临时空间、副本与压缩收益。",
                *sample_common_assumptions,
            ],
            confidence=sample_confidence,
            source=EstimateSource.DOCUMENT_SAMPLING,
            unknown_reason="样本外推文本量、Chunk 数或语言字节参数未知，样本外推总存储按未知记录。",
        )

        # Failure / encrypted / corrupt / unknown-format counts: never default 0.
        failure_specs = (
            ("encrypted_files", sampling.encrypted_files),
            ("corrupt_files", sampling.corrupt_files),
            ("failed_files", sampling.failed_files),
            ("unknown_format_files", sampling.unknown_format_files),
        )
        failure_estimates: dict[str, DerivedEstimate] = {}
        for field_name, value in failure_specs:
            if value is not None:
                count_r = _R(float(value), float(value), True)
                failure_estimates[field_name] = mk(
                    field_name,
                    "files",
                    count_r,
                    FORMULA_DOC_FAILURE_COUNT,
                    inputs=[
                        _scalar_ref(
                            f"document_sampling.{field_name}",
                            value,
                            EstimateSource.DOCUMENT_SAMPLING,
                        ),
                        coverage_ref,
                    ],
                    assumptions=[
                        "样本中明确记录的文件数原样保留；样本覆盖率不足时全量失败数可能更高；该计数不按 0 计。"
                    ],
                    confidence=sample_confidence,
                    source=EstimateSource.DOCUMENT_SAMPLING,
                )
            else:
                failure_estimates[field_name] = mk(
                    field_name,
                    "files",
                    _unknown_r(),
                    FORMULA_DOC_FAILURE_COUNT,
                    inputs=[
                        _unknown_ref(
                            f"document_sampling.{field_name}", EstimateSource.DOCUMENT_SAMPLING
                        )
                    ],
                    assumptions=[
                        "样本未提供该失败类型计数：按未知记录，不按 0 计，也不推断为没有失败。"
                    ],
                    confidence=Confidence.LOW,
                    source=EstimateSource.DOCUMENT_SAMPLING,
                    unknown_reason=f"样本未提供 {field_name} 计数，按未知记录。",
                )
        failures = DocumentFailureEstimates(**failure_estimates)
        sampling_summary = DocumentSamplingSummary(
            coverage=sampling.coverage,
            sampled_files=sampling.sampled_files,
            sampled_pages=sampling.sampled_pages,
            sampled_text_chars=sampling.sampled_text_chars,
            sampled_chunks=sampling.sampled_chunks,
            sampled_tokens=sampling.sampled_tokens,
            sample_selection=sampling.sample_selection,
            failures=failures,
        )
        recorded_failures = {
            name: value for name, value in failure_specs if value is not None and value > 0
        }
        if recorded_failures:
            warnings.append(
                "文档采样记录了 "
                + ", ".join(f"{name}={value}" for name, value in recorded_failures.items())
                + "；已单独记录，未按 0 计。"
            )
        if sampling.coverage < 0.3:
            warnings.append(
                f"文档采样覆盖率仅 {sampling.coverage:.2%}，样本外推置信度低，不应替代全量手工估算。"
            )
    else:
        failure_note = (
            "未提供文档采样统计：加密/损坏/失败/未知格式文件数按未知记录，不按 0 计。"
        )
        failure_estimates = {
            name: mk(
                name,
                "files",
                _unknown_r(),
                FORMULA_DOC_FAILURE_COUNT,
                inputs=[_unknown_ref("document_sampling", EstimateSource.ASSUMPTION)],
                assumptions=[failure_note],
                confidence=Confidence.LOW,
                source=EstimateSource.ASSUMPTION,
                unknown_reason=failure_note,
            )
            for name in (
                "encrypted_files",
                "corrupt_files",
                "failed_files",
                "unknown_format_files",
            )
        }

    def metric(manual: DerivedEstimate, sample: DerivedEstimate | None = None) -> DocumentMetric:
        return DocumentMetric(metric=manual.metric, manual=manual, sample_extrapolated=sample)

    document_estimates = DocumentEstimates(
        total_size_gb=metric(size_base_estimate),
        file_count=metric(files_base_estimate),
        page_count=metric(pages_base_estimate),
        text_characters=metric(text_estimate, sample_text),
        chunk_count=metric(chunks_estimate, sample_chunks),
        token_count=metric(tokens_estimate, sample_tokens),
        text_storage_bytes=metric(text_storage_estimate),
        vector_raw_storage_bytes=metric(vector_estimate, sample_vector),
        metadata_storage_bytes=metric(metadata_estimate),
        index_storage_bytes=metric(index_estimate),
        total_storage_bytes=metric(total_storage_estimate, sample_total_storage),
        incremental_chunks_per_update=metric(incremental_per_update),
        monthly_incremental_chunks=metric(monthly_chunks),
        monthly_incremental_tokens=metric(monthly_tokens),
        monthly_incremental_storage_bytes=metric(monthly_storage),
        sampling=sampling_summary,
    )
    analysis_estimates: DocumentAnalysisEstimates | None = None
    if analysis is not None:
        analysis_estimates = _document_analysis_estimates(
            analysis,
            files_r,
            pages_r,
            lang_key,
            params,
            snapshot_id,
            trace_id,
        )
        if analysis_estimates.completion_status == "partial_failure":
            warnings.append(
                "已导入的文档分析存在失败/跳过文件，文档分析外推置信度已下调，区间已放大。"
            )
        elif analysis_estimates.completion_status == "failed":
            warnings.append(
                "已导入的文档分析没有成功样本，文档分析外推全部按未知记录。"
            )
    return document_estimates, analysis_estimates


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------
def profile_workload(
    workload: Workload | Mapping[str, Any],
    documents: Documents | Mapping[str, Any] | None = None,
    *,
    access_log_stats: AccessLogStats | Mapping[str, Any] | None = None,
    document_sampling: DocumentSamplingStats | Mapping[str, Any] | None = None,
    document_analysis: DocumentAnalysisInput | Mapping[str, Any] | None = None,
    snapshot_id: str | None = None,
    trace_id: str | None = None,
    custom_working_days_per_month: tuple[float, float] | None = None,
    queue_wait_p95_seconds: tuple[float, float] | None = None,
    peak_factor_table: PeakFactorTable | None = None,
    document_conversion_params: DocumentConversionParams | None = None,
    latency_params: LatencyAssumptionParams | None = None,
    token_params: TokenEstimationParams | None = None,
) -> WorkloadProfileResult:
    """Convert a validated workload / document profile into derived ranges.

    Parameters
    ----------
    workload / documents:
        Existing stage-1 contract objects (or mappings validated through them).
        ``documents`` may be omitted; document metrics then stay explicit
        ``unknown``.
    access_log_stats:
        Optional desensitised access-log summary.  When supplied it overrides
        the empirical peak factor and the peak QPS is computed from the log.
    document_sampling:
        Optional document-sample summary.  Extrapolations are stored in
        ``documents.*.sample_extrapolated`` and never replace ``manual``.
    document_analysis:
        Optional aggregated stage-5 analysis statistics.  When supplied, a
        separate ``document_analysis`` block is produced with
        ``source=extrapolated``; it never replaces manual or stage-4 sample
        estimates and leaves old outputs unchanged when omitted.
    snapshot_id / trace_id:
        Propagated verbatim into every derived estimate (the service does not
        persist anything).
    custom_working_days_per_month:
        ``(lower, upper)`` days/month used when ``working_days=custom_calendar``.
    queue_wait_p95_seconds:
        Optional ``(lower, upper)`` queue wait P95 added to the full-response
        P95 to form request residency.
    peak_factor_table / document_conversion_params / latency_params / token_params:
        Versioned override tables (the defaults are module-level constants).
    """

    w = workload if isinstance(workload, Workload) else Workload.model_validate(workload)
    d = (
        None
        if documents is None
        else (documents if isinstance(documents, Documents) else Documents.model_validate(documents))
    )
    logs = (
        None
        if access_log_stats is None
        else (
            access_log_stats
            if isinstance(access_log_stats, AccessLogStats)
            else AccessLogStats.model_validate(access_log_stats)
        )
    )
    sampling = (
        None
        if document_sampling is None
        else (
            document_sampling
            if isinstance(document_sampling, DocumentSamplingStats)
            else DocumentSamplingStats.model_validate(document_sampling)
        )
    )
    analysis = (
        None
        if document_analysis is None
        else (
            document_analysis
            if isinstance(document_analysis, DocumentAnalysisInput)
            else DocumentAnalysisInput.model_validate(document_analysis)
        )
    )

    custom_days: tuple[float, float] | None = None
    if custom_working_days_per_month is not None:
        custom_days = _validate_pair(
            custom_working_days_per_month,
            "custom_working_days_per_month",
            positive_lower=True,
        )
    queue_wait: tuple[float, float] | None = None
    if queue_wait_p95_seconds is not None:
        queue_wait = _validate_pair(queue_wait_p95_seconds, "queue_wait_p95_seconds")

    table = peak_factor_table or DEFAULT_PEAK_FACTOR_TABLE
    _validate_peak_factor_table(table)
    conv = document_conversion_params or DEFAULT_DOCUMENT_CONVERSION_PARAMS
    _validate_document_conversion_params(conv)
    lat = latency_params or DEFAULT_LATENCY_ASSUMPTION_PARAMS
    _validate_latency_params(lat)
    tok = token_params or DEFAULT_TOKEN_ESTIMATION_PARAMS
    _validate_token_params(tok)

    if logs is not None and w.has_access_logs is False:
        raise WorkloadProfilingError(
            "access_log_stats was provided but workload.has_access_logs is false"
        )

    warnings: list[str] = []
    request_volume = _build_request_volume(
        w, logs, custom_days, table, snapshot_id, trace_id, warnings
    )
    latency = _build_latency(w, lat, queue_wait, snapshot_id, trace_id)
    concurrency = _build_concurrency(request_volume, latency, snapshot_id, trace_id)
    tokens = _build_tokens(w, tok, request_volume, snapshot_id, trace_id)
    document_estimates, document_analysis_estimates = _build_documents(
        d, sampling, conv, snapshot_id, trace_id, warnings, analysis
    )

    return WorkloadProfileResult(
        snapshot_id=snapshot_id,
        trace_id=trace_id,
        formula_registry_version=FORMULA_REGISTRY_VERSION,
        request_volume=request_volume,
        latency=latency,
        concurrency=concurrency,
        tokens=tokens,
        documents=document_estimates,
        document_analysis=document_analysis_estimates,
        warnings=_dedupe(warnings),
    )


def profile_company_profile(
    profile: CompanyProfile | Mapping[str, Any],
    *,
    access_log_stats: AccessLogStats | Mapping[str, Any] | None = None,
    document_sampling: DocumentSamplingStats | Mapping[str, Any] | None = None,
    document_analysis: DocumentAnalysisInput | Mapping[str, Any] | None = None,
    snapshot_id: str | None = None,
    trace_id: str | None = None,
    custom_working_days_per_month: tuple[float, float] | None = None,
    queue_wait_p95_seconds: tuple[float, float] | None = None,
    peak_factor_table: PeakFactorTable | None = None,
    document_conversion_params: DocumentConversionParams | None = None,
    latency_params: LatencyAssumptionParams | None = None,
    token_params: TokenEstimationParams | None = None,
) -> WorkloadProfileResult:
    """Convenience entry: ``profile_workload(profile.workload, profile.documents, ...)``."""

    p = profile if isinstance(profile, CompanyProfile) else CompanyProfile.model_validate(profile)
    return profile_workload(
        p.workload,
        p.documents,
        access_log_stats=access_log_stats,
        document_sampling=document_sampling,
        document_analysis=document_analysis,
        snapshot_id=snapshot_id,
        trace_id=trace_id,
        custom_working_days_per_month=custom_working_days_per_month,
        queue_wait_p95_seconds=queue_wait_p95_seconds,
        peak_factor_table=peak_factor_table,
        document_conversion_params=document_conversion_params,
        latency_params=latency_params,
        token_params=token_params,
    )
