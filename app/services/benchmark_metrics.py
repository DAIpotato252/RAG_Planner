"""Stage-7 deterministic benchmark aggregation, pass/fail verdicts and comparability.

All functions in this module are deterministic and offline.  They never read
the environment, touch the filesystem or perform network calls.

Design rules
------------
* ``None`` means *missing / unknown* and is never coerced to ``0``.
  ``0`` (or ``0.0``) is a valid measured value.
* Failed / timed-out / errored requests stay in the denominator of success,
  failure, timeout and retrieval-quality metrics.  Only samples explicitly
  marked ``outcome="invalid"`` are excluded, and their ratio is reported.
* Latency summaries are computed from the valid records that actually carry a
  measurement for the given stage.  A missing first token is never replaced by
  the full-answer time and the mean is never presented as P95.
* P50 / P95 / P99 follow ``protocol.statistics.percentile_method``:
  ``linear_interpolation`` uses ``h = (n - 1) * q``; ``nearest_rank`` uses
  index ``ceil(q * n) - 1``.
* Costs use ``usage x price snapshot``.  A missing usage dictionary, a usage
  key that is absent from the price snapshot, or a missing price snapshot makes
  the cost ``unknown`` / ``null`` (never ``0``).
* Verdict precedence: ``invalid`` > ``unknown`` > ``fail`` > ``partial`` >
  ``pass``.  Every verdict carries structured reasons.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Annotated, Any, Literal, NamedTuple, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.benchmark import (
    AggregateMetrics,
    BenchmarkProtocol,
    EvalQuestion,
    EvalSet,
    LatencySummary,
    MetricValue,
    NamedMetric,
    ScoringMethodRecord,
    ThresholdResult,
    ThresholdRule,
)
from app.schemas.common import (
    ArtifactId,
    CurrencySpec,
    Digest,
    FiniteNumber,
    StrictBool,
    StrictInt,
    TriState,
    ValueStatus,
    VersionString,
    canonical_json_digest,
    ensure_unique,
    non_blank_text,
)
from app.services.benchmark_contracts import validate_eval_set_against_protocol

__all__ = [
    "ANSWER_METRIC_ALIASES",
    "BenchmarkMetricsError",
    "AggregationResult",
    "AnswerCheckSummary",
    "ComparabilityReason",
    "ComparabilityResult",
    "CostAggregation",
    "EvaluationContext",
    "IntegrityIssue",
    "IntegrityReport",
    "PriceSnapshot",
    "RequestMetricsRecord",
    "RetrievalCounts",
    "SampleHandlingPolicy",
    "SemanticMetricSummary",
    "SemanticScoreRecord",
    "SemanticScoringSummary",
    "StagedLatencySummaries",
    "VerdictReason",
    "VerdictResult",
    "aggregate_benchmark",
    "check_comparability",
    "judge_verdict",
    "request_records_digest",
    "summarize_optional_semantic_scores",
    "verify_aggregation_integrity",
]


# ---------------------------------------------------------------------------
# Errors and helpers
# ---------------------------------------------------------------------------
class BenchmarkMetricsError(ValueError):
    """Machine-readable aggregation / verdict / integrity failure."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class _MetricsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_USAGE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_LATENCY_FIELDS = (
    "queue_ms",
    "first_token_ms",
    "first_char_ms",
    "full_answer_ms",
    "residency_ms",
    "embedding_ms",
    "retrieval_ms",
    "rerank_ms",
    "generation_ms",
    "client_total_ms",
    "server_total_ms",
)
_LATENCY_KEY_TO_FIELD = {
    "queue": "queue_ms",
    "first_token": "first_token_ms",
    "first_char": "first_char_ms",
    "full_answer": "full_answer_ms",
    "residency": "residency_ms",
    "embedding": "embedding_ms",
    "retrieval": "retrieval_ms",
    "rerank": "rerank_ms",
    "generation": "generation_ms",
    "client_total": "client_total_ms",
    "server_total": "server_total_ms",
}
_RETRIEVAL_STATUSES = (
    "ok",
    "empty",
    "error",
    "filtered",
    "timeout",
    "not_run",
    "not_applicable",
)
_RETRIEVAL_ZERO_STATUSES = frozenset({"empty", "error", "filtered", "timeout"})
_RETRIEVAL_SKIPPED_STATUSES = frozenset({"not_run", "not_applicable"})
_OUTCOME_STATUSES = ("success", "timeout", "failure", "error", "invalid")

_ANSWER_METRIC_ALIASES = {
    "exact_match": "string_exact_match",
    "answer_exact_match": "string_exact_match",
    "key_point_coverage_rate": "key_point_coverage",
    "citation_presence_rate": "citation_presence",
    "citation_support_rate": "citation_support",
    "citation_existence_rate": "citation_existence",
    "unsupported_answer_rate": "unsupported_answer",
    "refusal_rate": "refusal",
    "human_review_rate": "human_review_completion",
    "human_review_completion_rate": "human_review_completion",
}
ANSWER_METRIC_ALIASES = dict(_ANSWER_METRIC_ALIASES)

_CANONICAL_ANSWER_METRICS = (
    "key_point_coverage",
    "string_exact_match",
    "citation_presence",
    "citation_support",
    "citation_existence",
    "unsupported_answer",
    "refusal",
    "human_review_completion",
)

# Refusal markers are matched against NFKC-normalised, case-folded, whitespace
# collapsed answer text.
_REFUSAL_MARKERS = (
    "无法回答",
    "无法确定",
    "无法确认",
    "不能回答",
    "不能确定",
    "没有找到",
    "未找到",
    "不知道",
    "不清楚",
    "信息不足",
    "没有相关信息",
    "无相关信息",
    "无法提供",
    "i don't know",
    "i do not know",
    "cannot answer",
    "can't answer",
    "not enough information",
    "insufficient information",
    "no relevant information",
    "unable to answer",
    "cannot determine",
    "no information available",
    "i'm not sure",
)


def _single_line(text: str, limit: int = 500) -> str:
    cleaned = " ".join(str(text).split())
    if not cleaned:
        cleaned = "unspecified"
    return cleaned[:limit]


def _known(value: float, unit: str) -> MetricValue:
    return MetricValue(value_status=ValueStatus.KNOWN, value=value, unit=unit)


def _unknown(unit: str) -> MetricValue:
    return MetricValue(value_status=ValueStatus.UNKNOWN, value=None, unit=unit)


def _clip_ratio(value: float) -> float:
    return min(1.0, max(0.0, value))


def _rate(numerator: int, denominator: int) -> Any:
    if denominator <= 0:
        return _unknown("ratio")
    return _known(_clip_ratio(numerator / denominator), "ratio")


def _mean_ratio(values: Sequence[float]) -> Any:
    if not values:
        return _unknown("ratio")
    return _known(_clip_ratio(math.fsum(values) / len(values)), "ratio")


def _is_valid(record: "RequestMetricsRecord") -> bool:
    return record.outcome != "invalid"


def _answer_metric_canonical(name: str) -> str:
    return _ANSWER_METRIC_ALIASES.get(name, name)


def _normalize_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"\s+", " ", normalized).strip()


def _looks_like_refusal(answer_text: str) -> bool:
    normalized = _normalize_text(answer_text)
    return any(_normalize_text(marker) in normalized for marker in _REFUSAL_MARKERS)


def _percentile(sorted_values: Sequence[float], q: float, method: str) -> float:
    n = len(sorted_values)
    if method == "nearest_rank":
        index = max(0, math.ceil(q * n) - 1)
        return sorted_values[index]
    position = (n - 1) * q
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    fraction = position - lower
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * fraction


def _latency_summary(
    values_ms: Sequence[float], unit: str, percentile_method: str
) -> LatencySummary:
    if not values_ms:
        return LatencySummary(
            sample_count=0,
            p50=_unknown(unit),
            p95=_unknown(unit),
            p99=_unknown(unit),
            mean=_unknown(unit),
            min=_unknown(unit),
            max=_unknown(unit),
        )
    factor = 1000.0 if unit == "s" else 1.0
    values = sorted(value / factor for value in values_ms)
    return LatencySummary(
        sample_count=len(values),
        p50=_known(_percentile(values, 0.50, percentile_method), unit),
        p95=_known(_percentile(values, 0.95, percentile_method), unit),
        p99=_known(_percentile(values, 0.99, percentile_method), unit),
        mean=_known(math.fsum(values) / len(values), unit),
        min=_known(values[0], unit),
        max=_known(values[-1], unit),
    )


def _check_latency_input(value: float | None, name: str) -> float | None:
    if value is not None and value < 0:
        raise ValueError(f"{name} must not be negative")
    return value


# ---------------------------------------------------------------------------
# Input models
# ---------------------------------------------------------------------------
AnswerText = Annotated[str, Field(min_length=1, max_length=20000)]


class RequestMetricsRecord(_MetricsModel):
    """One request observation flattened for deterministic aggregation.

    Latencies are milliseconds; ``None`` means "not measured / unknown" while
    ``0`` is a valid measured zero.  ``retrieval_status`` describes the
    retrieval stage independently of the generation ``outcome``.
    """

    request_id: non_blank_text(200)
    question_id: non_blank_text(200) | None = None
    outcome: Literal["success", "timeout", "failure", "error", "invalid"]
    error_type: non_blank_text(200) | None = None
    retrieval_status: Literal[
        "ok", "empty", "error", "filtered", "timeout", "not_run", "not_applicable"
    ] = "not_applicable"
    retrieved_document_ids: Annotated[tuple[ArtifactId, ...], Field(max_length=200)] = ()
    retrieved_segment_ids: Annotated[tuple[ArtifactId, ...], Field(max_length=500)] = ()
    citations: Annotated[tuple[ArtifactId, ...], Field(max_length=500)] = ()
    permission_filtered_count: StrictInt = 0
    queue_ms: FiniteNumber | None = None
    first_token_ms: FiniteNumber | None = None
    first_char_ms: FiniteNumber | None = None
    full_answer_ms: FiniteNumber | None = None
    residency_ms: FiniteNumber | None = None
    embedding_ms: FiniteNumber | None = None
    retrieval_ms: FiniteNumber | None = None
    rerank_ms: FiniteNumber | None = None
    generation_ms: FiniteNumber | None = None
    client_total_ms: FiniteNumber | None = None
    server_total_ms: FiniteNumber | None = None
    answer_text: AnswerText | None = None
    refusal: StrictBool | None = None
    human_reviewed: StrictBool | None = None
    usage: dict[str, FiniteNumber] | None = None
    permission_violation: TriState = "unknown"
    # Optional extra context for staged measurements that are part of the
    # protocol but not of the raw observation envelope.

    @field_validator(*_LATENCY_FIELDS)
    @classmethod
    def _non_negative_latency(cls, value: float | None, info: Any) -> float | None:
        return _check_latency_input(value, info.field_name)

    @field_validator("retrieved_document_ids", "retrieved_segment_ids", "citations")
    @classmethod
    def _unique_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        ensure_unique(list(value))
        return value

    @model_validator(mode="after")
    def _retrieval_status_matches_payload(self) -> "RequestMetricsRecord":
        if (
            self.retrieved_document_ids or self.retrieved_segment_ids
        ) and self.retrieval_status != "ok":
            raise ValueError(
                "retrieved_document_ids/retrieved_segment_ids require "
                "retrieval_status='ok'; non-ok statuses carry no ranking"
            )
        return self

    @field_validator("permission_filtered_count")
    @classmethod
    def _non_negative_filtered(cls, value: int) -> int:
        if value < 0:
            raise ValueError("permission_filtered_count must not be negative")
        return value

    @field_validator("answer_text")
    @classmethod
    def _non_blank_answer(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("answer_text must contain non-whitespace characters")
        return value

    @field_validator("usage")
    @classmethod
    def _check_usage(
        cls, value: dict[str, float] | None
    ) -> dict[str, float] | None:
        if value is None:
            return None
        if len(value) > 32:
            raise ValueError("usage must not contain more than 32 keys")
        for key, amount in value.items():
            if not isinstance(key, str) or not _USAGE_KEY_PATTERN.fullmatch(key):
                raise ValueError(f"invalid usage key: {key!r}")
            if amount < 0:
                raise ValueError(f"usage amount for {key!r} must not be negative")
        return value


class PriceSnapshot(_MetricsModel):
    """Pinned unit prices used to turn token/unit usage into cost."""

    snapshot_id: non_blank_text(120)
    currency: CurrencySpec
    price_unit: Literal["per_unit", "per_1k_units", "per_1m_units"] = "per_unit"
    prices: dict[str, FiniteNumber]

    @field_validator("prices")
    @classmethod
    def _check_prices(cls, value: dict[str, float]) -> dict[str, float]:
        if not value:
            raise ValueError("prices must not be empty")
        if len(value) > 32:
            raise ValueError("prices must not contain more than 32 keys")
        for key, amount in value.items():
            if not isinstance(key, str) or not _USAGE_KEY_PATTERN.fullmatch(key):
                raise ValueError(f"invalid price key: {key!r}")
            if amount < 0:
                raise ValueError(f"price for {key!r} must not be negative")
        return value

    @property
    def scale(self) -> float:
        if self.price_unit == "per_1k_units":
            return 1000.0
        if self.price_unit == "per_1m_units":
            return 1_000_000.0
        return 1.0


# ---------------------------------------------------------------------------
# Policy and result models
# ---------------------------------------------------------------------------
class SampleHandlingPolicy(_MetricsModel):
    """Explicit denominators and missing-data handling used by an aggregation.

    Two aggregations are comparable only when they share this policy.
    """

    failure_requests_in_denominator: StrictBool = True
    timeout_requests_in_denominator: StrictBool = True
    invalid_requests_excluded: StrictBool = True
    empty_retrieval_counts_as_zero: StrictBool = True
    missing_latency_excluded_not_zero: StrictBool = True
    latency_sample_source: Literal["known_valid_requests"] = "known_valid_requests"
    retrieval_quality_denominator: Literal["valid_attempted_with_ground_truth"] = (
        "valid_attempted_with_ground_truth"
    )
    answer_denominator: Literal["valid_successful_answers"] = (
        "valid_successful_answers"
    )
    cost_total_denominator: Literal["all_recorded_requests"] = "all_recorded_requests"
    cost_per_success_denominator: Literal["successful_requests"] = "successful_requests"


class RetrievalCounts(_MetricsModel):
    valid_request_count: StrictInt = 0
    attempted_count: StrictInt = 0
    quality_sample_count: StrictInt = 0
    question_missing_count: StrictInt = 0
    ground_truth_missing_count: StrictInt = 0
    empty_result_count: StrictInt = 0
    no_result_count: StrictInt = 0
    error_count: StrictInt = 0
    timeout_count: StrictInt = 0
    filtered_status_count: StrictInt = 0
    not_run_count: StrictInt = 0
    not_applicable_count: StrictInt = 0
    permission_filtered_result_count: StrictInt = 0
    permission_violation_count: StrictInt = 0
    permission_violation_unknown_count: StrictInt = 0

    @model_validator(mode="after")
    def _non_negative(self) -> "RetrievalCounts":
        for name in self.__class__.model_fields:
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")
        return self


class AnswerCheckSummary(_MetricsModel):
    answer_sample_count: StrictInt = 0
    missing_answer_count: StrictInt = 0
    refusal_count: StrictInt = 0
    answerable_answer_count: StrictInt = 0
    answerable_refusal_count: StrictInt = 0
    unanswerable_answer_count: StrictInt = 0
    unanswerable_refusal_count: StrictInt = 0
    unknown_question_answer_count: StrictInt = 0
    unsupported_answer_count: StrictInt = 0
    unsupported_answer_denominator: StrictInt = 0
    citation_count: StrictInt = 0
    citation_matched_retrieved_count: StrictInt = 0
    citation_matched_known_source_count: StrictInt = 0
    known_source_given: StrictBool = False
    key_point_sample_count: StrictInt = 0
    key_point_count_total: StrictInt = 0
    key_point_covered_total: StrictInt = 0
    exact_match_sample_count: StrictInt = 0
    exact_match_count: StrictInt = 0
    human_review_required_request_count: StrictInt = 0
    human_review_completed_count: StrictInt = 0
    human_review_pending_count: StrictInt = 0
    human_review_rejected_count: StrictInt = 0
    human_review_complete: StrictBool = True

    @model_validator(mode="after")
    def _non_negative(self) -> "AnswerCheckSummary":
        for name in self.__class__.model_fields:
            if name == "known_source_given" or name == "human_review_complete":
                continue
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")
        return self


class StagedLatencySummaries(_MetricsModel):
    first_char_latency: LatencySummary
    embedding_latency: LatencySummary
    retrieval_latency: LatencySummary
    rerank_latency: LatencySummary
    generation_latency: LatencySummary
    client_total_latency: LatencySummary
    server_total_latency: LatencySummary


class CostAggregation(_MetricsModel):
    status: Literal["not_configured", "computed", "unknown", "currency_mismatch"]
    price_snapshot_id: non_blank_text(120) | None = None
    price_unit: Literal["per_unit", "per_1k_units", "per_1m_units"] | None = None
    currency: CurrencySpec | None = None
    total_cost: Any = None
    cost_per_successful_task: Any = None
    cost_per_request: Any = None
    total_request_count: StrictInt
    successful_request_count: StrictInt
    known_cost_request_count: StrictInt = 0
    unknown_cost_request_count: StrictInt = 0
    notes: tuple[non_blank_text(500), ...] = ()

    @model_validator(mode="after")
    def _check_cost(self) -> "CostAggregation":
        for name in (
            "total_request_count",
            "successful_request_count",
            "known_cost_request_count",
            "unknown_cost_request_count",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")
        if self.status == "not_configured":
            if any(
                item is not None
                for item in (
                    self.price_snapshot_id,
                    self.price_unit,
                    self.currency,
                    self.total_cost,
                    self.cost_per_successful_task,
                    self.cost_per_request,
                )
            ):
                raise ValueError(
                    "a not_configured cost must not carry snapshot, currency or values"
                )
        else:
            if (
                self.price_snapshot_id is None
                or self.price_unit is None
                or self.currency is None
            ):
                raise ValueError(
                    "cost status other than not_configured requires snapshot id, "
                    "price unit and currency"
                )
        return self


class AggregationResult(_MetricsModel):
    protocol_id: ArtifactId
    protocol_version: VersionString
    eval_set_id: ArtifactId | None = None
    eval_set_version: VersionString | None = None
    aggregate_metrics: AggregateMetrics
    timeout_rate: Any
    latency_missing_counts: dict[str, StrictInt]
    staged_latencies: StagedLatencySummaries
    retrieval_counts: RetrievalCounts
    answer_checks: AnswerCheckSummary
    metric_sample_counts: dict[str, StrictInt]
    cost: CostAggregation
    sample_handling: SampleHandlingPolicy = Field(default_factory=SampleHandlingPolicy)
    raw_request_count: StrictInt
    raw_request_digest: Digest
    definition_issues: tuple[non_blank_text(500), ...] = ()
    notes: tuple[non_blank_text(500), ...] = ()

    @model_validator(mode="after")
    def _check_result(self) -> "AggregationResult":
        if (self.eval_set_id is None) != (self.eval_set_version is None):
            raise ValueError("eval_set_id and eval_set_version must be set together")
        if self.raw_request_count < 0:
            raise ValueError("raw_request_count must not be negative")
        return self


# ---------------------------------------------------------------------------
# Optional semantic scoring
# ---------------------------------------------------------------------------
_SEMANTIC_LIMITATIONS = (
    "semantic and LLM-as-judge scores are optional, independent metrics; they are "
    "never merged into deterministic metrics or deterministic pass thresholds",
    "semantic scores depend on the judge model, prompt version and temperature; "
    "their method metadata must be recorded alongside the score",
    "unscored samples stay unknown and are never counted as zero",
)


class SemanticScoreRecord(_MetricsModel):
    request_id: non_blank_text(200)
    metric_name: Any
    score: FiniteNumber | None = None
    scored_by_method_id: ArtifactId
    rationale: non_blank_text(1000) | None = None

    @field_validator("metric_name")
    @classmethod
    def _metric_name(cls, value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(
            r"^[a-z][a-z0-9_]{0,63}$", value
        ):
            raise ValueError("metric_name must match ^[a-z][a-z0-9_]{0,63}$")
        return value

    @field_validator("score")
    @classmethod
    def _score_range(cls, value: float | None) -> float | None:
        if value is not None and not 0.0 <= value <= 1.0:
            raise ValueError("semantic score must be within 0..1")
        return value


class SemanticMetricSummary(_MetricsModel):
    metric_name: non_blank_text(120)
    method_id: ArtifactId
    value: Any
    sample_count: StrictInt
    known_count: StrictInt
    unknown_count: StrictInt

    @model_validator(mode="after")
    def _check_counts(self) -> "SemanticMetricSummary":
        if self.sample_count != self.known_count + self.unknown_count:
            raise ValueError("sample_count must equal known_count + unknown_count")
        return self


class SemanticScoringSummary(_MetricsModel):
    deterministic_metrics_modified: Literal[False] = False
    metrics: tuple[SemanticMetricSummary, ...] = ()
    methods: tuple[ScoringMethodRecord, ...] = ()
    limitations: tuple[non_blank_text(500), ...]
    notes: tuple[non_blank_text(500), ...] = ()


def summarize_optional_semantic_scores(
    scores: Sequence[SemanticScoreRecord], *, protocol: BenchmarkProtocol
) -> SemanticScoringSummary:
    """Summarise optional LLM-as-judge scores without touching deterministic metrics."""

    declared = {item.metric_name: item for item in protocol.metric_definitions.answer_metrics}
    method_by_id = {method.method_id: method for method in protocol.scoring_methods}
    grouped: dict[str, list[SemanticScoreRecord]] = {}
    for record in scores:
        definition = declared.get(record.metric_name)
        if definition is None:
            raise BenchmarkMetricsError(
                "semantic_metric_not_declared",
                f"semantic metric {record.metric_name!r} is not declared in "
                "protocol.metric_definitions.answer_metrics",
            )
        method = method_by_id.get(record.scored_by_method_id)
        if method is None:
            raise BenchmarkMetricsError(
                "semantic_scoring_method_not_found",
                f"scoring method {record.scored_by_method_id!r} is not declared in "
                "protocol.scoring_methods",
            )
        if method.method_type not in ("llm_judge", "hybrid"):
            raise BenchmarkMetricsError(
                "semantic_scoring_method_not_llm",
                f"semantic scoring requires an llm_judge or hybrid method, got "
                f"{method.method_type!r}",
            )
        if definition.scoring_method_id != record.scored_by_method_id:
            raise BenchmarkMetricsError(
                "semantic_scoring_method_mismatch",
                f"metric {record.metric_name!r} is declared with scoring method "
                f"{definition.scoring_method_id!r}, got "
                f"{record.scored_by_method_id!r}",
            )
        grouped.setdefault(record.metric_name, []).append(record)

    metrics: list[SemanticMetricSummary] = []
    used_method_ids: list[str] = []
    for definition in protocol.metric_definitions.answer_metrics:
        records = grouped.get(definition.metric_name)
        if not records:
            continue
        ordered = sorted(records, key=lambda item: (item.metric_name, item.request_id))
        known_scores = [item.score for item in ordered if item.score is not None]
        unknown_count = len(ordered) - len(known_scores)
        value = _mean_ratio(known_scores)
        metrics.append(
            SemanticMetricSummary(
                metric_name=definition.metric_name,
                method_id=definition.scoring_method_id,
                value=value,
                sample_count=len(ordered),
                known_count=len(known_scores),
                unknown_count=unknown_count,
            )
        )
        if definition.scoring_method_id not in used_method_ids:
            used_method_ids.append(definition.scoring_method_id)

    methods = tuple(
        method
        for method in protocol.scoring_methods
        if method.method_id in used_method_ids
    )
    notes: list[str] = []
    for definition in protocol.metric_definitions.answer_metrics:
        if definition.metric_name in grouped:
            continue
        method = method_by_id.get(definition.scoring_method_id)
        if method is not None and method.method_type in ("llm_judge", "hybrid"):
            notes.append(
                _single_line(
                    f"semantic_metric_without_scores: {definition.metric_name!r} has "
                    "no semantic score records and stays unknown"
                )
            )
    return SemanticScoringSummary(
        metrics=tuple(metrics),
        methods=methods,
        limitations=tuple(_single_line(item) for item in _SEMANTIC_LIMITATIONS),
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------
def _sort_records(
    records: Sequence[RequestMetricsRecord],
) -> list[RequestMetricsRecord]:
    ordered = sorted(records, key=lambda item: item.request_id)
    ids = [item.request_id for item in ordered]
    if len(ids) != len(set(ids)):
        duplicates = sorted({item for item in ids if ids.count(item) > 1})
        raise BenchmarkMetricsError(
            "duplicate_request_id",
            f"duplicate request_id values: {', '.join(duplicates)}",
        )
    return ordered


def request_records_digest(records: Sequence[RequestMetricsRecord]) -> str:
    """Canonical digest of request records, independent of input order."""

    ordered = sorted(records, key=lambda item: item.request_id)
    payload = [item.model_dump(mode="json") for item in ordered]
    return canonical_json_digest(payload)


def _cost_aggregation(
    records: Sequence[RequestMetricsRecord],
    protocol: BenchmarkProtocol,
    price_snapshot: PriceSnapshot | None,
) -> tuple[CostAggregation, list[str]]:
    total_requests = len(records)
    successful = sum(
        1 for item in records if _is_valid(item) and item.outcome == "success"
    )
    definition_issues: list[str] = []
    if price_snapshot is None:
        return (
            CostAggregation(
                status="not_configured",
                total_request_count=total_requests,
                successful_request_count=successful,
                known_cost_request_count=0,
                unknown_cost_request_count=total_requests,
                notes=("cost_snapshot_missing: no price snapshot was supplied",),
            ),
            definition_issues,
        )

    protocol_currency = protocol.metric_definitions.cost.currency
    if price_snapshot.currency != protocol_currency:
        message = _single_line(
            "cost_currency_mismatch: price snapshot currency "
            f"{price_snapshot.currency.code.value} does not match protocol cost "
            f"currency {protocol_currency.code.value}"
        )
        definition_issues.append(message)
        return (
            CostAggregation(
                status="currency_mismatch",
                price_snapshot_id=price_snapshot.snapshot_id,
                price_unit=price_snapshot.price_unit,
                currency=protocol_currency,
                total_cost=_unknown("major"),
                cost_per_successful_task=_unknown("major_currency_per_task"),
                cost_per_request=_unknown("major_currency_per_request"),
                total_request_count=total_requests,
                successful_request_count=successful,
                known_cost_request_count=0,
                unknown_cost_request_count=total_requests,
                notes=(message,),
            ),
            definition_issues,
        )

    costs: list[float | None] = []
    expected_keys = set(price_snapshot.prices)
    for record in records:
        if record.usage is None or set(record.usage) != expected_keys:
            costs.append(None)
            continue
        amount = math.fsum(
            record.usage[key] * price_snapshot.prices[key]
            for key in sorted(expected_keys)
        ) / price_snapshot.scale
        costs.append(amount)
    known_count = sum(1 for item in costs if item is not None)
    unknown_count = len(costs) - known_count
    notes: list[str] = []
    if total_requests == 0:
        total_cost = _unknown("major")
        notes.append("no_requests: total cost is unknown without requests")
    elif unknown_count > 0:
        total_cost = _unknown("major")
        notes.append(
            f"cost_unknown_usage_present: {unknown_count} of {total_requests} "
            "recorded requests have unknown usage or a usage key missing from the "
            "price snapshot"
        )
    else:
        total_cost = _known(math.fsum(item for item in costs if item is not None), "major")

    if total_cost.value_status is ValueStatus.KNOWN:
        total_value = total_cost.value
        assert total_value is not None
        if successful > 0:
            per_success = _known(total_value / successful, "major_currency_per_task")
        else:
            per_success = _unknown("major_currency_per_task")
            notes.append(
                "no_successful_requests: cost per successful task is unknown "
                "(zero denominator)"
            )
        if total_requests > 0:
            per_request = _known(
                total_value / total_requests, "major_currency_per_request"
            )
        else:
            per_request = _unknown("major_currency_per_request")
    else:
        per_success = _unknown("major_currency_per_task")
        per_request = _unknown("major_currency_per_request")

    all_computed = (
        total_cost.value_status is ValueStatus.KNOWN
        and per_success.value_status is ValueStatus.KNOWN
        and per_request.value_status is ValueStatus.KNOWN
    )
    if total_requests > 0:
        notes.append(
            "cost_total_denominator: all recorded requests (including invalid); "
            f"per-success denominator: {successful} successful requests"
        )
    return (
        CostAggregation(
            status="computed" if all_computed else "unknown",
            price_snapshot_id=price_snapshot.snapshot_id,
            price_unit=price_snapshot.price_unit,
            currency=protocol_currency,
            total_cost=total_cost,
            cost_per_successful_task=per_success,
            cost_per_request=per_request,
            total_request_count=total_requests,
            successful_request_count=successful,
            known_cost_request_count=known_count,
            unknown_cost_request_count=unknown_count,
            notes=tuple(_single_line(item) for item in notes[:50]),
        ),
        definition_issues,
    )


def _retrieval_metric_score(
    *,
    metric_name: str,
    k: int | None,
    ranking: Sequence[str],
    relevant: set[str],
) -> float:
    if not relevant:
        raise ValueError("relevant set must not be empty")
    if metric_name == "mrr":
        for index, item in enumerate(ranking, start=1):
            if item in relevant:
                return 1.0 / index
        return 0.0
    assert k is not None
    top = list(ranking[:k])
    hits = sum(1 for item in top if item in relevant)
    if metric_name == "recall_at_k":
        return hits / len(relevant)
    if metric_name == "precision_at_k":
        return hits / k
    if metric_name == "hit_rate_at_k":
        return 1.0 if hits > 0 else 0.0
    if metric_name == "ndcg_at_k":
        dcg = math.fsum(
            1.0 / math.log2(index + 2)
            for index, item in enumerate(top)
            if item in relevant
        )
        ideal_count = min(len(relevant), k)
        idcg = math.fsum(1.0 / math.log2(index + 2) for index in range(ideal_count))
        return _clip_ratio(dcg / idcg) if idcg > 0 else 0.0
    raise ValueError(f"unsupported retrieval metric: {metric_name!r}")


def _retrieval_ranking(
    record: RequestMetricsRecord,
    relevance_field: str,
    k: int | None,
) -> list[str]:
    if record.retrieval_status in _RETRIEVAL_ZERO_STATUSES:
        return []
    source = (
        record.retrieved_document_ids
        if relevance_field == "document"
        else record.retrieved_segment_ids
    )
    ranking = list(source)
    return ranking


def aggregate_benchmark(
    records: Sequence[RequestMetricsRecord],
    protocol: BenchmarkProtocol,
    *,
    eval_set: EvalSet | None = None,
    price_snapshot: PriceSnapshot | None = None,
    measurement_duration_seconds: float | None = None,
    relevance_field: Literal["document", "segment"] = "document",
    known_source_ids: Sequence[str] | None = None,
) -> AggregationResult:
    """Aggregate raw request records into one deterministic result."""

    if relevance_field not in ("document", "segment"):
        raise BenchmarkMetricsError(
            "invalid_relevance_field",
            "relevance_field must be 'document' or 'segment'",
        )
    if measurement_duration_seconds is not None:
        if (
            isinstance(measurement_duration_seconds, bool)
            or not isinstance(measurement_duration_seconds, (int, float))
            or not math.isfinite(measurement_duration_seconds)
            or measurement_duration_seconds <= 0
        ):
            raise BenchmarkMetricsError(
                "invalid_measurement_duration",
                "measurement_duration_seconds must be a finite positive number",
            )
    if eval_set is not None:
        validate_eval_set_against_protocol(eval_set, protocol)
        questions: dict[str, EvalQuestion] = {
            question.question_id: question for question in eval_set.questions
        }
        eval_set_id: str | None = eval_set.eval_set_id
        eval_set_version: str | None = eval_set.eval_set_version
    else:
        questions = {}
        eval_set_id = None
        eval_set_version = None

    ordered = _sort_records(records)
    total = len(ordered)
    records_by_outcome: dict[str, int] = {name: 0 for name in _OUTCOME_STATUSES}
    for record in ordered:
        records_by_outcome[record.outcome] += 1
    invalid = records_by_outcome["invalid"]
    valid = total - invalid
    successful = records_by_outcome["success"]
    timeout = records_by_outcome["timeout"]
    failed = records_by_outcome["failure"] + records_by_outcome["error"]
    valid_records = [record for record in ordered if _is_valid(record)]

    # ---- latency summaries ------------------------------------------------
    latency_unit = protocol.latency_definitions.unit
    percentile_method = protocol.statistics.percentile_method
    latency_missing_counts: dict[str, int] = {}
    latency_summaries: dict[str, LatencySummary] = {}
    for key, field_name in _LATENCY_KEY_TO_FIELD.items():
        values = [
            getattr(record, field_name)
            for record in valid_records
            if getattr(record, field_name) is not None
        ]
        latency_missing_counts[key] = len(valid_records) - len(values)
        latency_summaries[key] = _latency_summary(
            values, latency_unit, percentile_method
        )

    # ---- retrieval counts and metrics --------------------------------------
    notes: list[str] = []
    definition_issues: list[str] = []
    retrieval_counts_values = {
        "valid_request_count": len(valid_records),
        "attempted_count": 0,
        "quality_sample_count": 0,
        "question_missing_count": 0,
        "ground_truth_missing_count": 0,
        "empty_result_count": 0,
        "no_result_count": 0,
        "error_count": 0,
        "timeout_count": 0,
        "filtered_status_count": 0,
        "not_run_count": 0,
        "not_applicable_count": 0,
        "permission_filtered_result_count": 0,
        "permission_violation_count": 0,
        "permission_violation_unknown_count": 0,
    }
    quality_records: list[tuple[RequestMetricsRecord, set[str]]] = []
    for record in valid_records:
        if record.permission_filtered_count:
            retrieval_counts_values["permission_filtered_result_count"] += (
                record.permission_filtered_count
            )
        if record.permission_violation is True:
            retrieval_counts_values["permission_violation_count"] += 1
        elif record.permission_violation == "unknown":
            retrieval_counts_values["permission_violation_unknown_count"] += 1

        status = record.retrieval_status
        attempted = status not in _RETRIEVAL_SKIPPED_STATUSES
        if attempted:
            retrieval_counts_values["attempted_count"] += 1
        has_retrieved = bool(record.retrieved_document_ids or record.retrieved_segment_ids)
        if status == "empty" or (status == "ok" and not has_retrieved):
            retrieval_counts_values["empty_result_count"] += 1
        if status == "error":
            retrieval_counts_values["error_count"] += 1
        if status == "timeout":
            retrieval_counts_values["timeout_count"] += 1
        if status == "filtered":
            retrieval_counts_values["filtered_status_count"] += 1
        if status == "not_run":
            retrieval_counts_values["not_run_count"] += 1
        if status == "not_applicable":
            retrieval_counts_values["not_applicable_count"] += 1
        if status in _RETRIEVAL_ZERO_STATUSES or (
            status == "ok" and not has_retrieved
        ):
            retrieval_counts_values["no_result_count"] += 1

        question = (
            questions.get(record.question_id)
            if record.question_id is not None
            else None
        )
        if question is None:
            retrieval_counts_values["question_missing_count"] += 1
            continue
        if relevance_field == "document":
            expected = set(question.expected_document_ids)
        else:
            expected = set(question.expected_segment_ids)
        if not expected:
            retrieval_counts_values["ground_truth_missing_count"] += 1
            continue
        if not attempted:
            continue
        quality_records.append((record, expected))
    retrieval_counts_values["quality_sample_count"] = len(quality_records)

    retrieval_metrics: list[NamedMetric] = []
    metric_sample_counts: dict[str, int] = {}
    if eval_set is None:
        notes.append(
            _single_line(
                "eval_set_missing: retrieval and answer metrics stay unknown "
                "without an evaluation set"
            )
        )
    for definition in protocol.metric_definitions.retrieval_metrics:
        key = (
            f"{definition.metric_name}@{definition.k}"
            if definition.k is not None
            else definition.metric_name
        )
        if eval_set is None:
            retrieval_metrics.append(
                NamedMetric(
                    metric_name=definition.metric_name,
                    k=definition.k,
                    value=_unknown("ratio"),
                )
            )
            metric_sample_counts[key] = 0
            continue
        scores: list[float] = []
        for record, expected in quality_records:
            ranking = _retrieval_ranking(record, relevance_field, definition.k)
            scores.append(
                _retrieval_metric_score(
                    metric_name=definition.metric_name,
                    k=definition.k,
                    ranking=ranking,
                    relevant=expected,
                )
            )
        retrieval_metrics.append(
            NamedMetric(
                metric_name=definition.metric_name,
                k=definition.k,
                value=_mean_ratio(scores),
            )
        )
        metric_sample_counts[key] = len(scores)

    # ---- answer checks -----------------------------------------------------
    valid_success = [
        record
        for record in valid_records
        if record.outcome == "success"
    ]
    answer_records = [
        record for record in valid_success if record.answer_text is not None
    ]
    missing_answer_count = len(valid_success) - len(answer_records)

    known_source_set = (
        set(known_source_ids) if known_source_ids is not None else None
    )
    refusal_count = 0
    answerable_answer_count = 0
    answerable_refusal_count = 0
    unanswerable_answer_count = 0
    unanswerable_refusal_count = 0
    unknown_question_answer_count = 0
    unsupported_count = 0
    answerable_non_refusal_count = 0
    citation_count = 0
    citation_matched_retrieved = 0
    citation_matched_known = 0
    key_point_scores: list[float] = []
    key_point_count_total = 0
    key_point_covered_total = 0
    exact_match_scores: list[float] = []
    exact_match_count = 0

    for record in answer_records:
        assert record.answer_text is not None
        normalized_answer = _normalize_text(record.answer_text)
        refusal = (
            record.refusal
            if record.refusal is not None
            else _looks_like_refusal(record.answer_text)
        )
        if refusal:
            refusal_count += 1
        question = (
            questions.get(record.question_id)
            if record.question_id is not None
            else None
        )
        retrieved_set = set(record.retrieved_document_ids) | set(
            record.retrieved_segment_ids
        )
        for citation in record.citations:
            citation_count += 1
            if citation in retrieved_set:
                citation_matched_retrieved += 1
            if known_source_set is not None and citation in known_source_set:
                citation_matched_known += 1
        supported = any(citation in retrieved_set for citation in record.citations)
        if question is None:
            unknown_question_answer_count += 1
        elif question.question_type == "unanswerable":
            unanswerable_answer_count += 1
            if refusal:
                unanswerable_refusal_count += 1
        else:
            answerable_answer_count += 1
            if refusal:
                answerable_refusal_count += 1
            else:
                answerable_non_refusal_count += 1
                if not supported:
                    unsupported_count += 1
            if question.answer_key_points:
                points = question.answer_key_points
                covered = sum(
                    1
                    for point in points
                    if _normalize_text(point.text) in normalized_answer
                )
                key_point_scores.append(covered / len(points))
                key_point_count_total += len(points)
                key_point_covered_total += covered
            if question.reference_answer is not None:
                normalized_reference = _normalize_text(question.reference_answer)
                match = 1.0 if normalized_answer == normalized_reference else 0.0
                exact_match_scores.append(match)
                if match:
                    exact_match_count += 1

    answer_sample_count = len(answer_records)
    citation_presence_value = _rate(
        sum(1 for record in answer_records if record.citations), answer_sample_count
    )
    citation_support_value = (
        _known(_clip_ratio(citation_matched_retrieved / citation_count), "ratio")
        if citation_count > 0
        else _unknown("ratio")
    )
    if known_source_set is not None and citation_count > 0:
        citation_existence_value = _known(
            _clip_ratio(citation_matched_known / citation_count), "ratio"
        )
        citation_existence_samples = citation_count
    else:
        citation_existence_value = _unknown("ratio")
        citation_existence_samples = 0
    key_point_value = _mean_ratio(key_point_scores)
    exact_match_value = _mean_ratio(exact_match_scores)
    refusal_value = _rate(refusal_count, answer_sample_count)
    unsupported_value = _rate(unsupported_count, answerable_non_refusal_count)

    human_review_required = 0
    human_review_completed = 0
    human_review_pending = 0
    human_review_rejected = 0
    for record in valid_records:
        question = (
            questions.get(record.question_id)
            if record.question_id is not None
            else None
        )
        if question is None or not question.flags.requires_human_review:
            continue
        human_review_required += 1
        if record.human_reviewed is True:
            human_review_completed += 1
        elif record.human_reviewed is False:
            human_review_rejected += 1
        else:
            human_review_pending += 1
    human_review_complete = (
        human_review_required == 0 or human_review_completed == human_review_required
    )
    human_review_value = _rate(human_review_completed, human_review_required)

    answer_checks = AnswerCheckSummary(
        answer_sample_count=answer_sample_count,
        missing_answer_count=missing_answer_count,
        refusal_count=refusal_count,
        answerable_answer_count=answerable_answer_count,
        answerable_refusal_count=answerable_refusal_count,
        unanswerable_answer_count=unanswerable_answer_count,
        unanswerable_refusal_count=unanswerable_refusal_count,
        unknown_question_answer_count=unknown_question_answer_count,
        unsupported_answer_count=unsupported_count,
        unsupported_answer_denominator=answerable_non_refusal_count,
        citation_count=citation_count,
        citation_matched_retrieved_count=citation_matched_retrieved,
        citation_matched_known_source_count=citation_matched_known,
        known_source_given=known_source_set is not None,
        key_point_sample_count=len(key_point_scores),
        key_point_count_total=key_point_count_total,
        key_point_covered_total=key_point_covered_total,
        exact_match_sample_count=len(exact_match_scores),
        exact_match_count=exact_match_count,
        human_review_required_request_count=human_review_required,
        human_review_completed_count=human_review_completed,
        human_review_pending_count=human_review_pending,
        human_review_rejected_count=human_review_rejected,
        human_review_complete=human_review_complete,
    )

    computed_answer_metrics: dict[str, Any] = {
        "key_point_coverage": key_point_value,
        "string_exact_match": exact_match_value,
        "citation_presence": citation_presence_value,
        "citation_support": citation_support_value,
        "citation_existence": citation_existence_value,
        "unsupported_answer": unsupported_value,
        "refusal": refusal_value,
        "human_review_completion": human_review_value,
    }
    metric_sample_counts.update(
        {
            "key_point_coverage": len(key_point_scores),
            "string_exact_match": len(exact_match_scores),
            "citation_presence": answer_sample_count,
            "citation_support": citation_count,
            "citation_existence": citation_existence_samples,
            "unsupported_answer": answerable_non_refusal_count,
            "refusal": answer_sample_count,
            "human_review_completion": human_review_required,
        }
    )
    answer_metrics: list[NamedMetric] = []
    for definition in protocol.metric_definitions.answer_metrics:
        canonical = _answer_metric_canonical(definition.metric_name)
        value = computed_answer_metrics.get(canonical)
        if value is None:
            value = _unknown("ratio")
            notes.append(
                _single_line(
                    f"answer_metric_not_deterministic: {definition.metric_name!r} "
                    "cannot be computed deterministically; it stays unknown unless "
                    "optional semantic scores are summarised separately"
                )
            )
        answer_metrics.append(
            NamedMetric(
                metric_name=definition.metric_name,
                value=value,
                method_id=definition.scoring_method_id,
            )
        )

    # ---- cost --------------------------------------------------------------
    cost, cost_issues = _cost_aggregation(ordered, protocol, price_snapshot)
    definition_issues.extend(cost_issues)
    if cost.status == "not_configured":
        notes.append(
            _single_line("cost_not_configured: no price snapshot; cost fields are null")
        )

    # ---- rates and aggregate ----------------------------------------------
    success_rate = _rate(successful, valid)
    failure_rate = _rate(failed, valid)
    timeout_rate = _rate(timeout, valid)
    invalid_ratio = _rate(invalid, total)
    throughput = (
        _known(total / float(measurement_duration_seconds), "requests_per_second")
        if measurement_duration_seconds is not None
        else None
    )

    aggregate_notes = [_single_line(item) for item in notes if notes]
    if len(aggregate_notes) > 50:
        aggregate_notes = aggregate_notes[:50]

    aggregate_metrics = AggregateMetrics(
        sample_counts={
            "total_requests": total,
            "valid_requests": valid,
            "invalid_requests": invalid,
            "successful_requests": successful,
            "failed_requests": failed,
            "timeout_requests": timeout,
        },
        first_token_latency=latency_summaries["first_token"],
        full_answer_latency=latency_summaries["full_answer"],
        queue_latency=latency_summaries["queue"],
        residency_latency=latency_summaries["residency"],
        retrieval_latency=latency_summaries["retrieval"],
        retrieval_metrics=retrieval_metrics,
        answer_metrics=answer_metrics,
        success_rate=success_rate,
        failure_rate=failure_rate,
        throughput=throughput,
        cost_per_successful_task=(
            cost.cost_per_successful_task if cost.status != "not_configured" else None
        ),
        cost_per_request=(
            cost.cost_per_request if cost.status != "not_configured" else None
        ),
        currency=cost.currency if cost.status != "not_configured" else None,
        invalid_ratio=invalid_ratio,
        aggregation_notes=aggregate_notes,
    )

    staged_latencies = StagedLatencySummaries(
        first_char_latency=latency_summaries["first_char"],
        embedding_latency=latency_summaries["embedding"],
        retrieval_latency=latency_summaries["retrieval"],
        rerank_latency=latency_summaries["rerank"],
        generation_latency=latency_summaries["generation"],
        client_total_latency=latency_summaries["client_total"],
        server_total_latency=latency_summaries["server_total"],
    )

    retrieval_counts = RetrievalCounts(**retrieval_counts_values)
    metric_sample_counts_final = {
        key: int(value) for key, value in sorted(metric_sample_counts.items())
    }

    return AggregationResult(
        protocol_id=protocol.protocol_id,
        protocol_version=protocol.protocol_version,
        eval_set_id=eval_set_id,
        eval_set_version=eval_set_version,
        aggregate_metrics=aggregate_metrics,
        timeout_rate=timeout_rate,
        latency_missing_counts=latency_missing_counts,
        staged_latencies=staged_latencies,
        retrieval_counts=retrieval_counts,
        answer_checks=answer_checks,
        metric_sample_counts=metric_sample_counts_final,
        cost=cost,
        raw_request_count=total,
        raw_request_digest=request_records_digest(ordered),
        definition_issues=tuple(_single_line(item) for item in definition_issues),
        notes=tuple(_single_line(item) for item in notes if item)[:100],
    )


# ---------------------------------------------------------------------------
# Integrity verification
# ---------------------------------------------------------------------------
class IntegrityIssue(_MetricsModel):
    code: non_blank_text(120)
    message: non_blank_text(500)


class IntegrityReport(_MetricsModel):
    ok: StrictBool
    issues: tuple[IntegrityIssue, ...] = ()
    checked_request_count: StrictInt

    @model_validator(mode="after")
    def _consistent(self) -> "IntegrityReport":
        if self.ok and self.issues:
            raise ValueError("an ok integrity report must not carry issues")
        if not self.ok and not self.issues:
            raise ValueError("a failed integrity report requires at least one issue")
        return self


def _rate_matches(actual: Any, expected: Any) -> bool:
    if actual is None:
        return False
    if actual.value_status is not expected.value_status:
        return False
    if expected.value_status is ValueStatus.UNKNOWN:
        return True
    if actual.value is None or expected.value is None:
        return False
    return abs(actual.value - expected.value) <= 1e-9


def verify_aggregation_integrity(
    result: AggregationResult,
    records: Sequence[RequestMetricsRecord],
    *,
    expected_request_count: int | None = None,
    expected_request_digest: str | None = None,
) -> IntegrityReport:
    """Re-derive counts, rates and digest from raw records and compare them."""

    issues: list[IntegrityIssue] = []

    def add(code: str, message: str) -> None:
        issues.append(IntegrityIssue(code=code, message=_single_line(message)))

    ids = [record.request_id for record in records]
    duplicate_ids = sorted({item for item in ids if ids.count(item) > 1})
    if duplicate_ids:
        add(
            "duplicate_request_id",
            f"duplicate request_id values in supplied records: "
            f"{', '.join(duplicate_ids)}",
        )
    total = len(records)
    invalid = sum(1 for record in records if not _is_valid(record))
    valid = total - invalid
    successful = sum(
        1 for record in records if _is_valid(record) and record.outcome == "success"
    )
    timeout = sum(
        1 for record in records if _is_valid(record) and record.outcome == "timeout"
    )
    failed = sum(
        1
        for record in records
        if _is_valid(record) and record.outcome in ("failure", "error")
    )
    recomputed_counts = {
        "total_requests": total,
        "valid_requests": valid,
        "invalid_requests": invalid,
        "successful_requests": successful,
        "failed_requests": failed,
        "timeout_requests": timeout,
    }
    result_counts = result.aggregate_metrics.sample_counts
    for name, actual in recomputed_counts.items():
        reported = getattr(result_counts, name)
        if reported != actual:
            add(
                "sample_counts_mismatch",
                f"aggregate sample_counts.{name}={reported} does not match raw "
                f"records ({actual})",
            )
    if result.raw_request_count != total:
        add(
            "request_count_mismatch",
            f"result raw_request_count={result.raw_request_count} does not match "
            f"supplied records ({total})",
        )

    rate_checks = (
        ("success_rate", result.aggregate_metrics.success_rate, _rate(successful, valid)),
        ("failure_rate", result.aggregate_metrics.failure_rate, _rate(failed, valid)),
        ("timeout_rate", result.timeout_rate, _rate(timeout, valid)),
        ("invalid_ratio", result.aggregate_metrics.invalid_ratio, _rate(invalid, total)),
    )
    for name, actual_rate, expected_rate in rate_checks:
        if not _rate_matches(actual_rate, expected_rate):
            add(
                "rate_denominator_mismatch",
                f"{name} does not match the raw-record denominator "
                f"(expected {expected_rate.value_status.value}:{expected_rate.value}, "
                f"got "
                f"{None if actual_rate is None else actual_rate.value_status.value}:"
                f"{None if actual_rate is None else actual_rate.value})",
            )

    current_digest = request_records_digest(records)
    if current_digest != result.raw_request_digest:
        add(
            "request_digest_mismatch",
            "supplied records do not match the digest stored in the aggregation "
            "result",
        )
    if expected_request_count is not None:
        if total < expected_request_count:
            add(
                "missing_requests",
                f"expected at least {expected_request_count} requests, got {total}",
            )
        elif total > expected_request_count:
            add(
                "unexpected_requests",
                f"expected at most {expected_request_count} requests, got {total}",
            )
    if expected_request_digest is not None and current_digest != expected_request_digest:
        add(
            "request_digest_mismatch",
            "supplied records do not match the expected request digest",
        )

    return IntegrityReport(
        ok=not issues,
        issues=tuple(issues),
        checked_request_count=total,
    )


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------
class EvaluationContext(_MetricsModel):
    """Run-level context that cannot be read from aggregated metrics alone."""

    run_status: Literal["completed", "partial", "failed", "invalid"] = "completed"
    environment_status: Literal["available", "unavailable", "unknown"] = "available"
    harness_status: Literal["ok", "failed", "unknown"] = "ok"
    definition_consistent: TriState = True
    definition_issues: tuple[non_blank_text(500), ...] = ()
    test_failure_count: StrictInt = 0
    expected_valid_requests: StrictInt | None = None

    @field_validator("test_failure_count")
    @classmethod
    def _non_negative_failures(cls, value: int) -> int:
        if value < 0:
            raise ValueError("test_failure_count must not be negative")
        return value

    @field_validator("expected_valid_requests")
    @classmethod
    def _non_negative_expected(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("expected_valid_requests must not be negative")
        return value


class VerdictReason(_MetricsModel):
    code: non_blank_text(120)
    category: Literal[
        "metric_below_threshold",
        "test_failure",
        "environment_unavailable",
        "insufficient_data",
        "definition_inconsistent",
        "human_review_incomplete",
        "other",
    ]
    message: non_blank_text(500)
    rule_id: ArtifactId | None = None
    metric_name: non_blank_text(120) | None = None
    observed: Any = None
    threshold: FiniteNumber | None = None


class VerdictResult(_MetricsModel):
    outcome: Literal["pass", "fail", "partial", "invalid", "unknown"]
    reasons: tuple[VerdictReason, ...] = ()
    threshold_results: tuple[ThresholdResult, ...] = ()


def _reason(
    code: str,
    category: str,
    message: str,
    *,
    rule_id: str | None = None,
    metric_name: str | None = None,
    observed: Any = None,
    threshold: float | None = None,
) -> VerdictReason:
    return VerdictReason(
        code=code,
        category=category,  # type: ignore[arg-type]
        message=_single_line(message),
        rule_id=rule_id,
        metric_name=metric_name,
        observed=observed,
        threshold=threshold,
    )


_LATENCY_METRIC_ALIASES = {
    "first_token": "first_token_latency",
    "full_answer": "full_answer_latency",
    "queue": "queue_latency",
    "residency": "residency_latency",
    "retrieval": "retrieval_latency",
    "first_char": "first_char_latency",
    "embedding": "embedding_latency",
    "rerank": "rerank_latency",
    "generation": "generation_latency",
    "client_total": "client_total_latency",
    "server_total": "server_total_latency",
}
_LATENCY_STATISTICS = ("mean", "p50", "p95", "p99", "min", "max")
_SCALAR_METRICS = {
    "success_rate": "success_rate",
    "invalid_ratio": "invalid_ratio",
    "failure_rate": "mean",
    "timeout_rate": "mean",
    "throughput": "mean",
    "cost_per_successful_task": "mean",
    "cost_per_request": "mean",
}
_SCALAR_UNITS = {
    "success_rate": "ratio",
    "invalid_ratio": "ratio",
    "failure_rate": "ratio",
    "timeout_rate": "ratio",
    "throughput": "requests_per_second",
    "cost_per_successful_task": "major_currency_per_task",
    "cost_per_request": "major_currency_per_request",
}


class _Resolution(NamedTuple):
    value: Any
    error_code: str | None = None
    error_message: str | None = None


def _latency_summary_for(result: AggregationResult, name: str) -> LatencySummary | None:
    aggregate = result.aggregate_metrics
    mapping = {
        "first_token_latency": aggregate.first_token_latency,
        "full_answer_latency": aggregate.full_answer_latency,
        "queue_latency": aggregate.queue_latency,
        "residency_latency": aggregate.residency_latency,
        "retrieval_latency": aggregate.retrieval_latency,
        "first_char_latency": result.staged_latencies.first_char_latency,
        "embedding_latency": result.staged_latencies.embedding_latency,
        "rerank_latency": result.staged_latencies.rerank_latency,
        "generation_latency": result.staged_latencies.generation_latency,
        "client_total_latency": result.staged_latencies.client_total_latency,
        "server_total_latency": result.staged_latencies.server_total_latency,
    }
    return mapping.get(name)


def _scalar_metric_value(result: AggregationResult, name: str) -> Any:
    aggregate = result.aggregate_metrics
    if name == "success_rate":
        return aggregate.success_rate
    if name == "invalid_ratio":
        return aggregate.invalid_ratio
    if name == "failure_rate":
        return aggregate.failure_rate if aggregate.failure_rate is not None else _unknown("ratio")
    if name == "timeout_rate":
        return result.timeout_rate
    if name == "throughput":
        return (
            aggregate.throughput
            if aggregate.throughput is not None
            else _unknown("requests_per_second")
        )
    if name == "cost_per_successful_task":
        return (
            aggregate.cost_per_successful_task
            if aggregate.cost_per_successful_task is not None
            else _unknown("major_currency_per_task")
        )
    return (
        aggregate.cost_per_request
        if aggregate.cost_per_request is not None
        else _unknown("major_currency_per_request")
    )


def _resolve_threshold_metric(
    result: AggregationResult, protocol: BenchmarkProtocol, rule: ThresholdRule
) -> _Resolution:
    def error(code: str, message: str) -> _Resolution:
        return _Resolution(_unknown(rule.unit), code, message)

    metric_name = rule.metric_name
    latency_name = _LATENCY_METRIC_ALIASES.get(metric_name, metric_name)
    summary = _latency_summary_for(result, latency_name)
    if summary is not None:
        if rule.statistic not in _LATENCY_STATISTICS:
            return error(
                "statistic_mismatch",
                f"latency metric {metric_name!r} supports mean/p50/p95/p99/min/max "
                f"statistics, got {rule.statistic!r}",
            )
        value = getattr(summary, rule.statistic)
        if value is None:
            value = _unknown(summary.p50.unit)
        if value.unit != rule.unit:
            return error(
                "unit_mismatch",
                f"observed unit {value.unit!r} does not match rule unit {rule.unit!r}",
            )
        return _Resolution(value)

    if metric_name in _SCALAR_METRICS:
        expected_statistic = _SCALAR_METRICS[metric_name]
        if rule.statistic != expected_statistic:
            return error(
                "statistic_mismatch",
                f"metric {metric_name!r} requires statistic {expected_statistic!r}, "
                f"got {rule.statistic!r}",
            )
        value = _scalar_metric_value(result, metric_name)
        if value.unit != rule.unit:
            return error(
                "unit_mismatch",
                f"observed unit {value.unit!r} does not match rule unit {rule.unit!r}",
            )
        return _Resolution(value)

    if "@" in metric_name:
        base, _, k_text = metric_name.partition("@")
    else:
        base, k_text = metric_name, ""
    retrieval_definitions = [
        item
        for item in protocol.metric_definitions.retrieval_metrics
        if item.metric_name == base
    ]
    if retrieval_definitions:
        if k_text:
            if not k_text.isdigit() or int(k_text) < 1:
                return error(
                    "metric_not_defined",
                    f"metric {metric_name!r} has an invalid k qualifier",
                )
            k = int(k_text)
            matches = [item for item in retrieval_definitions if item.k == k]
            if not matches:
                return error(
                    "metric_not_defined",
                    f"protocol declares no retrieval metric {base!r} with k={k}",
                )
        else:
            matches = retrieval_definitions
            if len(matches) > 1:
                return error(
                    "metric_ambiguous",
                    f"metric {base!r} is declared with several values of k; use "
                    f"{base!r}@K in the threshold rule",
                )
        definition = matches[0]
        if rule.statistic != "mean":
            return error(
                "statistic_mismatch",
                f"retrieval metric {metric_name!r} requires statistic 'mean', got "
                f"{rule.statistic!r}",
            )
        for named in result.aggregate_metrics.retrieval_metrics:
            if named.metric_name == definition.metric_name and named.k == definition.k:
                if named.value.unit != rule.unit:
                    return error(
                        "unit_mismatch",
                        f"observed unit {named.value.unit!r} does not match rule unit "
                        f"{rule.unit!r}",
                    )
                return _Resolution(named.value)
        return error(
            "metric_not_defined",
            f"retrieval metric {metric_name!r} is missing from the aggregation result",
        )

    answer_definitions = [
        item
        for item in protocol.metric_definitions.answer_metrics
        if item.metric_name == metric_name
    ]
    if answer_definitions:
        if rule.statistic != "mean":
            return error(
                "statistic_mismatch",
                f"answer metric {metric_name!r} requires statistic 'mean', got "
                f"{rule.statistic!r}",
            )
        for named in result.aggregate_metrics.answer_metrics:
            if named.metric_name == metric_name:
                if named.value.unit != rule.unit:
                    return error(
                        "unit_mismatch",
                        f"observed unit {named.value.unit!r} does not match rule unit "
                        f"{rule.unit!r}",
                    )
                return _Resolution(named.value)
        return error(
            "metric_not_defined",
            f"answer metric {metric_name!r} is missing from the aggregation result",
        )

    return error(
        "metric_not_defined",
        f"metric {metric_name!r} is not declared by the protocol and is not a "
        "built-in aggregate metric",
    )


def _compare_threshold(observed: float, comparator: str, threshold: float) -> bool:
    if comparator == ">=":
        return observed >= threshold
    if comparator == ">":
        return observed > threshold
    if comparator == "<=":
        return observed <= threshold
    if comparator == "<":
        return observed < threshold
    return observed == threshold


def judge_verdict(
    result: AggregationResult,
    protocol: BenchmarkProtocol,
    context: EvaluationContext | None = None,
) -> VerdictResult:
    """Apply the protocol pass criteria and return a structured verdict."""

    ctx = context or EvaluationContext()
    reasons_invalid: list[VerdictReason] = []
    reasons_unknown: list[VerdictReason] = []
    reasons_fail: list[VerdictReason] = []
    reasons_partial: list[VerdictReason] = []

    definition_issues: list[str] = []
    if (
        result.protocol_id != protocol.protocol_id
        or result.protocol_version != protocol.protocol_version
    ):
        definition_issues.append(
            f"aggregation result belongs to protocol {result.protocol_id!r} "
            f"v{result.protocol_version!r}, not {protocol.protocol_id!r} "
            f"v{protocol.protocol_version!r}"
        )
    if result.eval_set_id is not None and (
        result.eval_set_id != protocol.dataset.eval_set_id
        or result.eval_set_version != protocol.dataset.eval_set_version
    ):
        definition_issues.append(
            f"aggregation result belongs to eval set {result.eval_set_id!r} "
            f"v{result.eval_set_version!r}, not "
            f"{protocol.dataset.eval_set_id!r} "
            f"v{protocol.dataset.eval_set_version!r}"
        )
    definition_issues.extend(result.definition_issues)
    definition_issues.extend(ctx.definition_issues)
    definition_bad = bool(definition_issues) or ctx.definition_consistent is False
    if definition_bad:
        message = (
            "; ".join(definition_issues)
            if definition_issues
            else "definition consistency was reported as inconsistent"
        )
        reasons_invalid.append(
            _reason(
                "definition_inconsistent",
                "definition_inconsistent",
                message,
            )
        )
    elif ctx.definition_consistent == "unknown":
        reasons_unknown.append(
            _reason(
                "definition_consistency_unknown",
                "definition_inconsistent",
                "definition consistency is unknown; the run cannot be judged",
            )
        )

    if ctx.run_status == "failed":
        reasons_invalid.append(
            _reason(
                "run_failed",
                "test_failure",
                "the run status is failed; no valid verdict can be derived",
            )
        )
    elif ctx.run_status == "invalid":
        reasons_invalid.append(
            _reason(
                "run_invalid",
                "test_failure",
                "the run status is invalid; no valid verdict can be derived",
            )
        )

    if ctx.environment_status == "unavailable":
        reasons_invalid.append(
            _reason(
                "environment_unavailable",
                "environment_unavailable",
                "the measurement environment is unavailable",
            )
        )
    elif ctx.environment_status == "unknown":
        reasons_unknown.append(
            _reason(
                "environment_status_unknown",
                "environment_unavailable",
                "the measurement environment status is unknown",
            )
        )

    if ctx.harness_status == "failed" or ctx.test_failure_count > 0:
        reasons_invalid.append(
            _reason(
                "test_failure",
                "test_failure",
                "the benchmark harness failed "
                f"(harness_status={ctx.harness_status!r}, "
                f"test_failure_count={ctx.test_failure_count})",
            )
        )
    elif ctx.harness_status == "unknown":
        reasons_unknown.append(
            _reason(
                "test_status_unknown",
                "test_failure",
                "the benchmark harness status is unknown",
            )
        )

    answer_checks = result.answer_checks
    if not answer_checks.human_review_complete:
        reasons_invalid.append(
            _reason(
                "human_review_incomplete",
                "human_review_incomplete",
                "required human review is incomplete: "
                f"required={answer_checks.human_review_required_request_count}, "
                f"completed={answer_checks.human_review_completed_count}, "
                f"pending={answer_checks.human_review_pending_count}, "
                f"rejected={answer_checks.human_review_rejected_count}",
            )
        )

    counts = result.aggregate_metrics.sample_counts
    if counts.total_requests == 0 or counts.valid_requests == 0:
        reasons_invalid.append(
            _reason(
                "insufficient_data",
                "insufficient_data",
                f"no valid requests to judge (total={counts.total_requests}, "
                f"valid={counts.valid_requests}, invalid={counts.invalid_requests})",
            )
        )

    threshold_results: list[ThresholdResult] = []
    for rule in protocol.thresholds.pass_criteria:
        resolution = _resolve_threshold_metric(result, protocol, rule)
        if resolution.error_code is not None:
            message = _single_line(
                resolution.error_message or "threshold metric could not be resolved"
            )
            threshold_results.append(
                ThresholdResult(
                    rule_id=rule.rule_id,
                    metric_name=rule.metric_name,
                    statistic=rule.statistic,
                    comparator=rule.comparator,
                    threshold=rule.threshold,
                    unit=rule.unit,
                    observed=_unknown(rule.unit),
                    outcome="invalid",
                    reason=message,
                )
            )
            reasons_invalid.append(
                _reason(
                    "definition_inconsistent",
                    "definition_inconsistent",
                    f"rule {rule.rule_id}: {message}",
                    rule_id=rule.rule_id,
                    metric_name=rule.metric_name,
                    observed=_unknown(rule.unit),
                    threshold=rule.threshold,
                )
            )
            continue
        observed = resolution.value
        if observed.value_status is ValueStatus.UNKNOWN:
            outcome = (
                "fail"
                if protocol.thresholds.unknown_metric_outcome == "fail"
                else "invalid"
            )
            threshold_results.append(
                ThresholdResult(
                    rule_id=rule.rule_id,
                    metric_name=rule.metric_name,
                    statistic=rule.statistic,
                    comparator=rule.comparator,
                    threshold=rule.threshold,
                    unit=rule.unit,
                    observed=observed,
                    outcome=outcome,
                    reason="metric value is unknown",
                )
            )
            reason = _reason(
                "metric_unknown",
                "insufficient_data",
                f"rule {rule.rule_id}: metric {rule.metric_name!r} "
                f"({rule.statistic}) is unknown",
                rule_id=rule.rule_id,
                metric_name=rule.metric_name,
                observed=observed,
                threshold=rule.threshold,
            )
            if outcome == "fail":
                reasons_fail.append(reason)
            else:
                reasons_invalid.append(reason)
            continue
        assert observed.value is not None
        passed = _compare_threshold(
            observed.value, rule.comparator, rule.threshold
        )
        threshold_results.append(
            ThresholdResult(
                rule_id=rule.rule_id,
                metric_name=rule.metric_name,
                statistic=rule.statistic,
                comparator=rule.comparator,
                threshold=rule.threshold,
                unit=rule.unit,
                observed=observed,
                outcome="pass" if passed else "fail",
                reason=None,
            )
        )
        if not passed:
            reasons_fail.append(
                _reason(
                    "metric_threshold_failed",
                    "metric_below_threshold",
                    f"rule {rule.rule_id}: metric {rule.metric_name!r} "
                    f"{rule.statistic}={observed.value} fails "
                    f"{rule.comparator} {rule.threshold} {rule.unit}",
                    rule_id=rule.rule_id,
                    metric_name=rule.metric_name,
                    observed=observed,
                    threshold=rule.threshold,
                )
            )

    if ctx.run_status == "partial":
        reasons_partial.append(
            _reason(
                "run_status_partial",
                "insufficient_data",
                "the run status is partial; not all planned requests completed",
            )
        )
    if (
        ctx.expected_valid_requests is not None
        and counts.valid_requests < ctx.expected_valid_requests
    ):
        reasons_partial.append(
            _reason(
                "insufficient_data",
                "insufficient_data",
                f"valid requests {counts.valid_requests} fewer than expected "
                f"{ctx.expected_valid_requests}",
            )
        )

    all_reasons = tuple(
        reasons_invalid + reasons_unknown + reasons_fail + reasons_partial
    )
    if reasons_invalid:
        outcome = "invalid"
    elif reasons_unknown:
        outcome = "unknown"
    elif reasons_fail:
        outcome = "fail"
    elif reasons_partial:
        outcome = "partial"
    else:
        outcome = "pass"
    return VerdictResult(
        outcome=outcome,
        reasons=all_reasons,
        threshold_results=tuple(threshold_results),
    )


# ---------------------------------------------------------------------------
# Comparability
# ---------------------------------------------------------------------------
class ComparabilityReason(_MetricsModel):
    code: non_blank_text(120)
    message: non_blank_text(500)
    field: non_blank_text(120) | None = None


class ComparabilityResult(_MetricsModel):
    comparable: StrictBool
    reasons: tuple[ComparabilityReason, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> "ComparabilityResult":
        if self.comparable and self.reasons:
            raise ValueError("a comparable result must not carry reasons")
        if not self.comparable and not self.reasons:
            raise ValueError("an incomparable result requires reasons")
        return self


_COMPARED_PROTOCOL_FIELDS = (
    "protocol_id",
    "protocol_version",
    "dataset",
    "metric_definitions",
    "statistics",
    "environment",
    "params",
    "load",
    "candidates",
    "scoring_methods",
    "latency_definitions",
    "thresholds",
)


def _field_dump(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value


def check_comparability(
    left_protocol: BenchmarkProtocol,
    right_protocol: BenchmarkProtocol,
    *,
    left_result: AggregationResult | None = None,
    right_result: AggregationResult | None = None,
) -> ComparabilityResult:
    """Return whether two protocols (and optional results) are comparable."""

    reasons: list[ComparabilityReason] = []

    def add(code: str, field: str, message: str) -> None:
        reasons.append(
            ComparabilityReason(
                code=code, field=_single_line(field, 120), message=_single_line(message)
            )
        )

    for field_name in _COMPARED_PROTOCOL_FIELDS:
        left_value = _field_dump(getattr(left_protocol, field_name))
        right_value = _field_dump(getattr(right_protocol, field_name))
        if left_value != right_value:
            add(
                f"{field_name}_mismatch",
                field_name,
                f"protocol field {field_name!r} differs between the two aggregations",
            )

    results_present = (left_result is not None, right_result is not None)
    if any(results_present) and not all(results_present):
        add(
            "sample_handling_missing",
            "sample_handling",
            "both aggregation results are required to compare sample handling",
        )
    else:
        for label, protocol, result in (
            ("left", left_protocol, left_result),
            ("right", right_protocol, right_result),
        ):
            if result is None:
                continue
            if (
                result.protocol_id != protocol.protocol_id
                or result.protocol_version != protocol.protocol_version
            ):
                add(
                    "result_protocol_mismatch",
                    f"{label}_result.protocol_id",
                    f"the {label} aggregation result belongs to protocol "
                    f"{result.protocol_id!r} v{result.protocol_version!r}, not "
                    f"{protocol.protocol_id!r} v{protocol.protocol_version!r}",
                )
            if (
                result.eval_set_id != protocol.dataset.eval_set_id
                or result.eval_set_version != protocol.dataset.eval_set_version
            ):
                add(
                    "result_eval_set_mismatch",
                    f"{label}_result.eval_set",
                    f"the {label} aggregation result belongs to eval set "
                    f"{result.eval_set_id!r} v{result.eval_set_version!r}, not "
                    f"{protocol.dataset.eval_set_id!r} "
                    f"v{protocol.dataset.eval_set_version!r}",
                )
        if left_result is not None and right_result is not None:
            left_policy = left_result.sample_handling.model_dump(mode="json")
            right_policy = right_result.sample_handling.model_dump(mode="json")
            if left_policy != right_policy:
                for name in SampleHandlingPolicy.model_fields:
                    if left_policy.get(name) != right_policy.get(name):
                        add(
                            "sample_handling_mismatch",
                            f"sample_handling.{name}",
                            f"sample handling differs for {name!r} "
                            f"(left={left_policy.get(name)!r}, "
                            f"right={right_policy.get(name)!r})",
                        )

    if not reasons:
        return ComparabilityResult(comparable=True, reasons=())
    return ComparabilityResult(comparable=False, reasons=tuple(reasons))
