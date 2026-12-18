"""Stage-7 evaluation adapter boundary, sanitisation and external-result import.

Design rules
------------
* Every measurement that reaches the store declares its origin.  Simulated
  results (``MeasurementOrigin.SIMULATED``) are only for verifying the
  framework; they are never eligible for formal calibration.
* The external real adapter is disabled by default: it runs only when an
  explicit :class:`ExternalAuthorization` with ``enabled=True`` and a
  non-empty authorisation reference is supplied together with a transport.
  It never records secret material, Cookies, API keys, sensitive paths or the
  full answer body.
* Importing externally measured results is a pure offline operation: this
  module performs no network calls and executes no imported code.  Imported
  documents are validated strictly (extra fields forbidden, duplicate JSON
  keys rejected, NaN/Infinity rejected, byte/depth limits enforced).
* A simulated result can never be relabelled as real: an
  ``external_measured`` document must declare every observation as
  ``simulated=false`` and must not use a simulated probe name, while a
  ``simulated`` document requires every observation to be ``simulated=true``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError, StringConstraints, field_validator, model_validator

from app.schemas.benchmark import (
    AnswerMetricScore,
    BenchmarkProtocol,
    CandidateConfig,
    EnvironmentSpec,
    EvalQuestion,
    InvalidSample,
    MeasurementOrigin,
    MetricValue,
    RawRequestObservation,
    RunManifest,
)
from app.schemas.common import (
    ISSUE_CODE_PATTERN,
    ArtifactId,
    FiniteNumber,
    JsonObject,
    StrictBool,
    StrictInt,
    TriState,
    TraceId,
    UtcDatetime,
    ValueStatus,
    VersionString,
    ensure_unique,
    non_blank_text,
)
from app.services.benchmark_metrics import PriceSnapshot

__all__ = [
    "AdapterBoundaryError",
    "AdapterFatalError",
    "AdapterIntegrationError",
    "AdapterNotAuthorizedError",
    "AdapterNotConfiguredError",
    "AdapterRequest",
    "AdapterResponse",
    "BenchmarkImportError",
    "EvaluationAdapter",
    "ExternalAuthorization",
    "ExternalObservation",
    "ExternalRealAdapter",
    "ExternalResultsDocument",
    "ExternalTransport",
    "InvalidFailureCategory",
    "ObservationExtras",
    "SIMULATED_PROBE_NAME",
    "SIMULATED_PROBE_VERSION",
    "SensitiveMaterialError",
    "SimulatedAdapter",
    "SimulatedBehavior",
    "StoredObservation",
    "assert_no_sensitive_material",
    "external_document_to_manifest",
    "external_document_to_observations",
    "external_document_to_records",
    "contains_sensitive_material",
    "is_sensitive_key",
    "load_external_results",
    "redact_sensitive_text",
    "sanitize_metadata",
    "usage_cost",
    "validate_external_results_document",
]

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class AdapterBoundaryError(ValueError):
    """Machine-readable adapter boundary failure."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class AdapterNotAuthorizedError(AdapterBoundaryError):
    """The external real adapter was not explicitly authorised."""

    def __init__(self, message: str = "external real adapter is disabled by default") -> None:
        super().__init__("adapter_not_authorized", message)


class AdapterNotConfiguredError(AdapterBoundaryError):
    """The external real adapter has no configured transport/endpoint."""

    def __init__(self, message: str = "external real adapter has no configured transport") -> None:
        super().__init__("adapter_not_configured", message)


class AdapterIntegrationError(AdapterBoundaryError):
    """The external system returned a response outside the adapter contract."""


class AdapterFatalError(AdapterBoundaryError):
    """An unrecoverable adapter failure: the run is persisted as failed."""


class SensitiveMaterialError(AdapterBoundaryError):
    """Secret material, Cookies or sensitive paths were found in a record."""


class BenchmarkImportError(ValueError):
    """Strict external-results import validation failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        source: str = "<memory>",
        issues: Sequence[str] = (),
    ) -> None:
        self.code = code
        self.message = message
        self.source = source
        self.issues = tuple(issues)
        suffix = ": " + " | ".join(self.issues) if self.issues else ""
        super().__init__(f"{code}: {message} ({source}){suffix}")


# ---------------------------------------------------------------------------
# Sensitive-material guard and sanitiser
# ---------------------------------------------------------------------------
_SENSITIVE_KEY_SUBSTRINGS = (
    "secret",
    "password",
    "passwd",
    "cookie",
    "apikey",
    "authorization",
    "privatekey",
    "accesskey",
)
_SENSITIVE_KEY_EXACT = frozenset(
    {
        "token",
        "auth",
        "session",
        "sessionid",
        "bearer",
        "credential",
        "credentials",
        "accesstoken",
        "refreshtoken",
        "idtoken",
        "bearertoken",
    }
)
_SECRET_VALUE_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(
        r"(?i)\b(?:api[_-]?key|password|passwd|secret|token|cookie)\s*[:=]\s*[^\s,;\"']{4,}"
    ),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
_SENSITIVE_PATH_PATTERNS = (
    re.compile(r"(?i)(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'<>|]+"),
    re.compile(r"\\\\[A-Za-z0-9_.-]+\\[^\s\"']+"),
    re.compile(
        r"(?<![\w.:/])/(?:home|users|root|etc|var|opt|srv|tmp|proc|sys|mnt|private|"
        r"Volumes|Applications)(?:/[^\s\"']*)?"
    ),
    re.compile(r"(?<![\w])~[\\/][^\s\"']*"),
    re.compile(r"(?i)\bfile://[^\s\"']+"),
)


def is_sensitive_key(key: str) -> bool:
    """Return True when a metadata key names secret/credential material."""
    if not isinstance(key, str):
        return True
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    if normalized in _SENSITIVE_KEY_EXACT:
        return True
    return any(part in normalized for part in _SENSITIVE_KEY_SUBSTRINGS)


def _contains_unsafe_text(text: str) -> bool:
    if any(pattern.search(text) for pattern in _SECRET_VALUE_PATTERNS):
        return True
    return any(pattern.search(text) for pattern in _SENSITIVE_PATH_PATTERNS)


def contains_sensitive_material(value: Any) -> bool:
    """Recursively detect secret keys/values or sensitive paths."""
    if isinstance(value, str):
        return _contains_unsafe_text(value)
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and is_sensitive_key(key):
                return True
            if contains_sensitive_material(item):
                return True
        return False
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(contains_sensitive_material(item) for item in value)
    return False


def assert_no_sensitive_material(value: Any, *, context: str = "record") -> None:
    """Raise :class:`SensitiveMaterialError` when sensitive material is present."""
    if contains_sensitive_material(value):
        raise SensitiveMaterialError(
            "sensitive_material",
            f"{context} must not contain secrets, Cookies or sensitive paths",
        )


def redact_sensitive_text(text: str, *, limit: int = 1000) -> str:
    """Redact secrets and sensitive filesystem paths from free text."""
    redacted = text
    for pattern in _SECRET_VALUE_PATTERNS:
        redacted = pattern.sub("[redacted]", redacted)
    for pattern in _SENSITIVE_PATH_PATTERNS:
        redacted = pattern.sub("[redacted_path]", redacted)
    if len(redacted) > limit:
        redacted = redacted[:limit]
    return redacted


def sanitize_metadata(metadata: Mapping[str, Any] | None, *, depth: int = 0) -> JsonObject:
    """Drop sensitive keys and redact secret/path values from metadata.

    Raises :class:`SensitiveMaterialError` for non-finite numbers or values
    that are not JSON-like.
    """
    if metadata is None:
        return {}
    if depth > 8:
        raise SensitiveMaterialError("metadata_too_deep", "metadata nesting is too deep")
    if not isinstance(metadata, Mapping):
        raise SensitiveMaterialError("invalid_metadata", "metadata must be a mapping")
    cleaned: JsonObject = {}
    for key, value in metadata.items():
        if not isinstance(key, str) or not key.strip():
            raise SensitiveMaterialError("invalid_metadata_key", "metadata keys must be non-empty strings")
        if is_sensitive_key(key):
            continue
        cleaned_key = redact_sensitive_text(key, limit=120)
        cleaned[cleaned_key] = _sanitize_value(value, depth=depth + 1)
    return cleaned


def _sanitize_value(value: Any, *, depth: int) -> Any:
    if depth > 8:
        raise SensitiveMaterialError("metadata_too_deep", "metadata nesting is too deep")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SensitiveMaterialError("non_finite_number", "metadata must not contain NaN/Infinity")
        return value
    if isinstance(value, str):
        return redact_sensitive_text(value, limit=1000)
    if isinstance(value, Mapping):
        return sanitize_metadata(value, depth=depth)
    if isinstance(value, (list, tuple)):
        if len(value) > 200:
            raise SensitiveMaterialError("metadata_too_large", "metadata list is too long")
        return [_sanitize_value(item, depth=depth + 1) for item in value]
    raise SensitiveMaterialError(
        "invalid_metadata_value", f"unsupported metadata value type: {type(value).__name__}"
    )


# ---------------------------------------------------------------------------
# Adapter request / response contracts
# ---------------------------------------------------------------------------
class _AdapterModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_LATENCY_FIELDS = (
    "queue_latency_ms",
    "first_token_latency_ms",
    "full_answer_latency_ms",
    "residency_latency_ms",
    "retrieval_latency_ms",
    "first_char_latency_ms",
    "embedding_latency_ms",
    "rerank_latency_ms",
    "generation_latency_ms",
    "client_total_latency_ms",
    "server_total_latency_ms",
)
_RETRIEVAL_STATUSES = (
    "ok",
    "empty",
    "error",
    "filtered",
    "timeout",
    "not_run",
    "not_applicable",
)
_RetrievalStatus = Literal[
    "ok", "empty", "error", "filtered", "timeout", "not_run", "not_applicable"
]
_UsageSource = Literal["measured", "estimated", "unknown"]
InvalidFailureCategory = Literal[
    "timeout",
    "upstream_error",
    "rate_limited",
    "invalid_response",
    "permission_leak",
    "harness_error",
    "protocol_deviation",
    "other",
]
_USAGE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _check_usage_dict(value: dict[str, float] | None) -> dict[str, float] | None:
    if value is None:
        return None
    if not value:
        raise ValueError("usage must not be an empty object (use null for unknown usage)")
    if len(value) > 32:
        raise ValueError("usage must not contain more than 32 keys")
    for key, amount in value.items():
        if not isinstance(key, str) or not _USAGE_KEY_PATTERN.fullmatch(key):
            raise ValueError(f"invalid usage key: {key!r}")
        if amount < 0:
            raise ValueError(f"usage amount for {key!r} must not be negative")
    return value


class AdapterRequest(_AdapterModel):
    """One request handed to an :class:`EvaluationAdapter`."""

    run_id: ArtifactId
    candidate_id: ArtifactId
    question_id: ArtifactId
    question: EvalQuestion
    repeat_index: StrictInt
    request_index: StrictInt
    random_seed: StrictInt
    attempt: Literal["warmup", "measured"] = "measured"

    @model_validator(mode="after")
    def _check_indices(self) -> "AdapterRequest":
        if self.question.question_id != self.question_id:
            raise ValueError("question.question_id must equal question_id")
        if self.repeat_index < 1:
            raise ValueError("repeat_index must be >= 1")
        if self.request_index < 0:
            raise ValueError("request_index must be >= 0")
        return self


class AdapterResponse(_AdapterModel):
    """What an adapter reports for one request.

    Latencies are in milliseconds; ``None`` means unknown and is never
    zero-filled.  ``simulated`` is mandatory so no adapter can forget it.
    """

    outcome: Literal["success", "failure", "timeout", "error", "invalid"] = "success"
    error_type: non_blank_text(120) | None = None
    error_message: non_blank_text(500) | None = None
    queue_latency_ms: FiniteNumber | None = None
    first_token_latency_ms: FiniteNumber | None = None
    full_answer_latency_ms: FiniteNumber | None = None
    residency_latency_ms: FiniteNumber | None = None
    retrieval_latency_ms: FiniteNumber | None = None
    first_char_latency_ms: FiniteNumber | None = None
    embedding_latency_ms: FiniteNumber | None = None
    rerank_latency_ms: FiniteNumber | None = None
    generation_latency_ms: FiniteNumber | None = None
    client_total_latency_ms: FiniteNumber | None = None
    server_total_latency_ms: FiniteNumber | None = None
    retrieval_status: _RetrievalStatus = "not_applicable"
    retrieved_document_ids: tuple[ArtifactId, ...] = ()
    retrieved_segment_ids: tuple[ArtifactId, ...] = ()
    citations: tuple[ArtifactId, ...] = ()
    permission_filtered_count: StrictInt = 0
    permission_violation: TriState = "unknown"
    answer_text: non_blank_text(20000) | None = None
    refusal: StrictBool | None = None
    human_reviewed: StrictBool | None = None
    answer_scores: tuple[AnswerMetricScore, ...] = ()
    tool_calls: tuple[ArtifactId, ...] = ()
    usage: dict[str, FiniteNumber] | None = None
    usage_source: _UsageSource = "unknown"
    simulated: StrictBool
    metadata: JsonObject = Field(default_factory=dict)

    @field_validator(*_LATENCY_FIELDS)
    @classmethod
    def _non_negative_latency(cls, value: float | None) -> float | None:
        if value is not None and value < 0:
            raise ValueError("latencies must not be negative")
        return value

    @field_validator("permission_filtered_count")
    @classmethod
    def _non_negative_filtered(cls, value: int) -> int:
        if value < 0:
            raise ValueError("permission_filtered_count must not be negative")
        return value

    @field_validator("usage")
    @classmethod
    def _check_usage(cls, value: dict[str, float] | None) -> dict[str, float] | None:
        return _check_usage_dict(value)

    @field_validator("metadata")
    @classmethod
    def _check_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        assert_no_sensitive_material(value, context="adapter response metadata")
        return value

    @model_validator(mode="after")
    def _check_response(self) -> "AdapterResponse":
        if self.outcome in ("failure", "error", "timeout") and self.error_type is None:
            raise ValueError(f"outcome={self.outcome!r} requires error_type")
        if self.outcome == "success" and (
            self.error_type is not None or self.error_message is not None
        ):
            raise ValueError("a successful response must not declare error fields")
        if self.answer_text is not None and self.outcome != "success":
            raise ValueError("answer_text is only allowed for successful responses")
        if self.retrieved_document_ids or self.retrieved_segment_ids:
            if self.retrieval_status != "ok":
                raise ValueError("retrieved ids require retrieval_status='ok'")
        if self.usage_source == "unknown" and self.usage is not None:
            raise ValueError("usage must be null when usage_source='unknown'")
        if self.usage_source != "unknown" and self.usage is None:
            raise ValueError("usage is required when usage_source is measured/estimated")
        ensure_unique(self.retrieved_document_ids)
        ensure_unique(self.retrieved_segment_ids)
        ensure_unique(self.citations)
        ensure_unique([score.metric_name for score in self.answer_scores])
        ensure_unique(self.tool_calls)
        return self


class ObservationExtras(_AdapterModel):
    """Per-observation context that lives beside the raw observation.

    The raw observation keeps the protocol-defined measurements; this envelope
    adds stage latency, usage, answer scoring inputs and invalid-sample
    details without altering the raw envelope.
    """

    origin: MeasurementOrigin
    simulated: StrictBool
    retrieval_status: _RetrievalStatus = "not_applicable"
    citations: tuple[ArtifactId, ...] = ()
    permission_filtered_count: StrictInt = 0
    refusal: StrictBool | None = None
    human_reviewed: StrictBool | None = None
    first_char_ms: FiniteNumber | None = None
    embedding_ms: FiniteNumber | None = None
    rerank_ms: FiniteNumber | None = None
    generation_ms: FiniteNumber | None = None
    client_total_ms: FiniteNumber | None = None
    server_total_ms: FiniteNumber | None = None
    usage: dict[str, FiniteNumber] | None = None
    usage_source: _UsageSource = "unknown"
    invalid_rule_code: Annotated[str, StringConstraints(pattern=ISSUE_CODE_PATTERN)] | None = None
    invalid_failure_category: InvalidFailureCategory | None = None
    invalid_reason: non_blank_text(1000) | None = None
    metadata: JsonObject = Field(default_factory=dict)

    @field_validator(
        "first_char_ms",
        "embedding_ms",
        "rerank_ms",
        "generation_ms",
        "client_total_ms",
        "server_total_ms",
    )
    @classmethod
    def _non_negative_stage(cls, value: float | None) -> float | None:
        if value is not None and value < 0:
            raise ValueError("stage latencies must not be negative")
        return value

    @field_validator("usage")
    @classmethod
    def _check_usage(cls, value: dict[str, float] | None) -> dict[str, float] | None:
        return _check_usage_dict(value)

    @field_validator("metadata")
    @classmethod
    def _check_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        assert_no_sensitive_material(value, context="observation metadata")
        return value

    @model_validator(mode="after")
    def _check_extras(self) -> "ObservationExtras":
        if self.origin is MeasurementOrigin.SIMULATED and not self.simulated:
            raise ValueError("a simulated origin requires simulated=true")
        if self.simulated and self.origin is not MeasurementOrigin.SIMULATED:
            raise ValueError("simulated=true requires origin='simulated'")
        if self.usage_source == "unknown" and self.usage is not None:
            raise ValueError("usage must be null when usage_source='unknown'")
        if self.usage_source != "unknown" and self.usage is None:
            raise ValueError("usage is required when usage_source is measured/estimated")
        if self.permission_filtered_count < 0:
            raise ValueError("permission_filtered_count must not be negative")
        if self.invalid_failure_category is not None or self.invalid_reason is not None:
            if self.invalid_rule_code is None:
                raise ValueError("invalid_rule_code is required with invalid details")
        ensure_unique(self.citations)
        return self


# ---------------------------------------------------------------------------
# Adapter interface and local deterministic simulated adapter
# ---------------------------------------------------------------------------
class StoredObservation(_AdapterModel):
    """A raw observation plus its auxiliary extras, ready to be persisted."""

    observation: RawRequestObservation
    extras: ObservationExtras

    @model_validator(mode="after")
    def _check_pair(self) -> "StoredObservation":
        observation = self.observation
        extras = self.extras
        if extras.origin is MeasurementOrigin.EXTERNAL_REAL and observation.answer_text is not None:
            raise ValueError(
                "external real observations must not persist the answer body "
                "(answer_text must be null)"
            )
        same_origin = (
            (extras.origin is MeasurementOrigin.SIMULATED) == extras.simulated
        )
        if not same_origin:
            raise ValueError("extras origin/simulated markers are inconsistent")
        if extras.retrieval_status != "ok" and (
            observation.retrieved_document_ids or observation.retrieved_segment_ids
        ):
            raise ValueError("retrieved ids require extras.retrieval_status='ok'")
        if observation.outcome == "invalid":
            if extras.invalid_rule_code is None:
                raise ValueError("invalid observations require extras.invalid_rule_code")
        elif (
            extras.invalid_rule_code is not None
            or extras.invalid_failure_category is not None
            or extras.invalid_reason is not None
        ):
            raise ValueError("invalid_* extras are only allowed for outcome='invalid'")
        if extras.human_reviewed is not None and observation.outcome != "success":
            raise ValueError("human_reviewed is only meaningful for successful observations")
        assert_no_sensitive_material(observation.answer_text, context="answer_text")
        assert_no_sensitive_material(observation.error_message, context="error_message")
        return self


class EvaluationAdapter(ABC):
    """Explicit boundary between the benchmark runner and a system under test."""

    adapter_id: ClassVar[str] = "abstract"
    adapter_version: ClassVar[str] = "1.0.0"
    origin: ClassVar[MeasurementOrigin] = MeasurementOrigin.EXTERNAL_REAL
    simulated: ClassVar[bool] = False
    probe_name: ClassVar[str] = "adapter"
    probe_version: ClassVar[str] = "1.0.0"

    def preflight(self, protocol: BenchmarkProtocol, candidate: CandidateConfig) -> None:
        """Check configuration/authorisation before any run is persisted."""
        return None

    @abstractmethod
    def evaluate(self, request: AdapterRequest) -> AdapterResponse:
        """Measure one request.  Must not mutate the request or runner state."""

    def describe(self) -> dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "adapter_version": self.adapter_version,
            "origin": self.origin.value,
            "simulated": self.simulated,
            "probe_name": self.probe_name,
            "probe_version": self.probe_version,
        }


SIMULATED_PROBE_NAME = "simulated-local"
SIMULATED_PROBE_VERSION = "1.0.0"


class SimulatedBehavior(_AdapterModel):
    """Deterministic negative-control switches for the simulated adapter."""

    miss_question_ids: tuple[ArtifactId, ...] = ()
    timeout_question_ids: tuple[ArtifactId, ...] = ()
    failure_question_ids: tuple[ArtifactId, ...] = ()
    invalid_question_ids: tuple[ArtifactId, ...] = ()
    unsupported_answer_question_ids: tuple[ArtifactId, ...] = ()
    latency_base_ms: FiniteNumber = 20.0
    usage_per_request: dict[str, FiniteNumber] = Field(
        default_factory=lambda: {"input_tokens": 120.0, "output_tokens": 40.0}
    )
    extra_document_ids: tuple[ArtifactId, ...] = ()

    @field_validator("latency_base_ms")
    @classmethod
    def _non_negative_base(cls, value: float) -> float:
        if value < 0:
            raise ValueError("latency_base_ms must not be negative")
        return value

    @field_validator("usage_per_request")
    @classmethod
    def _check_usage(cls, value: dict[str, float]) -> dict[str, float]:
        checked = _check_usage_dict(value)
        assert checked is not None
        return checked

    @model_validator(mode="after")
    def _check_switches(self) -> "SimulatedBehavior":
        groups = (
            self.miss_question_ids,
            self.timeout_question_ids,
            self.failure_question_ids,
            self.invalid_question_ids,
            self.unsupported_answer_question_ids,
        )
        flattened = [item for group in groups for item in group]
        ensure_unique(flattened)
        return self


def _unit_fraction(seed: int, *parts: str) -> float:
    key = ":".join([str(seed), *parts])
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return int(digest[:16], 16) / float(0xFFFFFFFFFFFFFFFF)


class SimulatedAdapter(EvaluationAdapter):
    """Local deterministic adapter that never touches the network.

    Every response is marked ``simulated=True`` and its usage is marked
    ``usage_source='estimated'``.  It exists only to verify the stage-7
    framework (runner, persistence, aggregation); results are never eligible
    for formal calibration.
    """

    adapter_id = "simulated-local"
    adapter_version = SIMULATED_PROBE_VERSION
    origin = MeasurementOrigin.SIMULATED
    simulated = True
    probe_name = SIMULATED_PROBE_NAME
    probe_version = SIMULATED_PROBE_VERSION

    def __init__(self, *, behavior: SimulatedBehavior | None = None, seed: int = 0) -> None:
        self.behavior = behavior or SimulatedBehavior()
        self.seed = seed

    def evaluate(self, request: AdapterRequest) -> AdapterResponse:
        behavior = self.behavior
        question = request.question
        qid = request.question_id
        if qid in behavior.timeout_question_ids:
            return AdapterResponse(
                outcome="timeout",
                error_type="timeout",
                error_message="simulated timeout",
                queue_latency_ms=behavior.latency_base_ms,
                simulated=True,
                usage=None,
                usage_source="unknown",
                metadata={"simulated": True, "profile": "timeout"},
            )
        if qid in behavior.failure_question_ids:
            return AdapterResponse(
                outcome="failure",
                error_type="upstream_error",
                error_message="simulated upstream failure",
                queue_latency_ms=behavior.latency_base_ms,
                simulated=True,
                usage=None,
                usage_source="unknown",
                metadata={"simulated": True, "profile": "failure"},
            )
        if qid in behavior.invalid_question_ids:
            return AdapterResponse(
                outcome="invalid",
                simulated=True,
                usage=None,
                usage_source="unknown",
                metadata={"simulated": True, "profile": "invalid"},
            )

        r1 = _unit_fraction(self.seed, "latency-a", qid, str(request.repeat_index), str(request.request_index))
        r2 = _unit_fraction(self.seed, "latency-b", qid, str(request.repeat_index), str(request.request_index))
        base = float(behavior.latency_base_ms)
        queue_ms = round(base + r1 * 5.0, 4)
        first_token_ms = round(base + 10.0 + r1 * 20.0, 4)
        full_ms = round(first_token_ms + 30.0 + r2 * 30.0, 4)
        retrieval_ms = round(4.0 + r2 * 4.0, 4)
        common = dict(
            simulated=True,
            queue_latency_ms=queue_ms,
            first_token_latency_ms=first_token_ms,
            full_answer_latency_ms=full_ms,
            residency_latency_ms=round(full_ms + 2.0, 4),
            retrieval_latency_ms=retrieval_ms,
            first_char_latency_ms=max(0.0, round(first_token_ms - 1.0, 4)),
            embedding_latency_ms=round(2.0 + r1, 4),
            rerank_latency_ms=round(1.0 + r2, 4),
            generation_latency_ms=round(full_ms - first_token_ms, 4),
            client_total_latency_ms=round(queue_ms + full_ms + 1.0, 4),
            server_total_latency_ms=round(full_ms + 1.0, 4),
            usage=dict(behavior.usage_per_request),
            usage_source="estimated",
        )

        if qid in behavior.miss_question_ids:
            return AdapterResponse(
                outcome="success",
                retrieval_status="empty",
                answer_text="I cannot answer this question from the available documents.",
                refusal=True,
                metadata={"simulated": True, "profile": "miss"},
                **common,
            )

        documents = list(question.expected_document_ids)
        segments = list(question.expected_segment_ids)
        citations = list(question.expected_document_ids)
        if qid in behavior.unsupported_answer_question_ids:
            citations = []
            answer_text = "Simulated unsupported answer without a supporting citation."
        else:
            citations = citations or documents
            pieces = []
            if question.reference_answer is not None:
                pieces.append(question.reference_answer)
            for point in question.answer_key_points:
                if point.text not in pieces:
                    pieces.append(point.text)
            answer_text = " ".join(pieces) if pieces else "Simulated answer."
        return AdapterResponse(
            outcome="success",
            retrieval_status="ok",
            retrieved_document_ids=tuple(documents),
            retrieved_segment_ids=tuple(segments),
            citations=tuple(citations),
            permission_filtered_count=0,
            permission_violation=False,
            answer_text=answer_text,
            refusal=False,
            metadata={"simulated": True, "profile": "default"},
            **common,
        )


# ---------------------------------------------------------------------------
# External real adapter (disabled by default)
# ---------------------------------------------------------------------------
class ExternalAuthorization(_AdapterModel):
    """Explicit authorisation required before the external real adapter runs."""

    enabled: StrictBool = False
    authorized_by: non_blank_text(120) | None = None
    authorization_ref: non_blank_text(200) | None = None
    allow_network: StrictBool = False
    allow_remote_endpoint: StrictBool = False

    @model_validator(mode="after")
    def _check_authorization(self) -> "ExternalAuthorization":
        if self.enabled:
            if self.authorized_by is None or self.authorization_ref is None:
                raise ValueError(
                    "enabled authorisation requires authorized_by and authorization_ref"
                )
            if not (self.allow_network or self.allow_remote_endpoint):
                raise ValueError(
                    "enabled authorisation requires allow_network=true or "
                    "allow_remote_endpoint=true"
                )
        return self


ExternalTransport = Any
"""Callable ``transport(AdapterRequest) -> AdapterResponse | Mapping``."""


class ExternalRealAdapter(EvaluationAdapter):
    """Adapter for an externally hosted real RAG system.

    Disabled by default: without an explicitly enabled
    :class:`ExternalAuthorization` (with ``allow_network`` or
    ``allow_remote_endpoint``) and a configured transport, :meth:`preflight`
    raises before any run is created or any call is made.  Responses are
    sanitised: the answer body is never persisted, error text is redacted and
    metadata drops secret/Cookie keys and sensitive paths.
    """

    adapter_id = "external-real"
    adapter_version = "1.0.0"
    origin = MeasurementOrigin.EXTERNAL_REAL
    simulated = False
    probe_name = "external-real-adapter"
    probe_version = "1.0.0"

    def __init__(
        self,
        *,
        authorization: ExternalAuthorization | None = None,
        transport: ExternalTransport | None = None,
        endpoint_label: str | None = None,
    ) -> None:
        self.authorization = authorization or ExternalAuthorization()
        self._transport = transport
        self.endpoint_label = endpoint_label

    def preflight(self, protocol: BenchmarkProtocol, candidate: CandidateConfig) -> None:
        if not self.authorization.enabled:
            raise AdapterNotAuthorizedError(
                "external real adapter is disabled by default; supply an explicit "
                "authorization with enabled=true"
            )
        if not (self.authorization.allow_network or self.authorization.allow_remote_endpoint):
            raise AdapterNotAuthorizedError(
                "external real adapter requires allow_network=true or "
                "allow_remote_endpoint=true"
            )
        if self.authorization.authorized_by is None or self.authorization.authorization_ref is None:
            raise AdapterNotAuthorizedError(
                "external real adapter requires authorized_by and authorization_ref"
            )
        if self._transport is None:
            raise AdapterNotConfiguredError(
                "external real adapter has no configured transport"
            )
        return None

    def evaluate(self, request: AdapterRequest) -> AdapterResponse:
        # Defensive re-check: never call a transport without authorisation.
        if not self.authorization.enabled:
            raise AdapterNotAuthorizedError()
        if self._transport is None:
            raise AdapterNotConfiguredError()
        try:
            raw = self._transport(request)
        except AdapterBoundaryError:
            raise
        except Exception as exc:  # transport failure is a boundary error
            raise AdapterIntegrationError(
                "transport_error",
                f"external transport failed: {type(exc).__name__}",
            ) from exc
        try:
            response = (
                raw
                if isinstance(raw, AdapterResponse)
                else AdapterResponse.model_validate(raw)
            )
        except ValidationError as exc:
            raise AdapterIntegrationError(
                "invalid_response", "external transport returned an invalid response"
            ) from exc
        return _sanitize_external_response(response)


def _sanitize_external_response(response: AdapterResponse) -> AdapterResponse:
    """Strip the answer body and redact/sanitise everything persisted."""
    if response.simulated:
        raise AdapterIntegrationError(
            "simulated_response_not_external",
            "the external real adapter must not return simulated responses",
        )
    metadata = sanitize_metadata(response.metadata)
    metadata = _sanitize_value(metadata, depth=0)
    assert isinstance(metadata, dict)
    sanitized = response.model_copy(
        update={
            "answer_text": None,
            "error_message": (
                redact_sensitive_text(response.error_message, limit=500)
                if response.error_message is not None
                else None
            ),
            "answer_scores": (),
            "metadata": metadata,
        }
    )
    # Defensive: nothing persisted may contain sensitive material.
    assert_no_sensitive_material(sanitized.answer_text, context="external answer_text")
    assert_no_sensitive_material(sanitized.error_message, context="external error_message")
    assert_no_sensitive_material(sanitized.metadata, context="external metadata")
    return sanitized


# ---------------------------------------------------------------------------
# External result import (offline, strict)
# ---------------------------------------------------------------------------
_ExternalOrigin = Literal["external_measured", "simulated"]
_IMPORT_MAX_DOCUMENT_BYTES = 5 * 1024 * 1024
_IMPORT_MAX_DEPTH = 32


class ExternalObservation(_AdapterModel):
    """One externally measured (or simulated) request result in an import file."""

    observation_id: ArtifactId
    question_id: ArtifactId
    repeat_index: StrictInt
    request_index: StrictInt
    started_at: UtcDatetime | None = None
    outcome: Literal["success", "failure", "timeout", "error", "invalid"]
    error_type: non_blank_text(120) | None = None
    error_message: non_blank_text(1000) | None = None
    latency_unit: Literal["ms", "s"] = "ms"
    queue_latency: FiniteNumber | None = None
    first_token_latency: FiniteNumber | None = None
    full_answer_latency: FiniteNumber | None = None
    residency_latency: FiniteNumber | None = None
    retrieval_latency: FiniteNumber | None = None
    first_char_latency: FiniteNumber | None = None
    embedding_latency: FiniteNumber | None = None
    rerank_latency: FiniteNumber | None = None
    generation_latency: FiniteNumber | None = None
    client_total_latency: FiniteNumber | None = None
    server_total_latency: FiniteNumber | None = None
    retrieval_status: _RetrievalStatus = "not_applicable"
    retrieved_document_ids: Annotated[list[ArtifactId], Field(max_length=200)] = Field(
        default_factory=list
    )
    retrieved_segment_ids: Annotated[list[ArtifactId], Field(max_length=500)] = Field(
        default_factory=list
    )
    citations: Annotated[list[ArtifactId], Field(max_length=500)] = Field(
        default_factory=list
    )
    permission_filtered_count: StrictInt = 0
    permission_violation: TriState = "unknown"
    answer_text: non_blank_text(20000) | None = None
    refusal: StrictBool | None = None
    human_reviewed: StrictBool | None = None
    answer_scores: Annotated[list[AnswerMetricScore], Field(max_length=20)] = Field(
        default_factory=list
    )
    tool_calls: Annotated[list[ArtifactId], Field(max_length=50)] = Field(
        default_factory=list
    )
    input_tokens: StrictInt | None = None
    output_tokens: StrictInt | None = None
    usage: dict[str, FiniteNumber] | None = None
    usage_source: _UsageSource = "unknown"
    simulated: StrictBool
    invalid_rule_code: Annotated[
        str, StringConstraints(pattern=ISSUE_CODE_PATTERN)
    ] | None = None
    invalid_failure_category: InvalidFailureCategory | None = None
    invalid_reason: non_blank_text(1000) | None = None
    metadata: JsonObject = Field(default_factory=dict)

    @field_validator(
        "queue_latency",
        "first_token_latency",
        "full_answer_latency",
        "residency_latency",
        "retrieval_latency",
        "first_char_latency",
        "embedding_latency",
        "rerank_latency",
        "generation_latency",
        "client_total_latency",
        "server_total_latency",
    )
    @classmethod
    def _non_negative_latency(cls, value: float | None) -> float | None:
        if value is not None and value < 0:
            raise ValueError("latencies must not be negative")
        return value

    @field_validator("permission_filtered_count")
    @classmethod
    def _non_negative_filtered(cls, value: int) -> int:
        if value < 0:
            raise ValueError("permission_filtered_count must not be negative")
        return value

    @field_validator("input_tokens", "output_tokens")
    @classmethod
    def _non_negative_tokens(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("token counts must not be negative")
        return value

    @field_validator("usage")
    @classmethod
    def _check_usage(cls, value: dict[str, float] | None) -> dict[str, float] | None:
        return _check_usage_dict(value)

    @field_validator("metadata")
    @classmethod
    def _check_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        assert_no_sensitive_material(value, context="imported observation metadata")
        return value

    @model_validator(mode="after")
    def _check_observation(self) -> "ExternalObservation":
        if self.repeat_index < 1:
            raise ValueError("repeat_index must be >= 1")
        if self.request_index < 0:
            raise ValueError("request_index must be >= 0")
        if self.outcome in ("failure", "error", "timeout") and self.error_type is None:
            raise ValueError(f"outcome={self.outcome!r} requires error_type")
        if self.outcome == "success" and (
            self.error_type is not None or self.error_message is not None
        ):
            raise ValueError("a successful observation must not declare error fields")
        if self.answer_text is not None and self.outcome != "success":
            raise ValueError("answer_text is only allowed for successful observations")
        if (self.retrieved_document_ids or self.retrieved_segment_ids) and (
            self.retrieval_status != "ok"
        ):
            raise ValueError("retrieved ids require retrieval_status='ok'")
        if self.usage_source == "unknown" and self.usage is not None:
            raise ValueError("usage must be null when usage_source='unknown'")
        if self.usage_source != "unknown" and self.usage is None:
            raise ValueError("usage is required when usage_source is measured/estimated")
        if self.outcome == "invalid" and self.invalid_rule_code is None:
            raise ValueError("an invalid observation requires invalid_rule_code")
        if self.outcome != "invalid" and (
            self.invalid_rule_code is not None
            or self.invalid_failure_category is not None
            or self.invalid_reason is not None
        ):
            raise ValueError("invalid_* fields are only allowed when outcome='invalid'")
        ensure_unique(self.retrieved_document_ids)
        ensure_unique(self.retrieved_segment_ids)
        ensure_unique(self.citations)
        ensure_unique([score.metric_name for score in self.answer_scores])
        ensure_unique(self.tool_calls)
        return self


class ExternalResultsDocument(_AdapterModel):
    """Strict, versioned import document for externally measured results."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    import_id: ArtifactId
    origin: _ExternalOrigin
    protocol_id: ArtifactId
    protocol_version: VersionString
    eval_set_id: ArtifactId
    eval_set_version: VersionString
    candidate_id: ArtifactId
    probe_name: non_blank_text(120)
    probe_version: VersionString | None = None
    executor: non_blank_text(120)
    trace_id: TraceId
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    environment: EnvironmentSpec | None = None
    random_seed: StrictInt | None = None
    repeats: StrictInt | None = None
    price_snapshot: PriceSnapshot | None = None
    observations: Annotated[list[ExternalObservation], Field(min_length=1, max_length=100000)]
    notes: Annotated[list[non_blank_text(500)], Field(max_length=50)] = Field(
        default_factory=list
    )

    @property
    def simulated(self) -> bool:
        return self.origin == "simulated"

    @model_validator(mode="after")
    def _check_document(self) -> "ExternalResultsDocument":
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must not be earlier than started_at")
        if self.random_seed is not None and self.random_seed < 0:
            raise ValueError("random_seed must be >= 0")
        if self.repeats is not None and self.repeats < 1:
            raise ValueError("repeats must be >= 1")
        ensure_unique([obs.observation_id for obs in self.observations])
        return self


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BenchmarkImportError("duplicate_key", f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise BenchmarkImportError(
        "invalid_json_constant", f"non-finite JSON constant is not allowed: {value!r}"
    )


def _check_depth(value: Any, *, depth: int = 0) -> None:
    if depth > _IMPORT_MAX_DEPTH:
        raise BenchmarkImportError(
            "document_too_deep", f"JSON nesting exceeds the limit of {_IMPORT_MAX_DEPTH}"
        )
    if isinstance(value, Mapping):
        for item in value.values():
            _check_depth(item, depth=depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_depth(item, depth=depth + 1)


def _format_validation_error(exc: ValidationError) -> list[str]:
    issues: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ())) or "<root>"
        issues.append(f"{location}: {error.get('msg', 'invalid value')}")
    return issues


def validate_external_results_document(
    data: Any, *, source: str = "<memory>"
) -> ExternalResultsDocument:
    """Validate an import mapping/document strictly and check origin markers."""
    if isinstance(data, ExternalResultsDocument):
        document = data
    elif isinstance(data, Mapping):
        try:
            document = ExternalResultsDocument.model_validate(dict(data))
        except ValidationError as exc:
            issues = _format_validation_error(exc)
            if any("sensitive" in issue.lower() for issue in issues):
                raise BenchmarkImportError(
                    "sensitive_material",
                    "imported results must not contain secrets, Cookies or sensitive paths",
                    source=source,
                    issues=issues,
                ) from exc
            raise BenchmarkImportError(
                "schema_validation_failed",
                "ExternalResultsDocument failed strict structural validation",
                source=source,
                issues=issues,
            ) from exc
    elif isinstance(data, str):
        parsed, source = _parse_import_text(data, source=source)
        return validate_external_results_document(parsed, source=source)
    else:
        raise BenchmarkImportError(
            "root_not_object", "the import document must be a JSON object", source=source
        )

    simulated_markers = [
        obs.observation_id for obs in document.observations if obs.simulated
    ]
    if document.origin == "external_measured":
        if simulated_markers:
            raise BenchmarkImportError(
                "simulated_marked_as_real",
                "a simulated observation cannot be imported as external_measured: "
                + ", ".join(simulated_markers[:5]),
                source=source,
            )
        if document.probe_name.strip().lower().startswith("simulated"):
            raise BenchmarkImportError(
                "simulated_marked_as_real",
                "a simulated probe cannot be imported as external_measured",
                source=source,
            )
    else:
        real_markers = [
            obs.observation_id for obs in document.observations if not obs.simulated
        ]
        if real_markers:
            raise BenchmarkImportError(
                "simulated_origin_requires_simulated_observations",
                "a simulated import document requires every observation to declare "
                "simulated=true: " + ", ".join(real_markers[:5]),
                source=source,
            )
    return document


def _parse_import_text(text: str, *, source: str) -> tuple[dict[str, Any], str]:
    if len(text.encode("utf-8")) > _IMPORT_MAX_DOCUMENT_BYTES:
        raise BenchmarkImportError(
            "document_too_large",
            f"import document exceeds {_IMPORT_MAX_DOCUMENT_BYTES} bytes",
            source=source,
        )
    try:
        data = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except BenchmarkImportError:
        raise
    except json.JSONDecodeError as exc:
        raise BenchmarkImportError(
            "invalid_json", f"document is not valid JSON: {exc.msg}", source=source
        ) from exc
    _check_depth(data)
    if not isinstance(data, dict):
        raise BenchmarkImportError(
            "root_not_object", "the top-level JSON value must be an object", source=source
        )
    return data, source


def load_external_results(
    path: str | Path, *, max_bytes: int = _IMPORT_MAX_DOCUMENT_BYTES
) -> ExternalResultsDocument:
    """Read and strictly validate an import file (read-only, offline)."""
    source = str(path)
    file_path = Path(path)
    try:
        stat = file_path.stat()
    except FileNotFoundError as exc:
        raise BenchmarkImportError(
            "file_not_found", "import document does not exist", source=source
        ) from exc
    except OSError as exc:
        raise BenchmarkImportError(
            "read_error", f"cannot stat import document: {exc}", source=source
        ) from exc
    if not file_path.is_file():
        raise BenchmarkImportError(
            "not_a_file", "import path is not a regular file", source=source
        )
    if stat.st_size > max_bytes:
        raise BenchmarkImportError(
            "document_too_large",
            f"import document is {stat.st_size} bytes, limit is {max_bytes}",
            source=source,
        )
    raw = file_path.read_bytes()
    if len(raw) > max_bytes:
        raise BenchmarkImportError(
            "document_too_large",
            f"import document is {len(raw)} bytes, limit is {max_bytes}",
            source=source,
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BenchmarkImportError(
            "invalid_encoding", "import document must be UTF-8 encoded", source=source
        ) from exc
    data, source = _parse_import_text(text, source=source)
    return validate_external_results_document(data, source=source)


# ---------------------------------------------------------------------------
# Import conversion helpers (pure, offline)
# ---------------------------------------------------------------------------
def _latency_metric(value: float | None, unit: str) -> MetricValue:
    if value is None:
        return MetricValue(value_status=ValueStatus.UNKNOWN, value=None, unit=unit)
    return MetricValue(value_status=ValueStatus.KNOWN, value=value, unit=unit)


def _convert_latency(value_ms: float | None, unit: str) -> float | None:
    if value_ms is None:
        return None
    if unit == "s":
        return value_ms / 1000.0
    return value_ms


def _scale_to_ms(value: float | None, source_unit: str) -> float | None:
    if value is None:
        return None
    if source_unit == "s":
        return value * 1000.0
    return value


def usage_cost(
    usage: Mapping[str, float] | None,
    price_snapshot: PriceSnapshot | None,
    *,
    currency_match: bool = True,
) -> float | None:
    """Return usage x price when the key set matches, else ``None`` (unknown)."""
    if price_snapshot is None or usage is None or not currency_match:
        return None
    if set(usage.keys()) != set(price_snapshot.prices.keys()):
        return None
    total = 0.0
    for key, amount in usage.items():
        total += float(amount) * float(price_snapshot.prices[key])
    return total / price_snapshot.scale


def external_document_to_manifest(
    document: ExternalResultsDocument,
    protocol: BenchmarkProtocol,
    *,
    run_id: str,
    eval_set_digest: str | None = None,
) -> RunManifest:
    """Build the RunManifest for an imported document (offline)."""
    if document.protocol_id != protocol.protocol_id or document.protocol_version != protocol.protocol_version:
        raise BenchmarkImportError(
            "protocol_mismatch",
            f"import document targets protocol {document.protocol_id}@"
            f"{document.protocol_version}, expected {protocol.protocol_id}@"
            f"{protocol.protocol_version}",
        )
    if document.eval_set_id != protocol.dataset.eval_set_id or document.eval_set_version != protocol.dataset.eval_set_version:
        raise BenchmarkImportError(
            "eval_set_mismatch",
            "import document eval set identity does not match the protocol",
        )
    if protocol.dataset.content_digest is not None and eval_set_digest is not None:
        if eval_set_digest != protocol.dataset.content_digest:
            raise BenchmarkImportError(
                "eval_set_digest_mismatch",
                "evaluation set content digest does not match the protocol",
            )
    candidate_ids = {candidate.candidate_id for candidate in protocol.candidates}
    if document.candidate_id not in candidate_ids:
        raise BenchmarkImportError(
            "candidate_not_in_protocol",
            f"candidate_id {document.candidate_id!r} is not declared in the protocol",
        )
    if document.random_seed is not None and document.random_seed != protocol.statistics.random_seed:
        raise BenchmarkImportError(
            "seed_mismatch", "import document random_seed does not match the protocol"
        )
    if document.repeats is not None and document.repeats != protocol.statistics.repeats:
        raise BenchmarkImportError(
            "repeats_mismatch", "import document repeats does not match the protocol"
        )
    origin = (
        MeasurementOrigin.SIMULATED
        if document.origin == "simulated"
        else MeasurementOrigin.EXTERNAL_REAL
    )
    return RunManifest(
        run_id=run_id,
        protocol_id=protocol.protocol_id,
        protocol_version=protocol.protocol_version,
        eval_set_id=protocol.dataset.eval_set_id,
        eval_set_version=protocol.dataset.eval_set_version,
        eval_set_content_digest=eval_set_digest,
        candidate_id=document.candidate_id,
        origin=origin,
        probe_name=document.probe_name,
        probe_version=document.probe_version,
        executor=document.executor,
        started_at=document.started_at,
        finished_at=document.finished_at,
        environment=document.environment or protocol.environment,
        random_seed=protocol.statistics.random_seed,
        repeats=protocol.statistics.repeats,
        source_versions={"import_document": document.import_id},
        trace_id=document.trace_id,
        notes=list(document.notes),
    )


def external_document_to_observations(
    document: ExternalResultsDocument,
    *,
    protocol: BenchmarkProtocol,
    run_id: str,
    price_snapshot: PriceSnapshot | None = None,
) -> tuple[list[StoredObservation], list[InvalidSample]]:
    """Convert an import document into stored observations and invalid samples.

    Pure and offline: latency values are converted from the observation's
    declared unit into the protocol's declared latency unit.  Cost is derived
    only when a complete usage dict and matching price snapshot exist.
    """
    origin = (
        MeasurementOrigin.SIMULATED
        if document.origin == "simulated"
        else MeasurementOrigin.EXTERNAL_REAL
    )
    latency_unit = protocol.latency_definitions.unit
    effective_snapshot = price_snapshot or document.price_snapshot
    currency_match = (
        effective_snapshot is not None
        and effective_snapshot.currency == protocol.metric_definitions.cost.currency
    )
    observations: list[StoredObservation] = []
    invalid_samples: list[InvalidSample] = []
    for index, item in enumerate(document.observations, start=1):
        source_unit = item.latency_unit
        queue_ms = _scale_to_ms(item.queue_latency, source_unit)
        first_token_ms = _scale_to_ms(item.first_token_latency, source_unit)
        full_ms = _scale_to_ms(item.full_answer_latency, source_unit)
        residency_ms = _scale_to_ms(item.residency_latency, source_unit)
        retrieval_ms = _scale_to_ms(item.retrieval_latency, source_unit)
        cost_amount = usage_cost(
            item.usage, effective_snapshot, currency_match=currency_match
        )
        observation = RawRequestObservation(
            observation_id=item.observation_id,
            run_id=run_id,
            candidate_id=document.candidate_id,
            question_id=item.question_id,
            repeat_index=item.repeat_index,
            request_index=item.request_index,
            trace_id=document.trace_id,
            started_at=item.started_at or document.started_at,
            queue_latency=_latency_metric(
                _convert_latency(queue_ms, latency_unit), latency_unit
            ),
            first_token_latency=_latency_metric(
                _convert_latency(first_token_ms, latency_unit), latency_unit
            ),
            full_answer_latency=_latency_metric(
                _convert_latency(full_ms, latency_unit), latency_unit
            ),
            residency_latency=_latency_metric(
                _convert_latency(residency_ms, latency_unit), latency_unit
            ),
            retrieval_latency=(
                _latency_metric(
                    _convert_latency(retrieval_ms, latency_unit), latency_unit
                )
                if retrieval_ms is not None
                else None
            ),
            input_tokens=(
                MetricValue(
                    value_status=ValueStatus.KNOWN, value=item.input_tokens, unit="tokens"
                )
                if item.input_tokens is not None
                else None
            ),
            output_tokens=(
                MetricValue(
                    value_status=ValueStatus.KNOWN, value=item.output_tokens, unit="tokens"
                )
                if item.output_tokens is not None
                else None
            ),
            outcome=item.outcome,
            valid=item.outcome != "invalid",
            error_type=item.error_type,
            error_message=item.error_message,
            retrieved_document_ids=list(item.retrieved_document_ids),
            retrieved_segment_ids=list(item.retrieved_segment_ids),
            answer_text=(
                item.answer_text
                if origin is not MeasurementOrigin.EXTERNAL_REAL
                or item.answer_text is None
                else None
            ),
            answer_scores=list(item.answer_scores),
            tool_calls=list(item.tool_calls),
            permission_violation=item.permission_violation,
            cost=(
                MetricValue(value_status=ValueStatus.KNOWN, value=cost_amount, unit="major")
                if cost_amount is not None
                else None
            ),
            currency=(
                protocol.metric_definitions.cost.currency if cost_amount is not None else None
            ),
        )
        extras = ObservationExtras(
            origin=origin,
            simulated=item.simulated,
            retrieval_status=item.retrieval_status,
            citations=tuple(item.citations),
            permission_filtered_count=item.permission_filtered_count,
            refusal=item.refusal,
            human_reviewed=item.human_reviewed,
            first_char_ms=_scale_to_ms(item.first_char_latency, source_unit),
            embedding_ms=_scale_to_ms(item.embedding_latency, source_unit),
            rerank_ms=_scale_to_ms(item.rerank_latency, source_unit),
            generation_ms=_scale_to_ms(item.generation_latency, source_unit),
            client_total_ms=_scale_to_ms(item.client_total_latency, source_unit),
            server_total_ms=_scale_to_ms(item.server_total_latency, source_unit),
            usage=dict(item.usage) if item.usage is not None else None,
            usage_source=item.usage_source,
            invalid_rule_code=item.invalid_rule_code,
            invalid_failure_category=item.invalid_failure_category,
            invalid_reason=item.invalid_reason,
            metadata=dict(item.metadata),
        )
        observations.append(StoredObservation(observation=observation, extras=extras))
        if item.outcome == "invalid":
            assert item.invalid_rule_code is not None
            invalid_samples.append(
                InvalidSample(
                    invalid_sample_id=f"inv-{index:06d}",
                    run_id=run_id,
                    observation_id=item.observation_id,
                    rule_code=item.invalid_rule_code,
                    failure_category=item.invalid_failure_category or "other",
                    reason=item.invalid_reason
                    or "invalid observation reported by imported results",
                    excluded_from_aggregates=True,
                    recorded_at=item.started_at or document.started_at,
                )
            )
    return observations, invalid_samples
