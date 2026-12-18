"""DocumentProfile contract for the stage-5 local document analyzer.

The DocumentProfile is a **new, independent** output contract.  It does not
change any existing CompanyProfile semantics; it only reuses the stable enums
and summary model from :mod:`app.schemas.company_profile` so an analyzed
profile can be mapped onto the wizard's ``analysis_result_confirmation``
without inventing a second vocabulary.

Source of truth
---------------
The runtime Pydantic models below are the only definition of the contract.
``export_document_profile_schema`` derives
``contracts/document_profile.schema.json`` from them; do not edit the schema
by hand.

Privacy and strictness
----------------------
* Only aggregate numbers, enum classifications and sanitized labels are
  stored.  Raw document text, chunk text, secrets and full local paths are
  never part of the profile.  ``sample.source_label`` is a user-facing label
  (single line, no path separators, no ``..`` segment, no secret-like words).
* Every model forbids unknown fields and rejects non-finite numbers.  Enum
  values are closed sets; negative counts are rejected.
* Every measured/inferred/unknown field is paired with an explicit
  ``*_basis`` marker.  ``unknown`` requires ``null``; a known basis requires a
  value.  Unknown is never silently treated as zero.
* Cross-field invariants (counts, distributions, sampling coverage, chunk
  length ordering, extrapolation confidence) are enforced in model
  validators.  The exported JSON Schema covers the structural constraints;
  the cross-field rules are documented in ``x-semantics`` and enforced by the
  runtime models and :mod:`app.core.document_profile_validation`.

All error messages produced by validators are value-independent (they name
the offending field, never echo untrusted input).
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    BeforeValidator,
    Field,
    PlainSerializer,
    StringConstraints,
    WithJsonSchema,
    field_validator,
    model_validator,
)

from app.schemas.common import (
    CONTRACT_SCHEMA_VERSION,
    ISO8601_TZ_PATTERN,
    ArtifactId,
    Confidence,
    IssueSeverity,
    StrictBool,
    StrictModel,
    TraceId,
    ValueStatus,
    VersionString,
    non_blank_text,
)
from app.schemas.company_profile import (
    AnalysisResultSummary,
    FileFormat,
    Language,
    PageCountRange,
    SampleRepresentativeness,
    SampleSelectionMethod,
    SampleSourceMode,
    ShareRatioRange,
)
from app.schemas.field_specs import MAX_COUNT

__all__ = [
    "ChunkLengthStats",
    "ChunkStrategy",
    "ChunkTrial",
    "ChunkTrialParameters",
    "ConfigSnapshot",
    "DocumentProfile",
    "Extrapolation",
    "ExtrapolationParameter",
    "FailureReason",
    "FieldBasis",
    "FileMetrics",
    "FileRecord",
    "FormatDistributionEntry",
    "LanguageRatio",
    "Limitation",
    "NotSampledReason",
    "PageSample",
    "PageSamplingStrategy",
    "ProfileCounts",
    "ProfileEnvelope",
    "ProfileWarning",
    "ReadStatus",
    "SampleDescriptor",
    "SamplingDesign",
    "SamplingStratum",
    "ScanClassification",
    "StratificationKey",
    "TokenEstimate",
    "TokenEstimator",
    "export_document_profile_schema",
    "to_analysis_result_summary",
]

DOCUMENT_PROFILE_SCHEMA_ID = "https://rag-planner.local/contracts/document_profile.schema.json"
DOCUMENT_PROFILE_SCHEMA_VERSION = CONTRACT_SCHEMA_VERSION

SEED_MAX = 2_147_483_647
MAX_SELECTED_FILES = 500
MAX_SCAN_ENTRIES = 10_000_000
MAX_FILE_SIZE_BYTES = 1_000_000_000_000_000
MAX_PAGE_SAMPLE_POSITIONS = 50
MAX_STRATA = 50
MAX_FORMAT_ENTRIES = 10
MAX_EXTRAPOLATION_PARAMETERS = 20
MAX_EXTRAPOLATION_ASSUMPTIONS = 20
MAX_LIMITATIONS = 50
MAX_WARNINGS = 50
#: Fewer analyzed files than this can never justify high extrapolation
#: confidence, even if the trial itself parsed cleanly.
MIN_HIGH_CONFIDENCE_FILES = 5
#: Absolute tolerance for coverage_ratio vs sampled/candidate (four-decimal rounding).
COVERAGE_RATIO_TOLERANCE = 1e-3
#: Absolute tolerance for chunks_per_file_mean rounding.
CHUNKS_PER_FILE_TOLERANCE = 0.01
#: Tolerance for language percentage rounding (each share is rounded separately).
LANGUAGE_PERCENT_TOLERANCE = 1.0

# Structural patterns: ASCII, no look-around (portable between Pydantic and
# JSON Schema).  Runtime validators add checks that patterns cannot express.
EXTENSION_PATTERN = r"^(?:[a-z0-9][a-z0-9+_-]{0,15}|none)$"
SOURCE_LABEL_PATTERN = r'^[^\s/\\:*?"<>|][^/\\:*?"<>|\r\n\t]{0,63}$'
SAFE_LABEL_PATTERN = r'^[^\s/\\:*?"<>|][^/\\:*?"<>|\r\n\t]{0,79}$'
STRATUM_ID_PATTERN = r"^[a-z0-9][a-z0-9_.:-]{0,63}$"
PARAMETER_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
ISSUE_CODE_PATTERN = r"^[a-z][a-z0-9_]{0,127}$"

_SECRET_LIKE_LABEL = re.compile(
    r"(?i)(api[_ -]?key|secret|password|passwd|token|sk-[a-z0-9]{8,}|bearer)"
)


# ---------------------------------------------------------------------------
# Strict scalar aliases
# ---------------------------------------------------------------------------
def _strict_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("must be a JSON integer")
    return value


def _strict_finite_number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("must be a JSON number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("must be a finite number")
    return number


def _parse_utc_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                "must be an ISO8601 datetime string with a timezone offset"
            ) from exc
    else:
        raise ValueError("must be an ISO8601 datetime string with a timezone offset")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("datetime must include an explicit timezone offset")
    return parsed.astimezone(timezone.utc)


def _serialize_utc_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# Field constraints are placed before the BeforeValidator so Pydantic emits
# standard JSON Schema keywords (minimum/maximum) instead of raw ge/le extras.
Count = Annotated[int, Field(ge=0, le=MAX_COUNT), BeforeValidator(_strict_int)]
PositiveCount = Annotated[int, Field(ge=1, le=MAX_COUNT), BeforeValidator(_strict_int)]
Seed = Annotated[int, Field(ge=0, le=SEED_MAX), BeforeValidator(_strict_int)]
FileSize = Annotated[int, Field(ge=0, le=MAX_FILE_SIZE_BYTES), BeforeValidator(_strict_int)]
PositiveFileSize = Annotated[
    int, Field(ge=1, le=MAX_FILE_SIZE_BYTES), BeforeValidator(_strict_int)
]
PageNumber = Annotated[int, Field(ge=1, le=MAX_COUNT), BeforeValidator(_strict_int)]
ScanEntries = Annotated[
    int, Field(ge=1, le=MAX_SCAN_ENTRIES), BeforeValidator(_strict_int)
]
SelectedFiles = Annotated[
    int, Field(ge=1, le=MAX_SELECTED_FILES), BeforeValidator(_strict_int)
]
TargetChars = Annotated[
    int, Field(ge=1, le=1_000_000), BeforeValidator(_strict_int)
]
OverlapChars = Annotated[
    int, Field(ge=0, le=999_999), BeforeValidator(_strict_int)
]
Percent = Annotated[
    float,
    Field(ge=0.0, le=100.0, allow_inf_nan=False),
    BeforeValidator(_strict_finite_number),
]
CharCount = Annotated[
    float,
    Field(ge=0.0, le=float(MAX_COUNT), allow_inf_nan=False),
    BeforeValidator(_strict_finite_number),
]
Ratio = Annotated[
    float,
    Field(ge=0.0, le=1.0, allow_inf_nan=False),
    BeforeValidator(_strict_finite_number),
]
ChineseCharsPerToken = Annotated[
    float,
    Field(ge=0.1, le=10.0, allow_inf_nan=False),
    BeforeValidator(_strict_finite_number),
]
EnglishCharsPerToken = Annotated[
    float,
    Field(ge=0.1, le=20.0, allow_inf_nan=False),
    BeforeValidator(_strict_finite_number),
]

# A local WithJsonSchema instance (instead of the shared UtcDatetime alias):
# other contracts attach x-ui metadata to UtcDatetime fields, which Pydantic
# mutates on the shared alias object and would make this schema depend on
# export order.
ProfileTimestamp = Annotated[
    datetime,
    BeforeValidator(_parse_utc_datetime),
    PlainSerializer(_serialize_utc_datetime, return_type=str, when_used="json"),
    WithJsonSchema(
        {
            "type": "string",
            "format": "date-time",
            "pattern": ISO8601_TZ_PATTERN,
        }
    ),
]

Text20 = non_blank_text(20)
Text80 = non_blank_text(80)
Text300 = non_blank_text(300)

ExtensionLabel = Annotated[
    str, StringConstraints(pattern=EXTENSION_PATTERN, min_length=1, max_length=16)
]
SourceLabel = Annotated[
    str, StringConstraints(pattern=SOURCE_LABEL_PATTERN, min_length=1, max_length=64)
]
SafeLabel = Annotated[
    str, StringConstraints(pattern=SAFE_LABEL_PATTERN, min_length=1, max_length=80)
]
StratumId = Annotated[
    str, StringConstraints(pattern=STRATUM_ID_PATTERN, min_length=1, max_length=64)
]
ParameterName = Annotated[
    str, StringConstraints(pattern=PARAMETER_NAME_PATTERN, min_length=1, max_length=64)
]
IssueCode = Annotated[
    str, StringConstraints(pattern=ISSUE_CODE_PATTERN, min_length=1, max_length=128)
]


# ---------------------------------------------------------------------------
# Enumerations (canonical JSON values)
# ---------------------------------------------------------------------------
class FieldBasis(str, Enum):
    """How a metric value was obtained; never defaulted."""

    MEASURED = "measured"
    INFERRED = "inferred"
    UNKNOWN = "unknown"


class ReadStatus(str, Enum):
    PARSED = "parsed"
    FAILED = "failed"
    SKIPPED = "skipped"


class FailureReason(str, Enum):
    UNREADABLE = "unreadable"
    PERMISSION_DENIED = "permission_denied"
    ENCRYPTED = "encrypted"
    CORRUPT = "corrupt"
    UNSUPPORTED_FORMAT = "unsupported_format"
    TOO_LARGE = "too_large"
    PARSE_TIMEOUT = "parse_timeout"
    PARSER_ERROR = "parser_error"
    SKIPPED_BY_RULE = "skipped_by_rule"
    OTHER = "other"


#: Reasons that describe an analysis failure (read_status=failed).
FAILED_REASONS = frozenset(
    {
        FailureReason.UNREADABLE,
        FailureReason.PERMISSION_DENIED,
        FailureReason.ENCRYPTED,
        FailureReason.CORRUPT,
        FailureReason.PARSE_TIMEOUT,
        FailureReason.PARSER_ERROR,
        FailureReason.OTHER,
    }
)
#: Reasons that describe a deliberate skip before/without parsing (read_status=skipped).
SKIPPED_REASONS = frozenset(
    {
        FailureReason.UNSUPPORTED_FORMAT,
        FailureReason.TOO_LARGE,
        FailureReason.SKIPPED_BY_RULE,
    }
)


class ScanClassification(str, Enum):
    TEXT_BASED = "text_based"
    SCANNED = "scanned"
    IMAGE_BASED = "image_based"
    MIXED = "mixed"


class PageSamplingStrategy(str, Enum):
    ALL_PAGES = "all_pages"
    EVENLY_SPACED = "evenly_spaced"
    HEAD_MIDDLE_TAIL = "head_middle_tail"
    SEEDED_RANDOM = "seeded_random"


class ChunkStrategy(str, Enum):
    FIXED_CHARS = "fixed_chars"
    PARAGRAPH = "paragraph"
    RECURSIVE_CHARS = "recursive_chars"
    STRUCTURE_AWARE = "structure_aware"


class TokenEstimator(str, Enum):
    HEURISTIC_CHARS_PER_TOKEN = "heuristic_chars_per_token"


class NotSampledReason(str, Enum):
    QUOTA_REACHED = "quota_reached"
    STRATUM_BUDGET = "stratum_budget"
    FILE_TOO_LARGE = "file_too_large"
    UNSUPPORTED_FORMAT = "unsupported_format"
    EXCLUDED_BY_RULE = "excluded_by_rule"
    RANDOM_NOT_SELECTED = "random_not_selected"
    UNREADABLE_METADATA = "unreadable_metadata"
    OTHER = "other"


class StratificationKey(str, Enum):
    EXTENSION = "extension"
    SIZE_BUCKET = "size_bucket"
    DETECTED_FORMAT = "detected_format"
    OTHER = "other"


#: Formats for which page-level sampling positions are meaningful.
PAGINATED_FORMATS = frozenset(
    {FileFormat.PDF, FileFormat.WORD, FileFormat.PPT, FileFormat.IMAGE_SCAN}
)


# ---------------------------------------------------------------------------
# Envelope
# ---------------------------------------------------------------------------
class ConfigSnapshot(StrictModel):
    """Analyzer configuration captured with the profile (reproducibility)."""

    config_version: VersionString
    seed: Seed
    max_scan_entries: ScanEntries
    max_selected_files: SelectedFiles
    max_file_size_bytes: PositiveFileSize
    follow_symlinks: Literal[False]
    offline: Literal[True]
    external_calls_enabled: Literal[False]


class ProfileEnvelope(StrictModel):
    """Envelope shared by every generated profile."""

    schema_version: Literal["1.0.0"]
    analysis_id: ArtifactId
    trace_id: TraceId
    created_at: ProfileTimestamp
    tool_version: VersionString
    config_snapshot: ConfigSnapshot


# ---------------------------------------------------------------------------
# Sample descriptor and counts
# ---------------------------------------------------------------------------
class SampleDescriptor(StrictModel):
    """What the sample represents and how it was chosen.

    ``source_label`` is a sanitized, human-readable label such as
    ``"docs_kb"`` or ``"shared_drive"``; it must never be a full path.
    """

    source_mode: SampleSourceMode
    source_label: SourceLabel
    representativeness: SampleRepresentativeness
    selection_method: SampleSelectionMethod
    read_only: Literal[True]
    include_subdirectories: StrictBool

    @field_validator("source_label")
    @classmethod
    def _check_source_label(cls, value: str) -> str:
        if ".." in value:
            raise ValueError("source_label must not contain parent-directory segments")
        if not value.strip(". "):
            raise ValueError("source_label must not be empty or only dots")
        if _SECRET_LIKE_LABEL.search(value):
            raise ValueError("source_label must not contain secret-like text")
        return value

    @model_validator(mode="after")
    def _check_flags(self) -> "SampleDescriptor":
        if self.source_mode is SampleSourceMode.FILES and self.include_subdirectories:
            raise ValueError("include_subdirectories must be false when source_mode is files")
        return self


class ProfileCounts(StrictModel):
    """Discovered/selected/succeeded/failed/skipped file counts."""

    discovered: Count
    selected: Count
    succeeded: Count
    failed: Count
    skipped: Count

    @model_validator(mode="after")
    def _check_selection_sum(self) -> "ProfileCounts":
        if self.selected != self.succeeded + self.failed + self.skipped:
            raise ValueError("selected must equal succeeded + failed + skipped")
        return self


class FormatDistributionEntry(StrictModel):
    """One detected format among the selected sample files."""

    format: FileFormat
    file_count: PositiveCount
    total_bytes: Count


# ---------------------------------------------------------------------------
# Per-file metrics
# ---------------------------------------------------------------------------
class LanguageRatio(StrictModel):
    """Text-layer share per language family, in percentage points (0-100)."""

    chinese_percent: Percent
    english_percent: Percent
    other_percent: Percent

    @model_validator(mode="after")
    def _check_total(self) -> "LanguageRatio":
        total = self.chinese_percent + self.english_percent + self.other_percent
        if total < 100.0 - LANGUAGE_PERCENT_TOLERANCE or total > 100.0 + LANGUAGE_PERCENT_TOLERANCE:
            raise ValueError(
                "language percentages must sum to approximately 100"
            )
        return self


class FileMetrics(StrictModel):
    """Bounded per-file metrics; every value carries an explicit basis.

    ``*_basis == unknown`` requires the paired value to be ``null``; a
    ``measured`` or ``inferred`` basis requires a non-null value.
    """

    page_count_basis: FieldBasis
    page_count: Count | None
    sheet_count_basis: FieldBasis
    sheet_count: Count | None
    slide_count_basis: FieldBasis
    slide_count: Count | None
    text_chars_basis: FieldBasis
    text_chars: Count | None
    text_density_basis: FieldBasis
    text_density_chars_per_page: CharCount | None
    language_basis: FieldBasis
    language_ratio: LanguageRatio | None
    scan_basis: FieldBasis
    scan_classification: ScanClassification | None
    table_count_basis: FieldBasis
    table_count: Count | None
    image_count_basis: FieldBasis
    image_count: Count | None
    complex_layout_basis: FieldBasis
    has_complex_layout: StrictBool | None

    _BASIS_PAIRS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("page_count", "page_count_basis"),
        ("sheet_count", "sheet_count_basis"),
        ("slide_count", "slide_count_basis"),
        ("text_chars", "text_chars_basis"),
        ("text_density_chars_per_page", "text_density_basis"),
        ("language_ratio", "language_basis"),
        ("scan_classification", "scan_basis"),
        ("table_count", "table_count_basis"),
        ("image_count", "image_count_basis"),
        ("has_complex_layout", "complex_layout_basis"),
    )

    @model_validator(mode="after")
    def _check_basis_pairs(self) -> "FileMetrics":
        for value_field, basis_field in self._BASIS_PAIRS:
            value = getattr(self, value_field)
            basis = getattr(self, basis_field)
            if basis is FieldBasis.UNKNOWN:
                if value is not None:
                    raise ValueError(f"{value_field} must be null when {basis_field} is unknown")
            elif value is None:
                raise ValueError(
                    f"{value_field} is required when {basis_field} is measured or inferred"
                )
        return self


class PageSample(StrictModel):
    """Long-document page sampling positions (1-based, strictly ascending)."""

    strategy: PageSamplingStrategy
    positions: Annotated[list[PageNumber], Field(min_length=1, max_length=MAX_PAGE_SAMPLE_POSITIONS)]
    seed: Seed | None

    @model_validator(mode="after")
    def _check_positions(self) -> "PageSample":
        for previous, current in zip(self.positions, self.positions[1:]):
            if previous >= current:
                raise ValueError("positions must be strictly ascending and unique")
        if self.strategy is PageSamplingStrategy.SEEDED_RANDOM:
            if self.seed is None:
                raise ValueError("seed is required when strategy is seeded_random")
        elif self.seed is not None:
            raise ValueError("seed must be null unless strategy is seeded_random")
        return self


class FileRecord(StrictModel):
    """Bounded statistics for one selected file (no file name or path)."""

    extension: ExtensionLabel
    detected_format: FileFormat
    size_bytes: FileSize
    read_status: ReadStatus
    failure_reason: FailureReason | None
    metrics: FileMetrics | None
    page_sample: PageSample | None

    @model_validator(mode="after")
    def _check_status(self) -> "FileRecord":
        if self.read_status is ReadStatus.PARSED:
            if self.failure_reason is not None:
                raise ValueError("failure_reason must be null when read_status is parsed")
            if self.metrics is None:
                raise ValueError("metrics is required when read_status is parsed")
        elif self.read_status is ReadStatus.FAILED:
            if self.failure_reason not in FAILED_REASONS:
                raise ValueError(
                    "failure_reason must describe a failure reason when read_status is failed"
                )
            if self.metrics is not None or self.page_sample is not None:
                raise ValueError(
                    "metrics and page_sample must be null when read_status is failed"
                )
        else:
            if self.failure_reason not in SKIPPED_REASONS:
                raise ValueError(
                    "failure_reason must describe a skip reason when read_status is skipped"
                )
            if self.metrics is not None or self.page_sample is not None:
                raise ValueError(
                    "metrics and page_sample must be null when read_status is skipped"
                )
        return self

    @model_validator(mode="after")
    def _check_page_sample(self) -> "FileRecord":
        if self.page_sample is None:
            return self
        if self.read_status is not ReadStatus.PARSED or self.metrics is None:
            raise ValueError("page_sample is only allowed on parsed files with metrics")
        if self.detected_format not in PAGINATED_FORMATS:
            raise ValueError("page_sample is only allowed for paginated formats")
        page_count = self.metrics.page_count
        if page_count is None:
            raise ValueError("page_count must be known when page_sample is present")
        if self.page_sample.positions[-1] > page_count:
            raise ValueError("page_sample positions must not exceed page_count")
        if self.page_sample.strategy is PageSamplingStrategy.ALL_PAGES:
            if page_count > MAX_PAGE_SAMPLE_POSITIONS:
                raise ValueError(
                    "all_pages strategy cannot list more than the page_sample positions limit"
                )
            if self.page_sample.positions != list(range(1, page_count + 1)):
                raise ValueError("all_pages strategy requires positions 1..page_count")
        return self


# ---------------------------------------------------------------------------
# Stratified sampling design
# ---------------------------------------------------------------------------
class SamplingStratum(StrictModel):
    """One stratum of the candidate population and its selection outcome."""

    stratum_id: StratumId
    stratum_label: SafeLabel
    candidate_count: PositiveCount
    sampled_count: Count
    not_sampled_count: Count
    not_sampled_reason: NotSampledReason | None

    @field_validator("stratum_label")
    @classmethod
    def _check_label(cls, value: str) -> str:
        if ".." in value:
            raise ValueError("stratum_label must not contain parent-directory segments")
        return value

    @model_validator(mode="after")
    def _check_counts(self) -> "SamplingStratum":
        if self.sampled_count > self.candidate_count:
            raise ValueError("sampled_count must not exceed candidate_count")
        if self.not_sampled_count != self.candidate_count - self.sampled_count:
            raise ValueError("not_sampled_count must equal candidate_count - sampled_count")
        if self.not_sampled_count > 0 and self.not_sampled_reason is None:
            raise ValueError("not_sampled_reason is required when files were not sampled")
        if self.not_sampled_count == 0 and self.not_sampled_reason is not None:
            raise ValueError("not_sampled_reason must be null when every candidate was sampled")
        return self


class SamplingDesign(StrictModel):
    """Stratified sampling design, candidate totals and seed."""

    candidate_total: Count
    sampled_total: Count
    not_sampled_total: Count
    not_sampled_reasons: Annotated[list[NotSampledReason], Field(max_length=12)]
    strata: Annotated[list[SamplingStratum], Field(max_length=MAX_STRATA)]
    stratification_keys: Annotated[list[StratificationKey], Field(min_length=1, max_length=3)]
    seed: Seed

    @field_validator("not_sampled_reasons")
    @classmethod
    def _unique_reasons(cls, value: list[NotSampledReason]) -> list[NotSampledReason]:
        if len(value) != len(set(value)):
            raise ValueError("not_sampled_reasons must not contain duplicates")
        return value

    @field_validator("stratification_keys")
    @classmethod
    def _unique_keys(cls, value: list[StratificationKey]) -> list[StratificationKey]:
        if len(value) != len(set(value)):
            raise ValueError("stratification_keys must not contain duplicates")
        return value

    @model_validator(mode="after")
    def _check_sampling(self) -> "SamplingDesign":
        if self.sampled_total > self.candidate_total:
            raise ValueError("sampled_total must not exceed candidate_total")
        if self.not_sampled_total != self.candidate_total - self.sampled_total:
            raise ValueError("not_sampled_total must equal candidate_total - sampled_total")
        stratum_ids = [item.stratum_id for item in self.strata]
        if len(stratum_ids) != len(set(stratum_ids)):
            raise ValueError("stratum_id values must be unique")
        if sum(item.candidate_count for item in self.strata) != self.candidate_total:
            raise ValueError("stratum candidate_count values must sum to candidate_total")
        if sum(item.sampled_count for item in self.strata) != self.sampled_total:
            raise ValueError("stratum sampled_count values must sum to sampled_total")
        if sum(item.not_sampled_count for item in self.strata) != self.not_sampled_total:
            raise ValueError(
                "stratum not_sampled_count values must sum to not_sampled_total"
            )
        if self.candidate_total > 0 and not self.strata:
            raise ValueError("strata must describe a non-empty candidate population")
        if self.not_sampled_total > 0 and not self.not_sampled_reasons:
            raise ValueError("not_sampled_reasons must be non-empty when files were not sampled")
        if self.not_sampled_total == 0 and self.not_sampled_reasons:
            raise ValueError("not_sampled_reasons must be empty when every candidate was sampled")
        return self


# ---------------------------------------------------------------------------
# Chunk trial
# ---------------------------------------------------------------------------
class ChunkTrialParameters(StrictModel):
    """Chunking configuration used for the trial run."""

    strategy: ChunkStrategy
    target_chars: TargetChars
    overlap_chars: OverlapChars

    @model_validator(mode="after")
    def _check_overlap(self) -> "ChunkTrialParameters":
        if self.overlap_chars >= self.target_chars:
            raise ValueError("overlap_chars must be smaller than target_chars")
        return self


class ChunkLengthStats(StrictModel):
    """Chunk length distribution in characters."""

    min_chars: CharCount
    p50_chars: CharCount
    p90_chars: CharCount
    mean_chars: CharCount
    max_chars: CharCount

    @model_validator(mode="after")
    def _check_order(self) -> "ChunkLengthStats":
        if not (self.min_chars <= self.p50_chars <= self.p90_chars <= self.max_chars):
            raise ValueError("chunk length percentiles must satisfy min <= p50 <= p90 <= max")
        tolerance = 1e-6
        if self.mean_chars < self.min_chars - tolerance or self.mean_chars > self.max_chars + tolerance:
            raise ValueError("mean_chars must lie between min_chars and max_chars")
        return self


class TokenEstimate(StrictModel):
    """Token estimate with explicit interval and estimator parameters."""

    estimator: TokenEstimator
    chinese_chars_per_token: ChineseCharsPerToken
    english_chars_per_token: EnglishCharsPerToken
    total_tokens_lower: Count
    total_tokens_estimate: Count
    total_tokens_upper: Count

    @model_validator(mode="after")
    def _check_interval(self) -> "TokenEstimate":
        if not (self.total_tokens_lower <= self.total_tokens_estimate <= self.total_tokens_upper):
            raise ValueError(
                "token interval must satisfy lower <= estimate <= upper"
            )
        return self


class ChunkTrial(StrictModel):
    """Trial chunking outcome on the parsed sample files."""

    basis: FieldBasis
    parameters: ChunkTrialParameters
    sampled_file_count: Count
    total_chunks: Count | None
    chunks_per_file_mean: CharCount | None
    length_chars: ChunkLengthStats | None
    token_estimate: TokenEstimate | None

    @model_validator(mode="after")
    def _check_basis(self) -> "ChunkTrial":
        results = (
            self.total_chunks,
            self.chunks_per_file_mean,
            self.length_chars,
            self.token_estimate,
        )
        if self.basis is FieldBasis.UNKNOWN:
            if any(item is not None for item in results):
                raise ValueError(
                    "chunk trial results must be null when basis is unknown"
                )
            return self
        if self.sampled_file_count < 1:
            raise ValueError(
                "sampled_file_count must be at least 1 when chunk basis is measured or inferred"
            )
        # A genuinely empty but parsed document can produce a measured trial
        # with zero chunks. length_chars is null in that case (checked below),
        # while the chunk count, per-file mean and token estimate are known 0.
        required = (
            self.total_chunks,
            self.chunks_per_file_mean,
            self.token_estimate,
        )
        if any(item is None for item in required):
            raise ValueError(
                "chunk trial results are required when basis is measured or inferred"
            )
        assert self.total_chunks is not None
        assert self.chunks_per_file_mean is not None
        assert self.token_estimate is not None
        expected_mean = self.total_chunks / self.sampled_file_count
        if abs(self.chunks_per_file_mean - expected_mean) > CHUNKS_PER_FILE_TOLERANCE:
            raise ValueError(
                "chunks_per_file_mean must equal total_chunks / sampled_file_count"
            )
        if self.total_chunks == 0:
            if self.chunks_per_file_mean != 0:
                raise ValueError("chunks_per_file_mean must be 0 when total_chunks is 0")
            if self.length_chars is not None:
                raise ValueError("length_chars must be null when total_chunks is 0")
            if (
                self.token_estimate.total_tokens_lower != 0
                or self.token_estimate.total_tokens_estimate != 0
                or self.token_estimate.total_tokens_upper != 0
            ):
                raise ValueError("token estimates must be 0 when total_chunks is 0")
        else:
            if self.length_chars is None:
                raise ValueError("length_chars is required when total_chunks is positive")
            if self.length_chars.max_chars <= 0:
                raise ValueError("max_chars must be positive when total_chunks is positive")
        return self


# ---------------------------------------------------------------------------
# Extrapolation
# ---------------------------------------------------------------------------
class ExtrapolationParameter(StrictModel):
    """One named, non-negative parameter used by the extrapolation formula."""

    name: ParameterName
    value: CharCount
    unit: Text20


class Coverage(StrictModel):
    """Sampling coverage backing the extrapolation."""

    candidate_files: Count
    sampled_files: Count
    coverage_ratio: Ratio

    @model_validator(mode="after")
    def _check_ratio(self) -> "Coverage":
        if self.sampled_files > self.candidate_files:
            raise ValueError("sampled_files must not exceed candidate_files")
        expected = (
            self.sampled_files / self.candidate_files if self.candidate_files > 0 else 0.0
        )
        if abs(self.coverage_ratio - expected) > COVERAGE_RATIO_TOLERANCE:
            raise ValueError(
                "coverage_ratio must equal sampled_files / candidate_files (or 0 when candidate_files is 0)"
            )
        return self


class Extrapolation(StrictModel):
    """Full-corpus extrapolation formula, parameters, assumptions and confidence."""

    formula_id: ArtifactId
    formula_version: VersionString
    expression: Text300
    parameters: Annotated[
        list[ExtrapolationParameter], Field(max_length=MAX_EXTRAPOLATION_PARAMETERS)
    ]
    assumptions: Annotated[
        list[Text300], Field(max_length=MAX_EXTRAPOLATION_ASSUMPTIONS)
    ]
    coverage: Coverage
    confidence: Confidence

    @model_validator(mode="after")
    def _check_lists(self) -> "Extrapolation":
        names = [item.name for item in self.parameters]
        if len(names) != len(set(names)):
            raise ValueError("parameter names must be unique")
        if len(self.assumptions) != len(set(self.assumptions)):
            raise ValueError("assumptions must not contain duplicates")
        return self


class Limitation(StrictModel):
    """Known limitation of the analysis or its extrapolation."""

    code: IssueCode
    message: Text300


class ProfileWarning(Limitation):
    """Non-fatal warning raised while analyzing the sample."""

    severity: IssueSeverity


# ---------------------------------------------------------------------------
# Root model
# ---------------------------------------------------------------------------
class DocumentProfile(StrictModel):
    """Versioned, bounded, privacy-preserving local document analysis profile."""

    envelope: ProfileEnvelope
    sample: SampleDescriptor
    counts: ProfileCounts
    format_distribution: Annotated[
        list[FormatDistributionEntry], Field(max_length=MAX_FORMAT_ENTRIES)
    ]
    sampling: SamplingDesign
    files: Annotated[list[FileRecord], Field(max_length=MAX_SELECTED_FILES)]
    chunk_trial: ChunkTrial
    extrapolation: Extrapolation
    limitations: Annotated[list[Limitation], Field(max_length=MAX_LIMITATIONS)]
    warnings: Annotated[list[ProfileWarning], Field(max_length=MAX_WARNINGS)]

    @model_validator(mode="after")
    def _check_consistency(self) -> "DocumentProfile":
        config = self.envelope.config_snapshot
        counts = self.counts
        sampling = self.sampling

        if sampling.seed != config.seed:
            raise ValueError("sampling.seed must equal envelope.config_snapshot.seed")
        if counts.selected > config.max_selected_files:
            raise ValueError("counts.selected must not exceed config max_selected_files")
        if counts.discovered > config.max_scan_entries:
            raise ValueError("counts.discovered must not exceed config max_scan_entries")
        if counts.selected > counts.discovered:
            raise ValueError("counts.selected must not exceed counts.discovered")
        if len(self.files) != counts.selected:
            raise ValueError("files must contain exactly counts.selected records")
        if sampling.sampled_total != counts.selected:
            raise ValueError("sampling.sampled_total must equal counts.selected")
        if sampling.candidate_total > counts.discovered:
            raise ValueError("sampling.candidate_total must not exceed counts.discovered")

        formats = [entry.format for entry in self.format_distribution]
        if len(formats) != len(set(formats)):
            raise ValueError("format_distribution must not contain duplicate formats")
        if sum(entry.file_count for entry in self.format_distribution) != counts.selected:
            raise ValueError(
                "format_distribution file_count values must sum to counts.selected"
            )
        if sum(entry.total_bytes for entry in self.format_distribution) != sum(
            record.size_bytes for record in self.files
        ):
            raise ValueError(
                "format_distribution total_bytes must equal the sum of file size_bytes"
            )

        if self.chunk_trial.sampled_file_count > counts.succeeded:
            raise ValueError("chunk_trial.sampled_file_count must not exceed counts.succeeded")

        coverage = self.extrapolation.coverage
        if coverage.candidate_files != sampling.candidate_total:
            raise ValueError("extrapolation.coverage.candidate_files must equal sampling.candidate_total")
        if coverage.sampled_files != sampling.sampled_total:
            raise ValueError("extrapolation.coverage.sampled_files must equal sampling.sampled_total")

        confidence = self.extrapolation.confidence
        if counts.selected == 0 or counts.succeeded == 0:
            if confidence is not Confidence.LOW:
                raise ValueError(
                    "extrapolation confidence must be low when no files were analyzed"
                )
        if self.sample.representativeness in (
            SampleRepresentativeness.TEMPORARY_SAMPLE,
            SampleRepresentativeness.UNKNOWN,
        ):
            if confidence is not Confidence.LOW:
                raise ValueError(
                    "extrapolation confidence must be low for temporary or unknown samples"
                )
        if (
            self.sample.representativeness is SampleRepresentativeness.PARTIAL_TYPES
            and confidence is Confidence.HIGH
        ):
            raise ValueError(
                "extrapolation confidence must not be high when only partial types were sampled"
            )
        if sampling.sampled_total < MIN_HIGH_CONFIDENCE_FILES and confidence is Confidence.HIGH:
            raise ValueError(
                "extrapolation confidence must not be high for fewer than "
                f"{MIN_HIGH_CONFIDENCE_FILES} sampled files"
            )
        if counts.failed > counts.succeeded and confidence is Confidence.HIGH:
            raise ValueError(
                "extrapolation confidence must not be high when failures exceed successes"
            )
        return self


# ---------------------------------------------------------------------------
# Compatibility mapping onto the existing wizard summary
# ---------------------------------------------------------------------------
_LANGUAGE_ORDER = (
    Language.CHINESE,
    Language.ENGLISH,
    Language.CHINESE_ENGLISH_MIXED,
    Language.OTHER,
    Language.UNKNOWN,
)
_FORMAT_ORDER = tuple(FileFormat)


def _classify_language(ratio: LanguageRatio) -> Language:
    if ratio.chinese_percent >= 20.0 and ratio.english_percent >= 20.0:
        return Language.CHINESE_ENGLISH_MIXED
    if ratio.chinese_percent >= 20.0:
        return Language.CHINESE
    if ratio.english_percent >= 20.0:
        return Language.ENGLISH
    if ratio.other_percent >= 20.0:
        return Language.OTHER
    return Language.UNKNOWN


def _known_ratio(value: float) -> ShareRatioRange:
    rounded = round(value, 4)
    return ShareRatioRange(
        value_status=ValueStatus.KNOWN,
        preset=None,
        lower=rounded,
        upper=rounded,
        lower_inclusive=True,
        upper_inclusive=True,
        unit="percent",
    )


def to_analysis_result_summary(profile: DocumentProfile) -> AnalysisResultSummary:
    """Map a measured DocumentProfile onto ``AnalysisResultSummary`` (field 7).

    Conventions (also recorded in the exported schema's ``x-semantics``):

    * ``file_formats`` comes from ``format_distribution``; ``None`` when the
      sample is empty.
    * ``languages`` is the union of per-file classifications (>= 20% Chinese
      and >= 20% English -> ``chinese_english_mixed``); ``None`` when no file
      has a language ratio.
    * ``scan_ratio`` is the share of parsed files with known scan
      classification that are ``scanned`` or ``image_based`` (``mixed`` is not
      counted as fully scanned).
    * ``table_ratio`` is the share of parsed files with a known table_count
      that contain at least one table.
    * ``page_count`` is the sum of known per-file page counts.
    * ``text_density_chars_per_page`` is total known text characters divided
      by total known pages (only files with both values and pages > 0).
    * ``failed_file_count`` is ``counts.failed``; skipped files are not
      failures.
    """

    by_format = sorted(
        {entry.format for entry in profile.format_distribution}, key=_FORMAT_ORDER.index
    )
    file_formats = by_format or None

    languages: set[Language] = set()
    scan_known = 0
    scan_count = 0
    table_known = 0
    table_count = 0
    pages_known = 0
    total_pages = 0
    density_pages = 0
    density_chars = 0
    for record in profile.files:
        metrics = record.metrics
        if record.read_status is not ReadStatus.PARSED or metrics is None:
            continue
        if metrics.language_ratio is not None:
            languages.add(_classify_language(metrics.language_ratio))
        if metrics.scan_classification is not None:
            scan_known += 1
            if metrics.scan_classification in (
                ScanClassification.SCANNED,
                ScanClassification.IMAGE_BASED,
            ):
                scan_count += 1
        if metrics.table_count is not None:
            table_known += 1
            if metrics.table_count > 0:
                table_count += 1
        if metrics.page_count is not None:
            pages_known += 1
            total_pages += metrics.page_count
            if metrics.text_chars is not None and metrics.page_count > 0:
                density_pages += metrics.page_count
                density_chars += metrics.text_chars

    language_list = (
        sorted(languages, key=_LANGUAGE_ORDER.index) if languages else None
    )
    scan_ratio = (
        _known_ratio(100.0 * scan_count / scan_known) if scan_known else None
    )
    table_ratio = (
        _known_ratio(100.0 * table_count / table_known) if table_known else None
    )
    page_count_range = (
        PageCountRange(
            value_status=ValueStatus.KNOWN,
            preset=None,
            lower=total_pages,
            upper=total_pages,
            lower_inclusive=True,
            upper_inclusive=True,
            unit="pages",
        )
        if pages_known
        else None
    )
    text_density = (
        round(density_chars / density_pages, 4) if density_pages > 0 else None
    )

    return AnalysisResultSummary(
        file_formats=file_formats,
        languages=language_list,
        scan_ratio=scan_ratio,
        table_ratio=table_ratio,
        page_count=page_count_range,
        text_density_chars_per_page=text_density,
        failed_file_count=profile.counts.failed,
    )


# ---------------------------------------------------------------------------
# JSON Schema export
# ---------------------------------------------------------------------------
def export_document_profile_schema() -> dict[str, Any]:
    """Build the DocumentProfile JSON Schema (Draft 2020-12) from runtime models."""
    schema = DocumentProfile.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = DOCUMENT_PROFILE_SCHEMA_ID
    schema["title"] = "DocumentProfile"
    schema["description"] = (
        "Stage-5 local document analyzer profile (bounded aggregate statistics, "
        "no raw text/raw chunk content/full paths/secrets). Generated from the "
        "runtime Pydantic models in app/schemas/document_profile.py; do not edit by hand."
    )
    schema["x-schema-version"] = DOCUMENT_PROFILE_SCHEMA_VERSION
    schema["x-semantics"] = {
        "privacy": (
            "Aggregate counts, enum classifications and sanitized labels only. No document text, "
            "no chunk text, no secrets and no full local paths. sample.source_label is a label "
            "without path separators or '..' segments and without secret-like words. "
            "stratum_label is also checked for path separators and '..' segments."
        ),
        "field_basis": (
            "Every metric is paired with an explicit *_basis marker (measured/inferred/unknown). "
            "unknown requires the value to be null; measured/inferred requires a value. Unknown is "
            "never silently treated as zero. ChunkTrial.basis governs total_chunks, "
            "chunks_per_file_mean, length_chars and token_estimate together."
        ),
        "counts": (
            "counts.selected == counts.succeeded + counts.failed + counts.skipped; "
            "counts.selected <= counts.discovered; len(files) == counts.selected; "
            "counts.discovered <= config_snapshot.max_scan_entries; "
            "counts.selected <= config_snapshot.max_selected_files. "
            "skipped files (unsupported/too_large/skipped_by_rule) are not counted as failed."
        ),
        "format_distribution": (
            "Distribution over the selected sample files only (scope=selected). "
            "Entries have unique formats; file_count sums to counts.selected; total_bytes sums to "
            "the size_bytes of all files records."
        ),
        "sampling": (
            "sampling.sampled_total == counts.selected; sampling.candidate_total <= "
            "counts.discovered; sampling.not_sampled_total == candidate_total - sampled_total; "
            "stratum counts sum to the totals and each stratum's not_sampled_count equals "
            "candidate_count - sampled_count with a reason when positive. "
            "sampling.seed == envelope.config_snapshot.seed. not_sampled_reasons is non-empty iff "
            "not_sampled_total > 0. Strata are required when candidate_total > 0."
        ),
        "local_only": (
            "follow_symlinks=false, offline=true, external_calls_enabled=false, read_only=true. "
            "The analyzer makes no network calls."
        ),
        "page_sampling": (
            "page_sample.positions are 1-based, strictly ascending and bounded to 50 entries; "
            "the last position must not exceed page_count. all_pages requires the complete "
            "1..page_count sequence and page_count <= 50. seeded_random requires seed; other "
            "strategies require seed=null. Only paginated formats (pdf/word/ppt/image_scan) may "
            "carry page_sample."
        ),
        "chunk_trial": (
            "parameters.overlap_chars < target_chars. For non-unknown basis: "
            "sampled_file_count >= 1 and <= counts.succeeded; total_chunks, "
            "chunks_per_file_mean and token_estimate are required; chunks_per_file_mean equals "
            "total_chunks / sampled_file_count (absolute tolerance 0.01). If total_chunks == 0, "
            "length_chars is null and all token bounds are 0; otherwise length_chars is required "
            "with min <= p50 <= p90 <= max and mean within [min, max]. Token interval requires "
            "lower <= estimate <= upper."
        ),
        "extrapolation": (
            "formula_id/formula_version/expression identify the formula; parameters are unique "
            "named non-negative constants; assumptions are unique text lines. coverage matches "
            "sampling totals and coverage_ratio equals sampled_files/candidate_files "
            "(0 when candidate_files == 0, absolute tolerance 0.001). Confidence rules: low when "
            "no files were selected/analyzed, when representativeness is temporary_sample or "
            "unknown, or when failures exceed successes; at most medium for partial_types and "
            "never high with fewer than 5 sampled files or when failures exceed successes. "
            "Limitations/warnings are bounded and use stable snake_case codes."
        ),
        "json_schema_scope": (
            "The JSON Schema expresses structural constraints (types, enums, bounds, patterns, "
            "list/property limits, required fields). Cross-field invariants listed here are "
            "enforced by the runtime Pydantic models and app.core.document_profile_validation; "
            "they are not expressible in JSON Schema 2020-12."
        ),
        "compatibility_mapping": (
            "to_analysis_result_summary(profile) -> existing AnalysisResultSummary: "
            "file_formats from format_distribution; languages is the union of per-file "
            "classifications (>=20% Chinese and >=20% English -> chinese_english_mixed); "
            "scan_ratio is scanned_or_image_based / parsed files with known scan classification "
            "(mixed not counted); table_ratio is files with table_count>0 / parsed files with "
            "known table_count; page_count is the sum of known page counts as a known range; "
            "text_density_chars_per_page is total known text_chars / total known pages (pages>0); "
            "failed_file_count is counts.failed (skipped excluded). Fields without enough known "
            "data map to null, never to zero."
        ),
    }
    return schema
