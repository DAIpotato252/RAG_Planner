"""Stage-7 PoC benchmark, evaluation-set and calibration contracts.

This module is purely additive: it does not change any stage-1..6 contract.
It defines strictly-versioned, strict (``extra="forbid"``, frozen) models for the
PoC benchmark workflow:

* :class:`BenchmarkProtocol` - the pre-registered measurement protocol (goal,
  scope, candidates, dataset version, environment, model/retrieval parameters,
  load profile, latency definitions, metric definitions, thresholds, failure /
  invalid rules, statistics).
* :class:`EvalSet` / :class:`EvalQuestion` - the versioned evaluation set with
  explicit ``ground_truth_origin`` (human / domain expert / model-assisted).
  Model-assisted ground truth must be human reviewed and must never be produced
  by the model under test (enforced by cross-validation in
  :mod:`app.services.benchmark_contracts`).
* :class:`CandidateConfig`, :class:`RunManifest`, :class:`BenchmarkRun`,
  :class:`RawRequestObservation`, :class:`AggregateMetrics`,
  :class:`InvalidSample` and scoring-method records (including optional
  LLM-as-judge configuration: model, prompt, prompt version, temperature).
* :class:`MetricToEstimateMapping` and :class:`CalibrationRecord` - the explicit
  metric -> estimate mapping and the append-only calibration record (original
  estimate, measured value, unit, source run/trace ids, applied flag, rejection
  reason).

Unknown policy
--------------
``unknown`` is never equal to ``0`` or ``null``:

* Numeric measurements use :class:`MetricValue`: ``value_status="unknown"``
  requires ``value=null``; ``value_status="known"`` requires a finite numeric
  value (``0`` is a valid *known* value and stays distinct from unknown).
* Optional fields that are ``None`` mean "not recorded / not applicable"; a
  recorded-but-unmeasurable value is represented by
  ``MetricValue(value_status="unknown", value=None, unit=...)``.
* Simulated measurements (``MeasurementOrigin.SIMULATED``) can never be
  accepted by a formal mapping entry and can never be ``applied`` in a
  calibration record.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import (
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.schemas.common import (
    ArtifactId,
    CurrencySpec,
    Digest,
    FieldPath,
    FiniteNumber,
    ISSUE_CODE_PATTERN,
    JsonObject,
    JsonValue,
    SourceVersions,
    StrictBool,
    StrictInt,
    StrictModel,
    TraceId,
    TriState,
    UtcDatetime,
    ValueStatus,
    VersionString,
    canonical_json_digest,
    ensure_finite_json_value,
    ensure_unique,
    non_blank_text,
)

__all__ = [
    "BENCHMARK_PROTOCOL_SCHEMA_ID",
    "BENCHMARK_PROTOCOL_SCHEMA_VERSION",
    "BENCHMARK_RUN_SCHEMA_ID",
    "BENCHMARK_RUN_SCHEMA_VERSION",
    "CALIBRATION_SCHEMA_ID",
    "CALIBRATION_SCHEMA_VERSION",
    "EVAL_SET_SCHEMA_ID",
    "EVAL_SET_SCHEMA_VERSION",
    "AggregateMetrics",
    "AnswerMetricDefinition",
    "AnswerMetricScore",
    "BenchmarkProtocol",
    "BenchmarkRun",
    "CalibrationLedger",
    "CalibrationRecord",
    "CandidateConfig",
    "ComparabilityCondition",
    "ConditionCheck",
    "CostMetricDefinition",
    "DatasetRepresentativeness",
    "DatasetSpec",
    "DependencyVersions",
    "DesensitizationSpec",
    "DeploymentConfig",
    "EnvironmentSpec",
    "EstimateValue",
    "EvalQuestion",
    "EvalQuestionFlags",
    "EvalSet",
    "EvalSource",
    "GroundTruthGenerator",
    "GroundTruthOrigin",
    "GroundTruthPolicy",
    "HardwareSpec",
    "InvalidCondition",
    "InvalidSample",
    "KeyPoint",
    "LLMJudgeConfig",
    "LatencyDefinitions",
    "LatencySummary",
    "LoadProfile",
    "MeasurementOrigin",
    "MetricDefinitions",
    "MetricMappingEntry",
    "MetricToEstimateMapping",
    "MetricValue",
    "ModelConfig",
    "NamedMetric",
    "PassThresholds",
    "QuestionScoringRule",
    "QuestionSource",
    "RawRequestObservation",
    "RetrievalMetricDefinition",
    "RetrievalParams",
    "RunManifest",
    "SampleCounts",
    "ScoringMethodRecord",
    "StatisticsPlan",
    "SuccessRateDefinition",
    "ThresholdResult",
    "ThresholdRule",
    "VectorStoreConfig",
    "export_benchmark_protocol_schema",
    "export_benchmark_run_schema",
    "export_calibration_schema",
    "export_eval_set_schema",
]

# ---------------------------------------------------------------------------
# Schema version and identifiers
# ---------------------------------------------------------------------------
BENCHMARK_SCHEMA_VERSION = "1.0.0"
BENCHMARK_PROTOCOL_SCHEMA_VERSION = BENCHMARK_SCHEMA_VERSION
EVAL_SET_SCHEMA_VERSION = BENCHMARK_SCHEMA_VERSION
BENCHMARK_RUN_SCHEMA_VERSION = BENCHMARK_SCHEMA_VERSION
CALIBRATION_SCHEMA_VERSION = BENCHMARK_SCHEMA_VERSION

BENCHMARK_PROTOCOL_SCHEMA_ID = (
    "https://rag-planner.local/contracts/benchmark_protocol.schema.json"
)
EVAL_SET_SCHEMA_ID = "https://rag-planner.local/contracts/eval_set.schema.json"
BENCHMARK_RUN_SCHEMA_ID = (
    "https://rag-planner.local/contracts/benchmark_run.schema.json"
)
CALIBRATION_SCHEMA_ID = (
    "https://rag-planner.local/contracts/calibration.schema.json"
)

#: Error-code pattern reused for invalid-sample rules (shared with common).
_UNIT_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
_PACKAGE_KEY_PATTERN = r"^[A-Za-z][A-Za-z0-9._-]{0,63}$"
_METRIC_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"

UnitString = Annotated[str, StringConstraints(pattern=_UNIT_PATTERN)]
MetricName = Annotated[str, StringConstraints(pattern=_METRIC_NAME_PATTERN)]
LatencyUnit = Literal["ms", "s"]


class _Model(StrictModel):
    """Strict, immutable base for every stage-7 contract model."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------
class GroundTruthOrigin(str, Enum):
    """Who (or what) produced the ground truth of an evaluation question."""

    HUMAN = "human"
    DOMAIN_EXPERT = "domain_expert"
    MODEL_ASSISTED = "model_assisted"


class MeasurementOrigin(str, Enum):
    """Where a measurement came from.

    ``simulated`` results come from local simulated probes and must never be
    used for formal calibration; only ``external_real`` measurements may be
    applied to estimates.
    """

    SIMULATED = "simulated"
    EXTERNAL_REAL = "external_real"


# ---------------------------------------------------------------------------
# Measurement primitives
# ---------------------------------------------------------------------------
class MetricValue(_Model):
    """Scalar measurement with explicit known/unknown status and unit.

    * ``value_status="unknown"`` -> ``value`` is ``null`` (never ``0``).
    * ``value_status="known"`` -> ``value`` is a finite number; ``0`` is a
      valid known value.
    """

    value_status: ValueStatus
    value: FiniteNumber | None = None
    unit: UnitString

    @model_validator(mode="before")
    @classmethod
    def _normalize_unknown(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        status = raw.get("value_status")
        status_value = status.value if isinstance(status, ValueStatus) else status
        if status_value == "unknown":
            if raw.get("value") is not None:
                raise ValueError("an unknown metric value must have value=null")
            raw["value"] = None
        return raw

    @model_validator(mode="after")
    def _check_status(self) -> "MetricValue":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.value is not None:
                raise ValueError("an unknown metric value must have value=null")
        elif self.value is None:
            raise ValueError("a known metric value requires a finite numeric value")
        if self.unit == "tokens" and self.value is not None:
            if self.value < 0 or self.value != int(self.value):
                raise ValueError("a token count must be a non-negative integer")
        return self


class EstimateValue(_Model):
    """Original estimate (range or point) in an explicit unit.

    ``value_status="unknown"`` keeps ``lower``/``upper`` null; a known estimate
    requires ``lower`` and, when ``upper`` is omitted, is treated as a point
    estimate (``upper == lower`` is not implied implicitly; callers that need a
    range must supply both bounds).
    """

    value_status: ValueStatus
    lower: FiniteNumber | None = None
    upper: FiniteNumber | None = None
    unit: UnitString
    currency: CurrencySpec | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_unknown(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        status = raw.get("value_status")
        status_value = status.value if isinstance(status, ValueStatus) else status
        if status_value == "unknown":
            if raw.get("lower") is not None or raw.get("upper") is not None:
                raise ValueError("an unknown estimate must have null bounds")
            raw["lower"] = None
            raw["upper"] = None
        return raw

    @model_validator(mode="after")
    def _check_bounds(self) -> "EstimateValue":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.lower is not None or self.upper is not None:
                raise ValueError("an unknown estimate must have null bounds")
            return self
        if self.lower is None:
            raise ValueError("a known estimate requires a lower bound")
        if self.lower < 0:
            raise ValueError("estimate bounds must not be negative")
        if self.upper is not None:
            if self.upper < self.lower:
                raise ValueError("upper must not be lower than lower")
        return self


def _check_metric_unit(value: MetricValue, allowed: tuple[str, ...], name: str) -> None:
    if value.unit not in allowed:
        raise ValueError(
            f"{name} must use one of units {allowed!r}, got {value.unit!r}"
        )


def _check_ratio(value: MetricValue, name: str) -> None:
    _check_metric_unit(value, ("ratio",), name)
    if value.value_status is ValueStatus.KNOWN and value.value is not None:
        if not 0.0 <= value.value <= 1.0:
            raise ValueError(f"{name} must be within 0..1")


def _check_latency_value(value: MetricValue | None, name: str) -> None:
    if value is not None:
        _check_metric_unit(value, ("ms", "s"), name)


# ---------------------------------------------------------------------------
# Protocol building blocks
# ---------------------------------------------------------------------------
class DependencyVersions(RootModel[dict[str, VersionString]]):
    """Pinned runtime dependency versions (package name -> version)."""

    model_config = ConfigDict(frozen=True)

    @field_validator("root")
    @classmethod
    def _validate_packages(cls, value: dict[str, VersionString]) -> dict[str, VersionString]:
        if not value:
            raise ValueError("dependencies must not be empty")
        if len(value) > 200:
            raise ValueError("dependencies must not contain more than 200 entries")
        for key in value:
            if not isinstance(key, str) or not re.fullmatch(_PACKAGE_KEY_PATTERN, key):
                raise ValueError(f"invalid dependency name: {key!r}")
        return value


class HardwareSpec(_Model):
    hardware_id: ArtifactId
    role: Literal["client", "server", "gpu", "database", "other"]
    description: non_blank_text(300)
    cpu_model: non_blank_text(120) | None = None
    cpu_cores: StrictInt | None = None
    memory_gb: FiniteNumber | None = None
    gpu_models: Annotated[list[non_blank_text(120)], Field(max_length=8)] = Field(
        default_factory=list
    )
    gpu_count: StrictInt | None = None

    @model_validator(mode="after")
    def _check_numbers(self) -> "HardwareSpec":
        if self.cpu_cores is not None and self.cpu_cores < 1:
            raise ValueError("cpu_cores must be >= 1")
        if self.memory_gb is not None and self.memory_gb < 0:
            raise ValueError("memory_gb must not be negative")
        if self.gpu_count is not None and self.gpu_count < 0:
            raise ValueError("gpu_count must not be negative")
        if self.gpu_count is not None and self.gpu_count > 0 and not self.gpu_models:
            raise ValueError("gpu_models is required when gpu_count > 0")
        return self


class EnvironmentSpec(_Model):
    """Hardware / OS / runtime / dependency versions of a measurement run."""

    hardware: Annotated[list[HardwareSpec], Field(min_length=1, max_length=32)]
    os: non_blank_text(200)
    runtime: non_blank_text(200)
    dependencies: DependencyVersions

    @model_validator(mode="after")
    def _unique_hardware(self) -> "EnvironmentSpec":
        ensure_unique([item.hardware_id for item in self.hardware])
        return self


class ModelConfig(_Model):
    """Model identity, precision/quantization and context window."""

    model_id: non_blank_text(160)
    model_version: VersionString | None = None
    provider: non_blank_text(120)
    model_family: non_blank_text(120) | None = None
    precision: Literal["fp32", "fp16", "bf16", "int8", "int4", "unknown"] = "unknown"
    quantization: Literal[
        "none", "awq", "gptq", "gguf_q4", "gguf_q8", "other", "unknown"
    ] = "unknown"
    quantization_detail: non_blank_text(160) | None = None
    context_window_tokens: StrictInt | None = None

    @model_validator(mode="after")
    def _check_model(self) -> "ModelConfig":
        if self.context_window_tokens is not None and self.context_window_tokens < 1:
            raise ValueError("context_window_tokens must be >= 1")
        if self.quantization == "other" and self.quantization_detail is None:
            raise ValueError("quantization_detail is required when quantization='other'")
        if self.quantization not in ("other", "unknown") and self.quantization_detail is not None:
            raise ValueError(
                "quantization_detail is only allowed when quantization is 'other'"
            )
        return self


class VectorStoreConfig(_Model):
    store_type: non_blank_text(80)
    store_version: VersionString | None = None
    index_type: non_blank_text(80) | None = None
    distance_metric: Literal["cosine", "dot_product", "l2", "unknown"] = "unknown"
    hosting: Literal["local", "self_hosted", "managed", "unknown"] = "unknown"


class DeploymentConfig(_Model):
    deployment_mode: Literal[
        "local", "self_hosted", "private_cloud", "public_api", "hybrid", "unknown"
    ] = "unknown"
    region: non_blank_text(80) | None = None
    gpu_enabled: TriState = "unknown"
    replicas: StrictInt | None = None
    notes: Annotated[list[non_blank_text(300)], Field(max_length=20)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_replicas(self) -> "DeploymentConfig":
        if self.replicas is not None and self.replicas < 1:
            raise ValueError("replicas must be >= 1")
        return self


class RetrievalParams(_Model):
    """Chunking, retrieval, reranking and generation parameters."""

    chunk_size_tokens: StrictInt | None = None
    chunk_overlap_tokens: StrictInt | None = None
    chunking_method: non_blank_text(120) | None = None
    embedding_dimension: StrictInt | None = None
    retrieval_mode: Literal["dense", "sparse", "hybrid", "unknown"] = "unknown"
    top_k: StrictInt | None = None
    rerank_top_k: StrictInt | None = None
    score_threshold: FiniteNumber | None = None
    rerank_enabled: TriState = "unknown"
    filter_before_retrieval: TriState = "unknown"
    temperature: FiniteNumber | None = None
    max_output_tokens: StrictInt | None = None

    @model_validator(mode="after")
    def _check_params(self) -> "RetrievalParams":
        if self.chunk_size_tokens is not None and self.chunk_size_tokens < 1:
            raise ValueError("chunk_size_tokens must be >= 1")
        if self.chunk_overlap_tokens is not None:
            if self.chunk_overlap_tokens < 0:
                raise ValueError("chunk_overlap_tokens must not be negative")
            if (
                self.chunk_size_tokens is not None
                and self.chunk_overlap_tokens >= self.chunk_size_tokens
            ):
                raise ValueError(
                    "chunk_overlap_tokens must be smaller than chunk_size_tokens"
                )
        if self.embedding_dimension is not None and self.embedding_dimension < 1:
            raise ValueError("embedding_dimension must be >= 1")
        if self.top_k is not None and self.top_k < 1:
            raise ValueError("top_k must be >= 1")
        if self.rerank_top_k is not None and self.rerank_top_k < 1:
            raise ValueError("rerank_top_k must be >= 1")
        if (
            self.top_k is not None
            and self.rerank_top_k is not None
            and self.rerank_top_k > self.top_k
        ):
            raise ValueError("rerank_top_k must not exceed top_k")
        if self.temperature is not None and not 0.0 <= self.temperature <= 2.0:
            raise ValueError("temperature must be within 0..2")
        if self.max_output_tokens is not None and self.max_output_tokens < 1:
            raise ValueError("max_output_tokens must be >= 1")
        return self


class LoadProfile(_Model):
    """Concurrency, request count, warmup, duration and timeout."""

    concurrency: StrictInt
    request_count: StrictInt
    warmup_requests: StrictInt = 0
    measurement_duration_seconds: FiniteNumber
    timeout_seconds: FiniteNumber
    arrival_pattern: Literal["closed_loop", "open_loop", "unknown"] = "closed_loop"
    request_rate_qps: FiniteNumber | None = None

    @model_validator(mode="after")
    def _check_load(self) -> "LoadProfile":
        if self.concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        if self.request_count < 1:
            raise ValueError("request_count must be >= 1")
        if self.warmup_requests < 0:
            raise ValueError("warmup_requests must not be negative")
        if self.measurement_duration_seconds <= 0:
            raise ValueError("measurement_duration_seconds must be > 0")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be > 0")
        if self.request_rate_qps is not None and self.request_rate_qps <= 0:
            raise ValueError("request_rate_qps must be > 0")
        return self


class LatencyDefinitions(_Model):
    """Textual definitions of every latency boundary; the unit is shared."""

    unit: LatencyUnit = "ms"
    first_token: non_blank_text(600)
    full_answer: non_blank_text(600)
    queue: non_blank_text(600)
    residency: non_blank_text(600)


class LLMJudgeConfig(_Model):
    """Optional LLM-as-judge configuration (model, prompt, temperature, version)."""

    judge_model_id: non_blank_text(160)
    judge_model_version: VersionString
    judge_provider: non_blank_text(120)
    prompt_template: non_blank_text(8000)
    prompt_version: VersionString
    temperature: FiniteNumber
    max_output_tokens: StrictInt | None = None

    @model_validator(mode="after")
    def _check_judge(self) -> "LLMJudgeConfig":
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError("judge temperature must be within 0..2")
        if self.max_output_tokens is not None and self.max_output_tokens < 1:
            raise ValueError("judge max_output_tokens must be >= 1")
        return self


class ScoringMethodRecord(_Model):
    """How an answer metric is scored (human, rule-based or LLM-as-judge)."""

    method_id: ArtifactId
    method_type: Literal["human", "domain_expert", "rule_based", "llm_judge", "hybrid"]
    description: non_blank_text(800)
    llm_judge: LLMJudgeConfig | None = None
    rubric: Annotated[list[non_blank_text(600)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_method(self) -> "ScoringMethodRecord":
        if self.method_type == "llm_judge" and self.llm_judge is None:
            raise ValueError("method_type='llm_judge' requires llm_judge configuration")
        if self.method_type in ("human", "domain_expert", "rule_based") and self.llm_judge is not None:
            raise ValueError(
                f"method_type={self.method_type!r} must not carry llm_judge configuration"
            )
        return self


class RetrievalMetricDefinition(_Model):
    metric_name: Literal[
        "recall_at_k", "precision_at_k", "mrr", "ndcg_at_k", "hit_rate_at_k"
    ]
    k: StrictInt | None = None
    definition: non_blank_text(600)
    unit: Literal["ratio"] = "ratio"

    @model_validator(mode="after")
    def _check_k(self) -> "RetrievalMetricDefinition":
        needs_k = self.metric_name in (
            "recall_at_k",
            "precision_at_k",
            "ndcg_at_k",
            "hit_rate_at_k",
        )
        if needs_k:
            if self.k is None or self.k < 1:
                raise ValueError(f"metric {self.metric_name!r} requires k >= 1")
        elif self.k is not None:
            raise ValueError(f"metric {self.metric_name!r} must not declare k")
        return self


class AnswerMetricDefinition(_Model):
    metric_name: MetricName
    definition: non_blank_text(600)
    scoring_method_id: ArtifactId
    unit: Literal["ratio"] = "ratio"


class SuccessRateDefinition(_Model):
    definition: non_blank_text(600)
    success_criteria: Annotated[list[non_blank_text(400)], Field(min_length=1, max_length=50)]
    unit: Literal["ratio"] = "ratio"


_COST_BASIS_UNIT = {
    "per_successful_task": "major_currency_per_task",
    "per_request": "major_currency_per_request",
    "per_month": "major_currency_per_month",
    "per_1000_requests": "major_currency_per_1000_requests",
}


class CostMetricDefinition(_Model):
    definition: non_blank_text(600)
    basis: Literal["per_successful_task", "per_request", "per_month", "per_1000_requests"]
    unit: Literal[
        "major_currency_per_task",
        "major_currency_per_request",
        "major_currency_per_month",
        "major_currency_per_1000_requests",
    ]
    currency: CurrencySpec
    includes: Annotated[list[non_blank_text(200)], Field(max_length=30)] = Field(
        default_factory=list
    )
    excludes: Annotated[list[non_blank_text(200)], Field(max_length=30)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_basis_unit(self) -> "CostMetricDefinition":
        expected = _COST_BASIS_UNIT[self.basis]
        if self.unit != expected:
            raise ValueError(
                f"cost basis {self.basis!r} requires unit {expected!r}, got {self.unit!r}"
            )
        return self


class MetricDefinitions(_Model):
    retrieval_metrics: Annotated[
        list[RetrievalMetricDefinition], Field(min_length=1, max_length=30)
    ]
    answer_metrics: Annotated[
        list[AnswerMetricDefinition], Field(min_length=1, max_length=30)
    ]
    success_rate: SuccessRateDefinition
    cost: CostMetricDefinition

    @model_validator(mode="after")
    def _check_definitions(self) -> "MetricDefinitions":
        retrieval_keys = [
            (item.metric_name, item.k) for item in self.retrieval_metrics
        ]
        ensure_unique(retrieval_keys)
        ensure_unique([item.metric_name for item in self.answer_metrics])
        return self


class ThresholdRule(_Model):
    rule_id: ArtifactId
    metric_name: non_blank_text(120)
    statistic: Literal["mean", "p50", "p95", "p99", "min", "max", "success_rate", "invalid_ratio"]
    comparator: Literal[">=", ">", "<=", "<", "=="]
    threshold: FiniteNumber
    unit: UnitString

    @model_validator(mode="after")
    def _check_threshold(self) -> "ThresholdRule":
        if self.unit == "ratio" and not 0.0 <= self.threshold <= 1.0:
            raise ValueError("a ratio threshold must be within 0..1")
        return self


class InvalidCondition(_Model):
    """Rule that marks a request/sample or the whole run invalid."""

    code: Annotated[str, StringConstraints(pattern=ISSUE_CODE_PATTERN)]
    description: non_blank_text(600)
    max_invalid_ratio: FiniteNumber

    @model_validator(mode="after")
    def _check_ratio(self) -> "InvalidCondition":
        if not 0.0 <= self.max_invalid_ratio <= 1.0:
            raise ValueError("max_invalid_ratio must be within 0..1")
        return self


class PassThresholds(_Model):
    pass_criteria: Annotated[list[ThresholdRule], Field(min_length=1, max_length=50)]
    failure_conditions: Annotated[
        list[non_blank_text(600)], Field(min_length=1, max_length=50)
    ]
    invalid_conditions: Annotated[
        list[InvalidCondition], Field(min_length=1, max_length=50)
    ]
    unknown_metric_outcome: Literal["fail", "invalid"] = "fail"

    @model_validator(mode="after")
    def _unique_rules(self) -> "PassThresholds":
        ensure_unique([rule.rule_id for rule in self.pass_criteria])
        ensure_unique([condition.code for condition in self.invalid_conditions])
        return self


class StatisticsPlan(_Model):
    random_seed: StrictInt
    repeats: StrictInt
    repeat_aggregation: Literal["mean", "median", "pooled"] = "mean"
    percentile_method: Literal["nearest_rank", "linear_interpolation"] = (
        "linear_interpolation"
    )
    confidence_interval: Literal["none", "bootstrap", "t_student"] = "none"

    @model_validator(mode="after")
    def _check_statistics(self) -> "StatisticsPlan":
        if self.random_seed < 0:
            raise ValueError("random_seed must be >= 0")
        if self.repeats < 1:
            raise ValueError("repeats must be >= 1")
        return self


class DatasetRepresentativeness(_Model):
    value_status: ValueStatus
    description: non_blank_text(1000) | None = None
    limitations: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_unknown(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        status = raw.get("value_status")
        status_value = status.value if isinstance(status, ValueStatus) else status
        if status_value == "unknown":
            if raw.get("description") is not None:
                raise ValueError(
                    "an unknown representativeness must not carry a description"
                )
            raw["description"] = None
        return raw

    @model_validator(mode="after")
    def _check_status(self) -> "DatasetRepresentativeness":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.description is not None:
                raise ValueError(
                    "an unknown representativeness must not carry a description"
                )
        elif self.description is None:
            raise ValueError(
                "a known representativeness requires a description"
            )
        return self


class DatasetSpec(_Model):
    eval_set_id: ArtifactId
    eval_set_version: VersionString
    source: non_blank_text(300)
    content_digest: Digest | None = None
    representativeness: DatasetRepresentativeness


class CandidateConfig(_Model):
    """One measured candidate configuration (full or component-scoped)."""

    candidate_id: ArtifactId
    display_name: non_blank_text(160)
    measurement_scope: Literal[
        "end_to_end", "retrieval_only", "embedding_only", "generation_only"
    ] = "end_to_end"
    generation_model: ModelConfig | None = None
    embedding_model: ModelConfig | None = None
    reranker_model: ModelConfig | None = None
    vector_store: VectorStoreConfig | None = None
    deployment: DeploymentConfig
    notes: Annotated[list[non_blank_text(400)], Field(max_length=30)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_scope(self) -> "CandidateConfig":
        if self.measurement_scope in ("end_to_end", "retrieval_only") and self.embedding_model is None:
            raise ValueError(
                f"measurement_scope={self.measurement_scope!r} requires embedding_model"
            )
        if self.measurement_scope in ("end_to_end", "retrieval_only") and self.vector_store is None:
            raise ValueError(
                f"measurement_scope={self.measurement_scope!r} requires vector_store"
            )
        if self.measurement_scope in ("end_to_end", "generation_only") and self.generation_model is None:
            raise ValueError(
                f"measurement_scope={self.measurement_scope!r} requires generation_model"
            )
        if self.measurement_scope == "embedding_only" and self.embedding_model is None:
            raise ValueError("measurement_scope='embedding_only' requires embedding_model")
        if self.reranker_model is not None and self.embedding_model is None and self.measurement_scope != "generation_only":
            raise ValueError("reranker_model requires an embedding_model")
        return self


class BenchmarkProtocol(_Model):
    """Pre-registered PoC benchmark protocol (immutable, versioned)."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    protocol_id: ArtifactId
    protocol_version: VersionString
    title: non_blank_text(200)
    objective: non_blank_text(2000)
    scope_in: Annotated[list[non_blank_text(500)], Field(min_length=1, max_length=50)]
    scope_out: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )
    created_at: UtcDatetime | None = None
    candidates: Annotated[list[CandidateConfig], Field(min_length=1, max_length=50)]
    dataset: DatasetSpec
    environment: EnvironmentSpec
    params: RetrievalParams
    load: LoadProfile
    latency_definitions: LatencyDefinitions
    metric_definitions: MetricDefinitions
    scoring_methods: Annotated[
        list[ScoringMethodRecord], Field(min_length=1, max_length=20)
    ]
    thresholds: PassThresholds
    statistics: StatisticsPlan
    notes: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_protocol(self) -> "BenchmarkProtocol":
        ensure_unique([candidate.candidate_id for candidate in self.candidates])
        ensure_unique([method.method_id for method in self.scoring_methods])
        method_ids = {method.method_id for method in self.scoring_methods}
        for definition in self.metric_definitions.answer_metrics:
            if definition.scoring_method_id not in method_ids:
                raise ValueError(
                    f"answer metric {definition.metric_name!r} references unknown "
                    f"scoring_method_id {definition.scoring_method_id!r}"
                )
        tested_generation_models = {
            candidate.generation_model.model_id
            for candidate in self.candidates
            if candidate.generation_model is not None
        }
        for method in self.scoring_methods:
            if method.llm_judge is None:
                continue
            if method.llm_judge.judge_model_id in tested_generation_models:
                raise ValueError(
                    "an LLM judge must not be the generation model under test "
                    f"({method.llm_judge.judge_model_id!r})"
                )
        return self


# ---------------------------------------------------------------------------
# Evaluation set contracts
# ---------------------------------------------------------------------------
class QuestionSource(_Model):
    source_type: Literal[
        "sme", "customer", "production_log", "public_dataset", "synthetic", "other"
    ]
    source_reference: non_blank_text(300)
    collected_at: UtcDatetime | None = None


class DesensitizationSpec(_Model):
    status: Literal[
        "desensitized",
        "partially_desensitized",
        "not_desensitized",
        "not_applicable",
        "unknown",
    ]
    method: non_blank_text(300) | None = None
    reviewed_by: non_blank_text(120) | None = None
    reviewed_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _check_desensitization(self) -> "DesensitizationSpec":
        if self.status == "desensitized":
            if self.method is None or self.reviewed_by is None:
                raise ValueError(
                    "status='desensitized' requires method and reviewed_by"
                )
        return self


class GroundTruthGenerator(_Model):
    """Model that assisted ground-truth creation (must be human reviewed)."""

    model_id: non_blank_text(160)
    model_version: VersionString
    provider: non_blank_text(120) | None = None
    prompt_version: VersionString | None = None
    reviewed_by_human: StrictBool
    reviewer: non_blank_text(120) | None = None

    @model_validator(mode="after")
    def _check_review(self) -> "GroundTruthGenerator":
        if not self.reviewed_by_human:
            raise ValueError(
                "model-assisted ground truth must be reviewed_by_human=true"
            )
        if self.reviewer is None:
            raise ValueError("model-assisted ground truth requires a reviewer")
        return self


class KeyPoint(_Model):
    key_point_id: ArtifactId
    text: non_blank_text(1000)
    required: StrictBool = True
    weight: FiniteNumber | None = None

    @model_validator(mode="after")
    def _check_weight(self) -> "KeyPoint":
        if self.weight is not None and not 0.0 <= self.weight <= 1.0:
            raise ValueError("key point weight must be within 0..1")
        return self


class QuestionScoringRule(_Model):
    rule_id: ArtifactId
    rule_type: Literal[
        "exact_match",
        "contains",
        "regex",
        "numeric_tolerance",
        "key_point_match",
        "rubric",
        "llm_judge",
        "manual",
        "custom",
    ]
    description: non_blank_text(600)
    scoring_method_id: ArtifactId | None = None
    parameters: JsonObject | None = None

    @field_validator("parameters")
    @classmethod
    def _finite_parameters(cls, value: JsonObject | None) -> JsonObject | None:
        if value is not None:
            ensure_finite_json_value(value)
        return value


class EvalQuestionFlags(_Model):
    """Permission isolation / realtime business / manual review flags."""

    permission_isolation_required: StrictBool = False
    authorized_principal_ids: Annotated[
        list[non_blank_text(80)], Field(max_length=50)
    ] = Field(default_factory=list)
    unauthorized_principal_ids: Annotated[
        list[non_blank_text(80)], Field(max_length=50)
    ] = Field(default_factory=list)
    forbidden_document_ids: Annotated[list[ArtifactId], Field(max_length=100)] = Field(
        default_factory=list
    )
    realtime_business: StrictBool = False
    expected_tool_ids: Annotated[list[ArtifactId], Field(max_length=20)] = Field(
        default_factory=list
    )
    requires_human_review: StrictBool = False

    @model_validator(mode="after")
    def _check_flags(self) -> "EvalQuestionFlags":
        ensure_unique(self.authorized_principal_ids)
        ensure_unique(self.unauthorized_principal_ids)
        ensure_unique(self.forbidden_document_ids)
        ensure_unique(self.expected_tool_ids)
        if self.permission_isolation_required and not (
            self.forbidden_document_ids or self.unauthorized_principal_ids
        ):
            raise ValueError(
                "permission_isolation_required requires forbidden_document_ids or "
                "unauthorized_principal_ids"
            )
        if self.realtime_business and not self.expected_tool_ids:
            raise ValueError("realtime_business requires expected_tool_ids")
        return self


class EvalQuestion(_Model):
    question_id: ArtifactId
    question_version: VersionString
    question_text: non_blank_text(2000)
    question_type: Literal[
        "factoid",
        "multi_hop",
        "comparison",
        "summarization",
        "procedure",
        "table_lookup",
        "permission_sensitive",
        "realtime_business",
        "unanswerable",
        "other",
    ]
    expected_document_ids: Annotated[list[ArtifactId], Field(max_length=50)] = Field(
        default_factory=list
    )
    expected_segment_ids: Annotated[list[ArtifactId], Field(max_length=100)] = Field(
        default_factory=list
    )
    reference_answer: non_blank_text(4000) | None = None
    answer_key_points: Annotated[list[KeyPoint], Field(max_length=50)] = Field(
        default_factory=list
    )
    synonyms: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )
    scoring_rules: Annotated[
        list[QuestionScoringRule], Field(max_length=30)
    ] = Field(default_factory=list)
    flags: EvalQuestionFlags
    source: QuestionSource
    desensitization_status: Literal[
        "desensitized",
        "partially_desensitized",
        "not_desensitized",
        "not_applicable",
        "unknown",
    ]
    ground_truth_origin: GroundTruthOrigin
    ground_truth_generator: GroundTruthGenerator | None = None
    tags: Annotated[list[non_blank_text(80)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_question(self) -> "EvalQuestion":
        ensure_unique(self.expected_document_ids)
        ensure_unique(self.expected_segment_ids)
        ensure_unique([point.key_point_id for point in self.answer_key_points])
        ensure_unique([rule.rule_id for rule in self.scoring_rules])
        ensure_unique(self.tags)
        if set(self.expected_document_ids) & set(self.flags.forbidden_document_ids):
            raise ValueError(
                "expected_document_ids must not overlap forbidden_document_ids"
            )
        if self.question_type == "unanswerable" and self.expected_document_ids:
            raise ValueError(
                "an unanswerable question must not declare expected_document_ids"
            )
        if self.question_type != "unanswerable":
            if self.reference_answer is None and not self.answer_key_points:
                raise ValueError(
                    "an answerable question requires reference_answer or answer_key_points"
                )
        if self.question_type == "permission_sensitive" and not self.flags.permission_isolation_required:
            raise ValueError(
                "question_type='permission_sensitive' requires "
                "flags.permission_isolation_required=true"
            )
        if self.question_type == "realtime_business" and not self.flags.realtime_business:
            raise ValueError(
                "question_type='realtime_business' requires "
                "flags.realtime_business=true"
            )
        if self.ground_truth_origin is GroundTruthOrigin.MODEL_ASSISTED:
            if self.ground_truth_generator is None:
                raise ValueError(
                    "ground_truth_origin='model_assisted' requires ground_truth_generator"
                )
        elif self.ground_truth_generator is not None:
            raise ValueError(
                "ground_truth_generator is only allowed when "
                "ground_truth_origin='model_assisted'"
            )
        return self


class EvalSource(_Model):
    source_type: Literal[
        "internal_docs",
        "sme_authored",
        "production_logs_sanitized",
        "public_benchmark",
        "synthetic",
        "other",
    ]
    source_name: non_blank_text(300)
    source_uri: non_blank_text(500) | None = None
    collected_at: UtcDatetime | None = None
    collection_method: non_blank_text(500) | None = None


class GroundTruthPolicy(_Model):
    """Explicit ground-truth policy. The two guard flags are always true."""

    allowed_origins: Annotated[
        list[GroundTruthOrigin], Field(min_length=1, max_length=3)
    ]
    excludes_tested_model_generated_ground_truth: Literal[True] = True
    require_human_review_for_model_assisted: Literal[True] = True

    @model_validator(mode="after")
    def _unique_origins(self) -> "GroundTruthPolicy":
        ensure_unique([origin.value for origin in self.allowed_origins])
        return self


class EvalSet(_Model):
    """Versioned evaluation set with ground-truth provenance and flags."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    eval_set_id: ArtifactId
    eval_set_version: VersionString
    title: non_blank_text(200)
    description: non_blank_text(2000) | None = None
    source: EvalSource
    desensitization: DesensitizationSpec
    domain_tags: Annotated[list[non_blank_text(80)], Field(min_length=1, max_length=50)]
    languages: Annotated[list[non_blank_text(40)], Field(min_length=1, max_length=20)]
    representativeness: DatasetRepresentativeness
    ground_truth_policy: GroundTruthPolicy
    questions: Annotated[list[EvalQuestion], Field(min_length=1, max_length=5000)]
    created_at: UtcDatetime | None = None
    notes: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_set(self) -> "EvalSet":
        ensure_unique(self.domain_tags)
        ensure_unique(self.languages)
        ensure_unique([question.question_id for question in self.questions])
        allowed = set(self.ground_truth_policy.allowed_origins)
        for question in self.questions:
            if question.ground_truth_origin not in allowed:
                raise ValueError(
                    f"question {question.question_id!r} uses ground_truth_origin "
                    f"{question.ground_truth_origin.value!r} which is not allowed by "
                    "ground_truth_policy.allowed_origins"
                )
        return self


# ---------------------------------------------------------------------------
# Run records
# ---------------------------------------------------------------------------
class RunManifest(_Model):
    """Everything needed to reproduce and compare one benchmark run."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    run_id: ArtifactId
    protocol_id: ArtifactId
    protocol_version: VersionString
    eval_set_id: ArtifactId
    eval_set_version: VersionString
    eval_set_content_digest: Digest | None = None
    candidate_id: ArtifactId
    origin: MeasurementOrigin
    probe_name: non_blank_text(120)
    probe_version: VersionString | None = None
    executor: non_blank_text(120)
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    environment: EnvironmentSpec
    random_seed: StrictInt
    repeats: StrictInt
    source_versions: SourceVersions | None = None
    trace_id: TraceId
    notes: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_manifest(self) -> "RunManifest":
        if self.random_seed < 0:
            raise ValueError("random_seed must be >= 0")
        if self.repeats < 1:
            raise ValueError("repeats must be >= 1")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must not be earlier than started_at")
        return self

    @property
    def is_official_calibration_eligible(self) -> bool:
        """Simulated runs are never eligible for formal calibration."""
        return self.origin is MeasurementOrigin.EXTERNAL_REAL


class AnswerMetricScore(_Model):
    metric_name: MetricName
    method_id: ArtifactId | None = None
    score: MetricValue
    rationale: non_blank_text(2000) | None = None

    @model_validator(mode="after")
    def _check_score(self) -> "AnswerMetricScore":
        _check_ratio(self.score, "answer score")
        return self


class RawRequestObservation(_Model):
    """One raw request measurement (never overwritten, never zero-filled)."""

    observation_id: ArtifactId
    run_id: ArtifactId
    candidate_id: ArtifactId
    question_id: ArtifactId
    repeat_index: StrictInt
    request_index: StrictInt
    trace_id: TraceId
    started_at: UtcDatetime
    queue_latency: MetricValue
    first_token_latency: MetricValue
    full_answer_latency: MetricValue
    residency_latency: MetricValue
    retrieval_latency: MetricValue | None = None
    input_tokens: MetricValue | None = None
    output_tokens: MetricValue | None = None
    outcome: Literal["success", "failure", "timeout", "error", "invalid"]
    valid: StrictBool
    error_type: non_blank_text(120) | None = None
    error_message: non_blank_text(1000) | None = None
    retrieved_document_ids: Annotated[list[ArtifactId], Field(max_length=200)] = Field(
        default_factory=list
    )
    retrieved_segment_ids: Annotated[list[ArtifactId], Field(max_length=500)] = Field(
        default_factory=list
    )
    answer_text: non_blank_text(20000) | None = None
    answer_scores: Annotated[list[AnswerMetricScore], Field(max_length=20)] = Field(
        default_factory=list
    )
    tool_calls: Annotated[list[ArtifactId], Field(max_length=50)] = Field(
        default_factory=list
    )
    permission_violation: TriState = "unknown"
    cost: MetricValue | None = None
    currency: CurrencySpec | None = None

    @model_validator(mode="after")
    def _check_observation(self) -> "RawRequestObservation":
        if self.repeat_index < 1:
            raise ValueError("repeat_index must be >= 1")
        if self.request_index < 0:
            raise ValueError("request_index must be >= 0")
        latency_values = (
            ("queue_latency", self.queue_latency),
            ("first_token_latency", self.first_token_latency),
            ("full_answer_latency", self.full_answer_latency),
            ("residency_latency", self.residency_latency),
            ("retrieval_latency", self.retrieval_latency),
        )
        latency_units = set()
        for name, value in latency_values:
            _check_latency_value(value, name)
            if value is not None:
                latency_units.add(value.unit)
        if len(latency_units) > 1:
            raise ValueError("all latency measurements must share the same unit")
        for name, value in (
            ("input_tokens", self.input_tokens),
            ("output_tokens", self.output_tokens),
        ):
            if value is not None:
                _check_metric_unit(value, ("tokens",), name)
        if self.valid:
            if self.outcome == "invalid":
                raise ValueError("valid=true observation must not have outcome='invalid'")
        elif self.outcome != "invalid":
            raise ValueError("valid=false observation requires outcome='invalid'")
        if self.outcome in ("failure", "error", "timeout") and self.error_type is None:
            raise ValueError(f"outcome={self.outcome!r} requires error_type")
        if self.outcome == "success" and self.error_type is not None:
            raise ValueError("a successful observation must not declare error_type")
        if self.outcome == "success" and self.error_message is not None:
            raise ValueError("a successful observation must not declare error_message")
        ensure_unique(self.retrieved_document_ids)
        ensure_unique(self.retrieved_segment_ids)
        ensure_unique([score.metric_name for score in self.answer_scores])
        ensure_unique(self.tool_calls)
        if self.cost is not None:
            _check_metric_unit(self.cost, ("major",), "cost")
            if self.currency is None:
                raise ValueError("cost requires an explicit currency")
        elif self.currency is not None:
            raise ValueError("currency is only allowed together with cost")
        return self


class InvalidSample(_Model):
    """An invalid sample is recorded and excluded, never counted as zero."""

    invalid_sample_id: ArtifactId
    run_id: ArtifactId
    observation_id: ArtifactId
    rule_code: Annotated[str, StringConstraints(pattern=ISSUE_CODE_PATTERN)]
    failure_category: Literal[
        "timeout",
        "upstream_error",
        "rate_limited",
        "invalid_response",
        "permission_leak",
        "harness_error",
        "protocol_deviation",
        "other",
    ]
    reason: non_blank_text(1000)
    excluded_from_aggregates: StrictBool = True
    recorded_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _must_exclude(self) -> "InvalidSample":
        if not self.excluded_from_aggregates:
            raise ValueError(
                "an invalid sample must be excluded from aggregates "
                "(excluded_from_aggregates=true)"
            )
        return self


class LatencySummary(_Model):
    """Percentile/mean summary of one latency metric in ms or s.

    With ``sample_count == 0`` the percentiles must be ``unknown`` (never 0);
    with samples present p50/p95 must be known.
    """

    sample_count: StrictInt
    p50: MetricValue
    p95: MetricValue
    p99: MetricValue | None = None
    mean: MetricValue | None = None
    min: MetricValue | None = None
    max: MetricValue | None = None

    @model_validator(mode="after")
    def _check_summary(self) -> "LatencySummary":
        if self.sample_count < 0:
            raise ValueError("sample_count must not be negative")
        values = {
            "p50": self.p50,
            "p95": self.p95,
            "p99": self.p99,
            "mean": self.mean,
            "min": self.min,
            "max": self.max,
        }
        units = {value.unit for value in values.values() if value is not None}
        if len(units) != 1:
            raise ValueError("all latency summary values must share one unit")
        unit = self.p50.unit
        if unit not in ("ms", "s"):
            raise ValueError("latency summary unit must be 'ms' or 's'")
        if self.sample_count == 0:
            if self.p50.value_status is not ValueStatus.UNKNOWN or self.p95.value_status is not ValueStatus.UNKNOWN:
                raise ValueError("a summary with zero samples must keep p50/p95 unknown")
        else:
            for name in ("p50", "p95"):
                if getattr(self, name).value_status is not ValueStatus.KNOWN:
                    raise ValueError(f"p50/p95 must be known when sample_count > 0 ({name})")
        if self.min is not None and self.max is not None:
            if self.min.value is not None and self.max.value is not None and self.min.value > self.max.value:
                raise ValueError("min must not exceed max")
        if self.p50.value is not None and self.p95.value is not None and self.p50.value > self.p95.value:
            raise ValueError("p50 must not exceed p95")
        if self.p99 is not None and self.p95.value is not None and self.p99.value is not None and self.p95.value > self.p99.value:
            raise ValueError("p95 must not exceed p99")
        return self


class NamedMetric(_Model):
    metric_name: MetricName
    k: StrictInt | None = None
    value: MetricValue
    method_id: ArtifactId | None = None

    @model_validator(mode="after")
    def _check_named(self) -> "NamedMetric":
        if self.k is not None and self.k < 1:
            raise ValueError("k must be >= 1")
        _check_ratio(self.value, f"metric {self.metric_name!r}")
        return self


class SampleCounts(_Model):
    total_requests: StrictInt
    valid_requests: StrictInt
    invalid_requests: StrictInt
    successful_requests: StrictInt
    failed_requests: StrictInt
    timeout_requests: StrictInt

    @model_validator(mode="after")
    def _check_counts(self) -> "SampleCounts":
        for name in (
            "total_requests",
            "valid_requests",
            "invalid_requests",
            "successful_requests",
            "failed_requests",
            "timeout_requests",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")
        if self.total_requests != self.valid_requests + self.invalid_requests:
            raise ValueError("total_requests must equal valid_requests + invalid_requests")
        if (
            self.successful_requests + self.failed_requests + self.timeout_requests
            != self.valid_requests
        ):
            raise ValueError(
                "successful_requests + failed_requests + timeout_requests must equal "
                "valid_requests"
            )
        return self


class AggregateMetrics(_Model):
    sample_counts: SampleCounts
    first_token_latency: LatencySummary
    full_answer_latency: LatencySummary
    queue_latency: LatencySummary | None = None
    residency_latency: LatencySummary | None = None
    retrieval_latency: LatencySummary | None = None
    retrieval_metrics: Annotated[list[NamedMetric], Field(max_length=50)] = Field(
        default_factory=list
    )
    answer_metrics: Annotated[list[NamedMetric], Field(max_length=50)] = Field(
        default_factory=list
    )
    success_rate: MetricValue
    failure_rate: MetricValue | None = None
    throughput: MetricValue | None = None
    cost_per_successful_task: MetricValue | None = None
    cost_per_request: MetricValue | None = None
    currency: CurrencySpec | None = None
    invalid_ratio: MetricValue
    aggregation_notes: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_aggregates(self) -> "AggregateMetrics":
        counts = self.sample_counts
        _check_ratio(self.success_rate, "success_rate")
        if counts.valid_requests == 0:
            if self.success_rate.value_status is not ValueStatus.UNKNOWN:
                raise ValueError(
                    "success_rate must be unknown when there are no valid requests"
                )
        else:
            expected = counts.successful_requests / counts.valid_requests
            if self.success_rate.value_status is not ValueStatus.KNOWN or self.success_rate.value is None:
                raise ValueError("success_rate must be known when valid requests exist")
            if abs(self.success_rate.value - expected) > 1e-9:
                raise ValueError(
                    "success_rate must equal successful_requests / valid_requests"
                )
        _check_ratio(self.invalid_ratio, "invalid_ratio")
        if counts.total_requests == 0:
            if self.invalid_ratio.value_status is not ValueStatus.UNKNOWN:
                raise ValueError(
                    "invalid_ratio must be unknown when there are no requests"
                )
        else:
            expected_invalid = counts.invalid_requests / counts.total_requests
            if self.invalid_ratio.value_status is not ValueStatus.KNOWN or self.invalid_ratio.value is None:
                raise ValueError("invalid_ratio must be known when requests exist")
            if abs(self.invalid_ratio.value - expected_invalid) > 1e-9:
                raise ValueError(
                    "invalid_ratio must equal invalid_requests / total_requests"
                )
        if self.failure_rate is not None:
            _check_ratio(self.failure_rate, "failure_rate")
        if self.throughput is not None:
            _check_metric_unit(self.throughput, ("requests_per_second",), "throughput")
        retrieval_keys = [(item.metric_name, item.k) for item in self.retrieval_metrics]
        ensure_unique(retrieval_keys)
        ensure_unique([item.metric_name for item in self.answer_metrics])
        summaries = [
            self.first_token_latency,
            self.full_answer_latency,
            self.queue_latency,
            self.residency_latency,
            self.retrieval_latency,
        ]
        for summary in summaries:
            if summary is not None and summary.sample_count > counts.valid_requests:
                raise ValueError(
                    "a latency summary sample_count must not exceed valid_requests"
                )
        cost_present = (
            self.cost_per_successful_task is not None or self.cost_per_request is not None
        )
        if cost_present:
            if self.currency is None:
                raise ValueError("cost aggregates require an explicit currency")
            if self.cost_per_successful_task is not None:
                _check_metric_unit(
                    self.cost_per_successful_task,
                    ("major_currency_per_task",),
                    "cost_per_successful_task",
                )
            if self.cost_per_request is not None:
                _check_metric_unit(
                    self.cost_per_request,
                    ("major_currency_per_request",),
                    "cost_per_request",
                )
        elif self.currency is not None:
            raise ValueError("currency is only allowed together with cost aggregates")
        return self


class ThresholdResult(_Model):
    rule_id: ArtifactId
    metric_name: non_blank_text(120)
    statistic: Literal["mean", "p50", "p95", "p99", "min", "max", "success_rate", "invalid_ratio"]
    comparator: Literal[">=", ">", "<=", "<", "=="]
    threshold: FiniteNumber
    unit: UnitString
    observed: MetricValue
    outcome: Literal["pass", "fail", "invalid"]
    reason: non_blank_text(500) | None = None

    @model_validator(mode="after")
    def _check_result(self) -> "ThresholdResult":
        if self.observed.unit != self.unit:
            raise ValueError(
                f"observed unit {self.observed.unit!r} must equal rule unit {self.unit!r}"
            )
        if self.outcome == "invalid" and self.reason is None:
            raise ValueError("an invalid threshold result requires a reason")
        if self.observed.value_status is ValueStatus.UNKNOWN:
            if self.outcome == "pass":
                raise ValueError("an unknown metric value can never pass a threshold")
            return self
        assert self.observed.value is not None
        if self.outcome == "invalid":
            return self
        observed = self.observed.value
        if self.comparator == ">=":
            passed = observed >= self.threshold
        elif self.comparator == ">":
            passed = observed > self.threshold
        elif self.comparator == "<=":
            passed = observed <= self.threshold
        elif self.comparator == "<":
            passed = observed < self.threshold
        else:
            passed = observed == self.threshold
        expected = "pass" if passed else "fail"
        if self.outcome != expected:
            raise ValueError(
                f"outcome {self.outcome!r} does not match comparator on observed value "
                f"(expected {expected!r})"
            )
        return self


class BenchmarkRun(_Model):
    """A complete, immutable benchmark run record (raw + aggregate + verdict)."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    run_id: ArtifactId
    manifest: RunManifest
    status: Literal["completed", "partial", "failed", "invalid"]
    outcome: Literal["pass", "fail", "invalid", "not_evaluated"]
    observations: Annotated[list[RawRequestObservation], Field(min_length=1, max_length=200000)]
    aggregate_metrics: AggregateMetrics
    invalid_samples: Annotated[list[InvalidSample], Field(max_length=200000)] = Field(
        default_factory=list
    )
    threshold_results: Annotated[list[ThresholdResult], Field(max_length=100)] = Field(
        default_factory=list
    )
    trace_id: TraceId
    notes: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_run(self) -> "BenchmarkRun":
        if self.manifest.run_id != self.run_id:
            raise ValueError("manifest.run_id must equal run_id")
        if self.manifest.trace_id != self.trace_id:
            raise ValueError("manifest.trace_id must equal trace_id")
        ensure_unique([obs.observation_id for obs in self.observations])
        obs_by_id = {obs.observation_id: obs for obs in self.observations}
        for obs in self.observations:
            if obs.run_id != self.run_id:
                raise ValueError(
                    f"observation {obs.observation_id!r} belongs to another run"
                )
            if obs.candidate_id != self.manifest.candidate_id:
                raise ValueError(
                    f"observation {obs.observation_id!r} candidate_id does not match "
                    "the manifest"
                )
            if obs.trace_id != self.trace_id:
                raise ValueError(
                    f"observation {obs.observation_id!r} trace_id must equal run trace_id"
                )
        ensure_unique([sample.invalid_sample_id for sample in self.invalid_samples])
        invalid_obs_ids = set()
        for sample in self.invalid_samples:
            if sample.run_id != self.run_id:
                raise ValueError(
                    f"invalid sample {sample.invalid_sample_id!r} belongs to another run"
                )
            obs = obs_by_id.get(sample.observation_id)
            if obs is None:
                raise ValueError(
                    f"invalid sample {sample.invalid_sample_id!r} references unknown "
                    f"observation {sample.observation_id!r}"
                )
            if obs.valid:
                raise ValueError(
                    f"invalid sample {sample.invalid_sample_id!r} references a valid "
                    "observation"
                )
            invalid_obs_ids.add(obs.observation_id)
        for obs in self.observations:
            if not obs.valid and obs.observation_id not in invalid_obs_ids:
                raise ValueError(
                    f"invalid observation {obs.observation_id!r} requires an "
                    "InvalidSample record"
                )
        total = len(self.observations)
        invalid_count = sum(1 for obs in self.observations if not obs.valid)
        valid_count = total - invalid_count
        successful = sum(
            1
            for obs in self.observations
            if obs.valid and obs.outcome == "success"
        )
        timeout = sum(
            1
            for obs in self.observations
            if obs.valid and obs.outcome == "timeout"
        )
        failed = sum(
            1
            for obs in self.observations
            if obs.valid and obs.outcome in ("failure", "error")
        )
        counts = self.aggregate_metrics.sample_counts
        if (
            counts.total_requests != total
            or counts.invalid_requests != invalid_count
            or counts.valid_requests != valid_count
            or counts.successful_requests != successful
            or counts.timeout_requests != timeout
            or counts.failed_requests != failed
        ):
            raise ValueError(
                "aggregate sample_counts must match the raw observations exactly"
            )
        ensure_unique([result.rule_id for result in self.threshold_results])
        if self.status == "invalid" and self.outcome != "invalid":
            raise ValueError("status='invalid' requires outcome='invalid'")
        if self.outcome == "pass":
            if not self.threshold_results or any(
                result.outcome != "pass" for result in self.threshold_results
            ):
                raise ValueError(
                    "outcome='pass' requires non-empty threshold_results that all pass"
                )
        elif self.outcome == "fail":
            if not any(result.outcome == "fail" for result in self.threshold_results):
                raise ValueError(
                    "outcome='fail' requires at least one failed threshold result"
                )
        elif self.outcome == "invalid":
            if self.status != "invalid" and not any(
                result.outcome == "invalid" for result in self.threshold_results
            ):
                raise ValueError(
                    "outcome='invalid' requires status='invalid' or an invalid "
                    "threshold result"
                )
        else:  # not_evaluated
            if self.threshold_results:
                raise ValueError(
                    "outcome='not_evaluated' must not carry threshold_results"
                )
        return self


# ---------------------------------------------------------------------------
# Explicit metric -> estimate mapping and calibration records
# ---------------------------------------------------------------------------
class ComparabilityCondition(_Model):
    """A protocol field that must match for a measurement to be comparable."""

    condition_id: ArtifactId
    protocol_field_path: FieldPath
    expected: JsonValue
    description: non_blank_text(300) | None = None

    @field_validator("expected")
    @classmethod
    def _finite_expected(cls, value: JsonValue) -> JsonValue:
        ensure_finite_json_value(value)
        return value


class MetricMappingEntry(_Model):
    """One explicit mapping from a measured metric to an estimated field."""

    entry_id: ArtifactId
    benchmark_metric: MetricName
    aggregate_statistic: Literal[
        "mean", "p50", "p95", "p99", "min", "max", "success_rate", "value"
    ]
    estimate_field: non_blank_text(160)
    estimate_domain: Literal["latency", "cost", "throughput", "quality", "capacity"]
    source_unit: UnitString
    estimate_unit: UnitString
    accepted_origins: Annotated[
        list[MeasurementOrigin], Field(min_length=1, max_length=2)
    ] = Field(default_factory=lambda: [MeasurementOrigin.EXTERNAL_REAL])
    required_conditions: Annotated[
        list[ComparabilityCondition], Field(max_length=30)
    ] = Field(default_factory=list)
    description: non_blank_text(600) | None = None

    @model_validator(mode="after")
    def _check_entry(self) -> "MetricMappingEntry":
        if self.source_unit != self.estimate_unit:
            raise ValueError(
                f"unit mismatch: source_unit {self.source_unit!r} must equal "
                f"estimate_unit {self.estimate_unit!r}"
            )
        if MeasurementOrigin.SIMULATED in self.accepted_origins:
            raise ValueError(
                "simulated measurements can never be accepted by a formal mapping entry"
            )
        ensure_unique([origin.value for origin in self.accepted_origins])
        ensure_unique([condition.condition_id for condition in self.required_conditions])
        paths = [condition.protocol_field_path for condition in self.required_conditions]
        ensure_unique(paths)
        return self


class MetricToEstimateMapping(_Model):
    """Versioned explicit mapping set used to replace estimates with measurements."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    mapping_id: ArtifactId
    mapping_version: VersionString
    description: non_blank_text(1000) | None = None
    entries: Annotated[
        list[MetricMappingEntry], Field(min_length=1, max_length=200)
    ]
    created_at: UtcDatetime | None = None
    notes: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_mapping(self) -> "MetricToEstimateMapping":
        ensure_unique([entry.entry_id for entry in self.entries])
        ensure_unique([entry.estimate_field for entry in self.entries])
        ensure_unique(
            [(entry.benchmark_metric, entry.aggregate_statistic) for entry in self.entries]
        )
        return self


class ConditionCheck(_Model):
    condition_id: ArtifactId
    protocol_field_path: FieldPath
    expected: JsonValue
    observed: JsonValue | None = None
    satisfied: TriState

    @field_validator("expected", "observed")
    @classmethod
    def _finite_values(cls, value: JsonValue | None) -> JsonValue | None:
        if value is not None:
            ensure_finite_json_value(value)
        return value


class CalibrationRecord(_Model):
    """One immutable calibration decision for a single mapped estimate field."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    calibration_id: ArtifactId
    mapping_id: ArtifactId
    mapping_version: VersionString
    entry_id: ArtifactId
    estimate_field: non_blank_text(160)
    run_id: ArtifactId
    trace_id: TraceId
    origin: MeasurementOrigin
    previous_estimate: EstimateValue
    measured: MetricValue
    condition_checks: Annotated[list[ConditionCheck], Field(max_length=30)] = Field(
        default_factory=list
    )
    applied: StrictBool
    rejection_reason: Literal[
        "unmet_comparability",
        "simulated_origin",
        "unknown_measurement",
        "failed_run",
        "stale_run",
        "version_mismatch",
        "manual_hold",
        "other",
    ] | None = None
    rejection_detail: non_blank_text(1000) | None = None
    applied_at: UtcDatetime | None = None
    new_estimate: EstimateValue | None = None
    notes: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _check_record(self) -> "CalibrationRecord":
        if self.previous_estimate.unit != self.measured.unit:
            raise ValueError(
                f"unit mismatch: previous_estimate unit "
                f"{self.previous_estimate.unit!r} must equal measured unit "
                f"{self.measured.unit!r}"
            )
        ensure_unique([check.condition_id for check in self.condition_checks])
        if self.origin is MeasurementOrigin.SIMULATED and self.applied:
            raise ValueError(
                "simulated measurements can never be applied to formal calibration"
            )
        if self.applied:
            if self.rejection_reason is not None:
                raise ValueError("an applied calibration must not carry rejection_reason")
            if self.measured.value_status is not ValueStatus.KNOWN:
                raise ValueError("an applied calibration requires a known measured value")
            if self.applied_at is None:
                raise ValueError("an applied calibration requires applied_at")
            for check in self.condition_checks:
                if check.satisfied is not True:
                    raise ValueError(
                        f"condition {check.condition_id!r} is not satisfied; "
                        "calibration cannot be applied"
                    )
            if self.new_estimate is None:
                raise ValueError("an applied calibration requires new_estimate")
            if self.new_estimate.value_status is not ValueStatus.KNOWN:
                raise ValueError("new_estimate must be known when applied")
            assert self.measured.value is not None
            assert self.new_estimate.lower is not None
            if self.new_estimate.unit != self.measured.unit:
                raise ValueError("new_estimate unit must equal measured unit")
            if self.new_estimate.currency != self.previous_estimate.currency:
                raise ValueError(
                    "new_estimate currency must equal previous_estimate currency"
                )
            upper = self.new_estimate.upper
            if abs(self.new_estimate.lower - self.measured.value) > 1e-9:
                raise ValueError(
                    "new_estimate.lower must equal the measured value (direct substitution)"
                )
            if upper is None or abs(upper - self.measured.value) > 1e-9:
                raise ValueError(
                    "new_estimate.upper must equal the measured value (direct substitution)"
                )
        else:
            if self.rejection_reason is None:
                raise ValueError(
                    "a non-applied calibration must record a rejection_reason"
                )
            if self.new_estimate is not None:
                raise ValueError(
                    "a non-applied calibration must not carry new_estimate"
                )
            if self.origin is MeasurementOrigin.SIMULATED and self.rejection_reason not in (
                "simulated_origin",
                "other",
            ):
                raise ValueError(
                    "a simulated measurement should be rejected with "
                    "rejection_reason='simulated_origin'"
                )
        return self


class CalibrationLedger(_Model):
    """Append-only collection of calibration records."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    ledger_id: ArtifactId
    created_at: UtcDatetime
    trace_id: TraceId | None = None
    records: Annotated[list[CalibrationRecord], Field(max_length=10000)] = Field(
        default_factory=list
    )
    notes: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _unique_records(self) -> "CalibrationLedger":
        ensure_unique([record.calibration_id for record in self.records])
        return self


# ---------------------------------------------------------------------------
# Schema export helpers
# ---------------------------------------------------------------------------
def _base_schema(model: type, *, schema_id: str, title: str, description: str) -> dict[str, Any]:
    schema = model.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = schema_id
    schema["title"] = title
    schema["description"] = description
    schema["x-schema-version"] = BENCHMARK_SCHEMA_VERSION
    return schema


def export_benchmark_protocol_schema() -> dict[str, Any]:
    """Build the BenchmarkProtocol JSON Schema (Draft 2020-12)."""
    schema = _base_schema(
        BenchmarkProtocol,
        schema_id=BENCHMARK_PROTOCOL_SCHEMA_ID,
        title="BenchmarkProtocol",
        description=(
            "Stage 7 PoC benchmark protocol: goal/scope/candidates, dataset, "
            "environment, model/retrieval parameters, load profile, latency and "
            "metric definitions, thresholds, invalid rules and statistics."
        ),
    )
    schema["x-semantics"] = {
        "unknown": "MetricValue.value_status='unknown' keeps value=null; never 0.",
        "simulated": "simulated runs are never eligible for formal calibration.",
    }
    return schema


def export_eval_set_schema() -> dict[str, Any]:
    """Build the EvalSet JSON Schema (Draft 2020-12)."""
    schema = _base_schema(
        EvalSet,
        schema_id=EVAL_SET_SCHEMA_ID,
        title="EvalSet",
        description=(
            "Stage 7 evaluation set with ground-truth provenance "
            "(human/domain_expert/model_assisted), flags and provenance."
        ),
    )
    schema["x-semantics"] = {
        "ground_truth_origin": (
            "human / domain_expert / model_assisted. Model-assisted ground truth "
            "must be human reviewed and must not be generated by the tested model."
        )
    }
    return schema


def export_benchmark_run_schema() -> dict[str, Any]:
    """Build the BenchmarkRun JSON Schema (Draft 2020-12)."""
    schema = _base_schema(
        BenchmarkRun,
        schema_id=BENCHMARK_RUN_SCHEMA_ID,
        title="BenchmarkRun",
        description=(
            "Stage 7 raw benchmark run record: manifest, raw observations, "
            "aggregate metrics, invalid samples and threshold results."
        ),
    )
    schema["x-semantics"] = {
        "invalid_samples": "recorded and excluded from aggregates, never counted as 0",
        "empty_latency": "sample_count=0 keeps p50/p95 unknown",
    }
    return schema


def export_calibration_schema() -> dict[str, Any]:
    """Build the calibration/mapping JSON Schema (Draft 2020-12)."""
    schema = _base_schema(
        CalibrationLedger,
        schema_id=CALIBRATION_SCHEMA_ID,
        title="CalibrationLedger",
        description=(
            "Stage 7 explicit MetricToEstimateMapping entries and append-only "
            "CalibrationRecord decisions (estimate, measurement, unit, run id, "
            "trace id, applied flag and rejection reason)."
        ),
    )
    schema["x-semantics"] = {
        "simulated": "simulated measurements can never be applied",
        "unit_consistency": "source_unit/estimate_unit/measured unit must match",
    }
    schema["x-related-contracts"] = {
        "mapping": MetricToEstimateMapping.model_json_schema(mode="validation"),
        "record": CalibrationRecord.model_json_schema(mode="validation"),
    }
    return schema


def calibration_ledger_digest(ledger: CalibrationLedger) -> str:
    """Canonical content digest of a calibration ledger."""
    return canonical_json_digest(ledger.model_dump(mode="json"))
