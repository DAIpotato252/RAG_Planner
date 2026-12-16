"""Stage 7 benchmark runner: controlled execution and offline result import.

The runner is the only place that drives an :class:`EvaluationAdapter`.  It:

* enforces hard limits (max adapter requests, concurrency, duration, cost) and
  keeps every partial/failed result instead of discarding it;
* persists raw observations, invalid samples, aggregates and the verdict in one
  immutable terminal write through :mod:`app.services.benchmark_store`;
* marks every simulated artefact as ``simulated`` (origin ``simulated``) so it
  can never be mistaken for a real measurement;
* imports externally measured results from a strict schema document without
  performing any network call.

Nothing in this module performs network I/O.  The only calls to an external
system happen through an explicitly authorised adapter transport supplied by
the caller.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.benchmark import (
    EvalQuestion,
    EvalSet,
    InvalidSample,
    MeasurementOrigin,
    MetricValue,
    RawRequestObservation,
    RunManifest,
    ValueStatus,
)
from app.schemas.benchmark import BenchmarkProtocol
from app.services.benchmark_adapters import (
    AdapterBoundaryError,
    AdapterFatalError,
    AdapterNotAuthorizedError,
    AdapterRequest,
    AdapterResponse,
    BenchmarkImportError,
    EvaluationAdapter,
    ExternalResultsDocument,
    ObservationExtras,
    StoredObservation,
    external_document_to_manifest,
    external_document_to_observations,
    load_external_results,
    redact_sensitive_text,
    usage_cost,
    validate_external_results_document,
)
from app.services.benchmark_contracts import (
    BenchmarkContractError,
    eval_set_content_digest,
    validate_eval_set_against_protocol,
    validate_run_manifest_against_protocol,
)
from app.services.benchmark_metrics import (
    AggregationResult,
    EvaluationContext,
    RequestMetricsRecord,
    VerdictResult,
    aggregate_benchmark,
    judge_verdict,
)
from app.services.benchmark_store import (
    BenchmarkStoreError,
    append_event,
    create_run,
    finalize_run,
    record_progress,
    transition_run,
)

__all__ = [
    "RUNNER_VERSION",
    "ExecutionLimits",
    "RunExecutionResult",
    "RunnerError",
    "run_benchmark",
    "import_external_benchmark_run",
]

RUNNER_VERSION = "stage7-runner/1.0.0"

_RULE_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,127}$")
_INVALID_CATEGORIES = (
    "timeout",
    "upstream_error",
    "rate_limited",
    "invalid_response",
    "permission_leak",
    "harness_error",
    "protocol_deviation",
    "other",
)
_LATENCY_ATTRS = (
    ("queue_latency_ms", "queue_latency"),
    ("first_token_latency_ms", "first_token_latency"),
    ("full_answer_latency_ms", "full_answer_latency"),
    ("residency_latency_ms", "residency_latency"),
)
_STAGE_ATTRS = (
    ("first_char_latency_ms", "first_char_ms"),
    ("embedding_latency_ms", "embedding_ms"),
    ("rerank_latency_ms", "rerank_ms"),
    ("generation_latency_ms", "generation_ms"),
    ("client_total_latency_ms", "client_total_ms"),
    ("server_total_latency_ms", "server_total_ms"),
)


class RunnerError(ValueError):
    """Raised before a run is created when the request cannot be executed."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class ExecutionLimits(BaseModel):
    """Hard limits enforced by the runner.  ``None`` means "protocol default"."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_requests: int | None = None
    max_concurrency: int | None = None
    max_duration_seconds: float | None = None
    max_cost: float | None = None
    timeout_seconds: float | None = None

    @field_validator("max_requests", "max_concurrency")
    @classmethod
    def _positive_int(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError("limit must be >= 1 when provided")
        return value

    @field_validator("max_duration_seconds", "max_cost", "timeout_seconds")
    @classmethod
    def _positive_float(cls, value: float | None) -> float | None:
        if value is not None and not (value > 0):
            raise ValueError("limit must be > 0 when provided")
        return value


class RunExecutionResult(BaseModel):
    """Everything the runner persisted for one run (returned to the caller)."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    run_id: str
    trace_id: str
    status: str
    outcome: str
    origin: str
    simulated: bool
    failure_stage: str | None = None
    error_message: str | None = None
    limit_reasons: tuple[str, ...] = ()
    requests_planned: int = 0
    requests_completed: int = 0
    requests_failed: int = 0
    warmup_requests_completed: int = 0
    observations: tuple[StoredObservation, ...] = ()
    invalid_samples: tuple[InvalidSample, ...] = ()
    aggregate_result: AggregationResult | None = None
    verdict: VerdictResult | None = None
    manifest: RunManifest
    metric_metadata: dict[str, Any] = Field(default_factory=dict)
    cost_spent_known: float | None = None
    stored: bool = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _metric(value: float | None, unit: str) -> MetricValue:
    if value is None:
        return MetricValue(value_status=ValueStatus.UNKNOWN, value=None, unit=unit)
    return MetricValue(value_status=ValueStatus.KNOWN, value=value, unit=unit)


def _to_unit(ms: float | None, unit: str) -> float | None:
    if ms is None:
        return None
    return ms / 1000.0 if unit == "s" else ms


def _pick(metadata: Mapping[str, Any], key: str, default: Any) -> Any:
    value = metadata.get(key)
    return default if value is None else value


def _invalid_details(
    response: AdapterResponse, *, simulated: bool, request_index: int
) -> tuple[str, str, str]:
    metadata = response.metadata
    rule_code = metadata.get("invalid_rule_code")
    if not isinstance(rule_code, str) or not _RULE_CODE_RE.fullmatch(rule_code):
        rule_code = "simulated_invalid_request" if simulated else "adapter_invalid_response"
    category = metadata.get("invalid_failure_category")
    if category not in _INVALID_CATEGORIES:
        category = "invalid_response"
    reason = metadata.get("invalid_reason")
    if not isinstance(reason, str) or not reason.strip():
        reason = f"adapter reported outcome='invalid' for request {request_index} (simulated={simulated})"
    reason = re.sub(r"\s+", " ", reason).strip()
    return rule_code, category, redact_sensitive_text(reason, limit=1000).strip()[:1000]


def _response_to_stored(
    *,
    response: AdapterResponse,
    question_id: str,
    protocol: BenchmarkProtocol,
    run_id: str,
    trace_id: str,
    candidate_id: str,
    request_index: int,
    repeat_index: int,
    started_at: datetime,
    origin: MeasurementOrigin,
    price_snapshot: Any,
    currency_match: bool,
) -> tuple[StoredObservation, float | None]:
    """Convert one adapter response into a raw observation + extras.

    Returns the stored observation and the known cost (``None`` when unknown).
    """
    latency_unit = protocol.latency_definitions.unit
    simulated = origin is MeasurementOrigin.SIMULATED
    outcome = response.outcome
    error_type = response.error_type if outcome in ("failure", "error", "timeout") else None
    error_message: str | None = None
    if outcome in ("failure", "error", "timeout") and response.error_message is not None:
        cleaned = redact_sensitive_text(response.error_message, limit=500).strip()[:500]
        error_message = cleaned or None
    answer_text: str | None = None
    if outcome == "success" and origin is not MeasurementOrigin.EXTERNAL_REAL:
        answer_text = response.answer_text

    cost = usage_cost(response.usage, price_snapshot, currency_match=currency_match)
    retrieval_ms = response.retrieval_latency_ms
    observation = RawRequestObservation(
        observation_id=f"obs-{request_index:06d}",
        run_id=run_id,
        candidate_id=candidate_id,
        question_id=question_id,
        repeat_index=repeat_index,
        request_index=request_index,
        trace_id=trace_id,
        started_at=started_at,
        queue_latency=_metric(
            _to_unit(response.queue_latency_ms, latency_unit), latency_unit
        ),
        first_token_latency=_metric(
            _to_unit(response.first_token_latency_ms, latency_unit), latency_unit
        ),
        full_answer_latency=_metric(
            _to_unit(response.full_answer_latency_ms, latency_unit), latency_unit
        ),
        residency_latency=_metric(
            _to_unit(response.residency_latency_ms, latency_unit), latency_unit
        ),
        retrieval_latency=(
            _metric(_to_unit(retrieval_ms, latency_unit), latency_unit)
            if retrieval_ms is not None
            else None
        ),
        input_tokens=(
            MetricValue(
                value_status=ValueStatus.KNOWN,
                value=response.usage["input_tokens"],
                unit="tokens",
            )
            if response.usage is not None and "input_tokens" in response.usage
            else None
        ),
        output_tokens=(
            MetricValue(
                value_status=ValueStatus.KNOWN,
                value=response.usage["output_tokens"],
                unit="tokens",
            )
            if response.usage is not None and "output_tokens" in response.usage
            else None
        ),
        outcome=outcome,
        valid=outcome != "invalid",
        error_type=error_type,
        error_message=error_message,
        retrieved_document_ids=(
            tuple(response.retrieved_document_ids)
            if response.retrieval_status == "ok"
            else ()
        ),
        retrieved_segment_ids=(
            tuple(response.retrieved_segment_ids)
            if response.retrieval_status == "ok"
            else ()
        ),
        answer_text=answer_text,
        answer_scores=tuple(response.answer_scores),
        tool_calls=tuple(response.tool_calls),
        permission_violation=response.permission_violation,
        cost=(
            MetricValue(value_status=ValueStatus.KNOWN, value=cost, unit="major")
            if cost is not None
            else None
        ),
        currency=(
            protocol.metric_definitions.cost.currency if cost is not None else None
        ),
    )
    extras_payload: dict[str, Any] = {
        "origin": origin,
        "simulated": simulated,
        "retrieval_status": response.retrieval_status,
        "citations": tuple(response.citations),
        "permission_filtered_count": response.permission_filtered_count,
        "refusal": response.refusal,
        "human_reviewed": response.human_reviewed if outcome == "success" else None,
        "usage": dict(response.usage) if response.usage is not None else None,
        "usage_source": response.usage_source,
        "metadata": {
            **{k: v for k, v in response.metadata.items()},
            "simulated": simulated,
            "origin": origin.value,
        },
    }
    for attr, name in _STAGE_ATTRS:
        extras_payload[name] = getattr(response, attr)
    if outcome == "invalid":
        rule_code, category, reason = _invalid_details(
            response, simulated=simulated, request_index=request_index
        )
        extras_payload["invalid_rule_code"] = rule_code
        extras_payload["invalid_failure_category"] = category
        extras_payload["invalid_reason"] = reason
    extras = ObservationExtras(**extras_payload)
    return StoredObservation(observation=observation, extras=extras), cost


def _failed_response(
    *,
    adapter: EvaluationAdapter,
    outcome: str,
    error_type: str,
    message: str,
) -> AdapterResponse:
    clean_type = re.sub(r"[^a-zA-Z0-9_]+", "_", error_type).strip("_")[:120] or "adapter_error"
    clean_message = re.sub(r"[\r\n\t]+", " ", message)
    clean_message = re.sub(r"\s+", " ", clean_message).strip()
    return AdapterResponse(
        outcome=outcome,
        error_type=clean_type,
        error_message=redact_sensitive_text(clean_message, limit=500).strip()[:500] or "request failed",
        simulated=bool(adapter.simulated),
        usage=None,
        usage_source="unknown",
        metadata={"simulated": bool(adapter.simulated), "runner_generated": True},
    )


def _call_adapter(
    adapter: EvaluationAdapter, request: AdapterRequest
) -> tuple[str, Any]:
    """Worker entry: never raises; returns ("ok"|"error"|"fatal", payload)."""
    try:
        response = adapter.evaluate(request)
    except AdapterFatalError as exc:
        return "fatal", exc
    except AdapterBoundaryError as exc:
        return "error", exc
    except Exception as exc:  # noqa: BLE001 - adapter failures are retained as data
        return "error", exc
    if not isinstance(response, AdapterResponse):
        return "fatal", AdapterBoundaryError(
            "adapter_contract_violation",
            f"adapter returned {type(response).__name__}, expected AdapterResponse",
        )
    return "ok", response


def _check_adapter(adapter: EvaluationAdapter, protocol: BenchmarkProtocol) -> None:
    if not isinstance(adapter, EvaluationAdapter):
        raise RunnerError(
            "invalid_adapter", "adapter must be an EvaluationAdapter instance"
        )
    origin = adapter.origin
    if (origin is MeasurementOrigin.SIMULATED) != bool(adapter.simulated):
        raise AdapterBoundaryError(
            "adapter_origin_inconsistent",
            "adapter origin and simulated flag are inconsistent",
        )
    if origin is MeasurementOrigin.EXTERNAL_REAL:
        authorization = getattr(adapter, "authorization", None)
        if authorization is None or not bool(getattr(authorization, "enabled", False)):
            raise AdapterNotAuthorizedError(
                "external real adapter requires an explicitly enabled authorization"
            )
    candidates = {
        candidate.candidate_id: candidate for candidate in protocol.candidates
    }
    return candidates  # type: ignore[return-value]


def _make_request(
    *,
    run_id: str,
    candidate_id: str,
    question: EvalQuestion,
    repeat_index: int,
    request_index: int,
    random_seed: int,
    attempt: str,
) -> AdapterRequest:
    return AdapterRequest(
        run_id=run_id,
        candidate_id=candidate_id,
        question_id=question.question_id,
        question=question,
        repeat_index=repeat_index,
        request_index=request_index,
        random_seed=random_seed,
        attempt=attempt,  # type: ignore[arg-type]
    )


def _to_metric_record(
    stored: StoredObservation,
    *,
    latency_unit: str,
    protocol_unit_ms: float = 1.0,
) -> RequestMetricsRecord:
    obs = stored.observation
    extras = stored.extras

    def ms(metric_value: MetricValue | None) -> float | None:
        if metric_value is None or metric_value.value is None:
            return None
        value = metric_value.value
        if metric_value.unit == latency_unit:
            return value
        # stored latencies are in the protocol unit; metrics expects ms
        if latency_unit == "s":
            return value * 1000.0
        return value

    return RequestMetricsRecord(
        request_id=obs.observation_id,
        question_id=obs.question_id,
        outcome=obs.outcome,
        error_type=obs.error_type,
        retrieval_status=extras.retrieval_status,
        retrieved_document_ids=tuple(obs.retrieved_document_ids),
        retrieved_segment_ids=tuple(obs.retrieved_segment_ids),
        citations=tuple(extras.citations),
        permission_filtered_count=extras.permission_filtered_count,
        queue_ms=ms(obs.queue_latency),
        first_token_ms=ms(obs.first_token_latency),
        first_char_ms=extras.first_char_ms,
        full_answer_ms=ms(obs.full_answer_latency),
        residency_ms=ms(obs.residency_latency),
        embedding_ms=extras.embedding_ms,
        retrieval_ms=ms(obs.retrieval_latency),
        rerank_ms=extras.rerank_ms,
        generation_ms=extras.generation_ms,
        client_total_ms=extras.client_total_ms,
        server_total_ms=extras.server_total_ms,
        answer_text=obs.answer_text,
        refusal=extras.refusal,
        human_reviewed=extras.human_reviewed,
        usage=dict(extras.usage) if extras.usage is not None else None,
        permission_violation=obs.permission_violation,
    )


def _outcome_from_verdict(status: str, verdict: VerdictResult | None) -> str:
    if status in ("failed", "invalid"):
        return "invalid"
    if verdict is None:
        return "not_evaluated"
    mapping = {
        "pass": "pass",
        "fail": "fail",
        "partial": "partial",
        "invalid": "invalid",
        "unknown": "not_evaluated",
    }
    return mapping.get(verdict.outcome, "not_evaluated")


def _aggregate_and_judge(
    *,
    stored_items: Sequence[StoredObservation],
    protocol: BenchmarkProtocol,
    eval_set: EvalSet,
    price_snapshot: Any,
    measurement_duration_seconds: float,
    run_status: str,
    environment_status: str,
    harness_status: str,
    expected_valid_requests: int | None,
    relevance_field: str,
    known_source_ids: Sequence[str] | None,
) -> tuple[AggregationResult, VerdictResult]:
    latency_unit = protocol.latency_definitions.unit
    records = [
        _to_metric_record(item, latency_unit=latency_unit) for item in stored_items
    ]
    result = aggregate_benchmark(
        records,
        protocol,
        eval_set=eval_set,
        price_snapshot=price_snapshot,
        measurement_duration_seconds=measurement_duration_seconds,
        relevance_field=relevance_field,  # type: ignore[arg-type]
        known_source_ids=known_source_ids,
    )
    context = EvaluationContext(
        run_status=run_status,  # type: ignore[arg-type]
        environment_status=environment_status,  # type: ignore[arg-type]
        harness_status=harness_status,  # type: ignore[arg-type]
        expected_valid_requests=expected_valid_requests,
    )
    verdict = judge_verdict(result, protocol, context)
    return result, verdict


# ---------------------------------------------------------------------------
# run_benchmark
# ---------------------------------------------------------------------------
def run_benchmark(
    *,
    db_path: str | Path | Any,
    adapter: EvaluationAdapter,
    protocol: BenchmarkProtocol,
    eval_set: EvalSet,
    run_id: str | None = None,
    trace_id: str | None = None,
    candidate_id: str | None = None,
    limits: ExecutionLimits | None = None,
    price_snapshot: Any = None,
    question_ids: Sequence[str] | None = None,
    known_source_ids: Sequence[str] | None = None,
    relevance_field: str = "document",
    environment_status: str = "available",
    interrupt_event: threading.Event | None = None,
) -> RunExecutionResult:
    """Execute a benchmark run against an adapter under hard limits."""
    if not isinstance(adapter, EvaluationAdapter):
        raise RunnerError("invalid_adapter", "adapter must be an EvaluationAdapter")
    if not isinstance(protocol, BenchmarkProtocol):
        protocol = BenchmarkProtocol.model_validate(protocol)
    if not isinstance(eval_set, EvalSet):
        eval_set = EvalSet.model_validate(eval_set)
    if limits is None:
        limits = ExecutionLimits()
    elif not isinstance(limits, ExecutionLimits):
        limits = ExecutionLimits.model_validate(limits)
    validate_eval_set_against_protocol(eval_set, protocol)
    candidates = {c.candidate_id: c for c in protocol.candidates}
    if candidate_id is None:
        if not protocol.candidates:
            raise RunnerError("no_candidate", "protocol declares no candidates")
        candidate = protocol.candidates[0]
    else:
        candidate = candidates.get(candidate_id)  # type: ignore[assignment]
        if candidate is None:
            raise RunnerError(
                "candidate_not_in_protocol",
                f"candidate {candidate_id!r} is not declared in the protocol",
            )
    try:
        _check_adapter(adapter, protocol)
        adapter.preflight(protocol, candidate)
    except AdapterNotAuthorizedError:
        raise
    except AdapterBoundaryError as exc:
        raise

    questions_by_id = {q.question_id: q for q in eval_set.questions}
    if question_ids is None:
        selected = list(eval_set.questions)
        subset = False
    else:
        selected = []
        seen: set[str] = set()
        for qid in question_ids:
            if qid not in questions_by_id:
                raise RunnerError(
                    "unknown_question", f"question {qid!r} is not in the eval set"
                )
            if qid in seen:
                continue
            seen.add(qid)
            selected.append(questions_by_id[qid])
        subset = len(selected) != len(eval_set.questions)
    if not selected:
        raise RunnerError("no_questions", "no questions selected for the run")

    seed = protocol.statistics.random_seed
    repeats = protocol.statistics.repeats
    measured_plan: list[tuple[EvalQuestion, int, int]] = []
    request_index = 0
    for repeat_index in range(1, repeats + 1):
        for question in selected:
            measured_plan.append((question, repeat_index, request_index))
            request_index += 1

    effective_concurrency = protocol.load.concurrency
    if limits.max_concurrency is not None:
        effective_concurrency = max(1, min(effective_concurrency, limits.max_concurrency))
    timeout_seconds = (
        limits.timeout_seconds
        if limits.timeout_seconds is not None
        else float(protocol.load.timeout_seconds)
    )
    warmup_count = int(protocol.load.warmup_requests)

    run_id = run_id or f"run-{uuid.uuid4().hex[:16]}"
    trace_id = trace_id or f"trace-{uuid.uuid4().hex[:16]}"
    simulated = adapter.origin is MeasurementOrigin.SIMULATED
    origin = adapter.origin
    started_at = _utcnow()
    manifest = RunManifest(
        run_id=run_id,
        protocol_id=protocol.protocol_id,
        protocol_version=protocol.protocol_version,
        eval_set_id=eval_set.eval_set_id,
        eval_set_version=eval_set.eval_set_version,
        eval_set_content_digest=eval_set_content_digest(eval_set),
        candidate_id=candidate.candidate_id,
        origin=origin,
        trace_id=trace_id,
        probe_name=adapter.probe_name,
        probe_version=adapter.probe_version,
        executor=RUNNER_VERSION,
        environment=protocol.environment,
        random_seed=seed,
        repeats=repeats,
        started_at=started_at,
        notes=(
            [
                "SIMULATED run: local deterministic adapter; results are for "
                "framework verification only and are NOT eligible for calibration"
            ]
            if simulated
            else ["external real adapter run; answer bodies are not persisted"]
        ),
    )
    create_run(
        db_path,
        manifest=manifest,
        protocol=protocol,
        eval_set=eval_set,
        price_snapshot=price_snapshot,
        requests_planned=len(measured_plan),
    )
    transition_run(db_path, run_id, "running", warmup_requests_completed=0)

    currency_match = (
        price_snapshot is not None
        and price_snapshot.currency == protocol.metric_definitions.cost.currency
    )
    cost_spent = 0.0
    cost_known_any = False
    cost_unknown_requests = 0
    cost_sources = {"measured": 0, "estimated": 0, "unknown": 0}
    total_adapter_calls = 0
    warmup_completed = 0
    stop_reason: str | None = None
    fatal_error: Exception | None = None
    observations: list[StoredObservation] = []
    invalid_samples: list[InvalidSample] = []
    started_mono = time.monotonic()

    def elapsed() -> float:
        return time.monotonic() - started_mono

    def account_cost(response: AdapterResponse, cost: float | None) -> None:
        nonlocal cost_spent, cost_known_any, cost_unknown_requests
        source = response.usage_source
        if source in cost_sources:
            cost_sources[source] += 1
        if cost is not None:
            cost_spent += cost
            cost_known_any = True
        else:
            cost_unknown_requests += 1

    # -- warmup (not measured, not persisted as observations) ---------------
    for wi in range(warmup_count):
        if interrupt_event is not None and interrupt_event.is_set():
            stop_reason = "interrupted"
            break
        if (
            limits.max_duration_seconds is not None
            and elapsed() > limits.max_duration_seconds
        ):
            stop_reason = "max_duration_reached"
            break
        if limits.max_requests is not None and total_adapter_calls >= limits.max_requests:
            stop_reason = "max_requests_reached"
            break
        question = selected[wi % len(selected)]
        try:
            request = _make_request(
                run_id=run_id,
                candidate_id=candidate.candidate_id,
                question=question,
                repeat_index=1,
                request_index=wi,
                random_seed=seed,
                attempt="warmup",
            )
        except Exception as exc:  # noqa: BLE001
            fatal_error = AdapterBoundaryError("warmup_request_invalid", str(exc))
            stop_reason = "adapter_fatal"
            break
        total_adapter_calls += 1
        status, payload = _call_adapter(adapter, request)
        if status == "fatal":
            fatal_error = payload
            stop_reason = "adapter_fatal"
            append_event(
                db_path,
                run_id,
                "error",
                stage="warmup",
                message=redact_sensitive_text(str(payload), limit=800),
                payload={"code": getattr(payload, "code", "adapter_fatal")},
            )
            break
        if status == "error":
            exc = payload
            code = getattr(exc, "code", "adapter_exception")
            append_event(
                db_path,
                run_id,
                "error",
                stage="warmup",
                message=redact_sensitive_text(str(exc), limit=800),
                payload={"code": code},
            )
            continue
        response = payload
        warmup_completed += 1
        cost = usage_cost(response.usage, price_snapshot, currency_match=currency_match)
        account_cost(response, cost)
    if warmup_completed:
        record_progress(
            db_path,
            run_id,
            stage="warmup",
            message=f"warmup {warmup_completed}/{warmup_count}",
            warmup_requests_completed=warmup_completed,
        )

    # -- measured requests ---------------------------------------------------
    next_submit = 0
    pending: dict[Future[tuple[str, Any]], tuple[AdapterRequest, float, datetime]] = {}
    abandon_reasons = ("interrupted", "max_duration_reached", "adapter_fatal")

    def record_response(
        response: AdapterResponse, request: AdapterRequest, wall_start: datetime
    ) -> None:
        nonlocal fatal_error, stop_reason
        try:
            stored, cost = _response_to_stored(
                response=response,
                question_id=request.question_id,
                protocol=protocol,
                run_id=run_id,
                trace_id=trace_id,
                candidate_id=candidate.candidate_id,
                request_index=request.request_index,
                repeat_index=request.repeat_index,
                started_at=wall_start,
                origin=origin,
                price_snapshot=price_snapshot,
                currency_match=currency_match,
            )
        except Exception as exc:  # noqa: BLE001
            fatal_error = AdapterBoundaryError(
                "observation_invalid", f"could not record response: {exc}"
            )
            stop_reason = "adapter_fatal"
            append_event(
                db_path,
                run_id,
                "error",
                stage="execute",
                message=redact_sensitive_text(str(exc), limit=800),
                payload={
                    "request_index": request.request_index,
                    "question_id": request.question_id,
                },
            )
            return
        account_cost(response, cost)
        observations.append(stored)
        if response.outcome == "invalid":
            extras = stored.extras
            assert extras.invalid_rule_code is not None
            invalid_samples.append(
                InvalidSample(
                    invalid_sample_id=f"inv-{request.request_index:06d}",
                    run_id=run_id,
                    observation_id=stored.observation.observation_id,
                    rule_code=extras.invalid_rule_code,
                    failure_category=extras.invalid_failure_category or "other",
                    reason=extras.invalid_reason or "invalid observation",
                    excluded_from_aggregates=True,
                    recorded_at=wall_start,
                )
            )
        failed = sum(
            1
            for item in observations
            if item.observation.outcome in ("failure", "timeout", "error", "invalid")
        )
        record_progress(
            db_path,
            run_id,
            stage="execute",
            message=(
                f"request {request.request_index} question={request.question_id} "
                f"outcome={response.outcome}"
            ),
            requests_completed=len(observations),
            requests_failed=failed,
            payload={
                "request_index": request.request_index,
                "question_id": request.question_id,
                "outcome": response.outcome,
            },
        )

    def record_timeout(request: AdapterRequest, wall_start: datetime) -> None:
        response = _failed_response(
            adapter=adapter,
            outcome="timeout",
            error_type="request_timeout",
            message=f"request exceeded timeout of {timeout_seconds} seconds",
        )
        record_response(response, request, wall_start)

    executor: ThreadPoolExecutor | None = None
    if fatal_error is None and stop_reason is None and measured_plan:
        worker_count = max(1, min(effective_concurrency, len(measured_plan)))
        executor = ThreadPoolExecutor(
            max_workers=worker_count, thread_name_prefix="stage7-runner"
        )
        try:
            while True:
                if fatal_error is None and stop_reason is None:
                    if interrupt_event is not None and interrupt_event.is_set():
                        stop_reason = "interrupted"
                    elif (
                        limits.max_duration_seconds is not None
                        and elapsed() > limits.max_duration_seconds
                    ):
                        stop_reason = "max_duration_reached"
                    elif (
                        limits.max_cost is not None and cost_spent >= limits.max_cost
                    ):
                        stop_reason = "max_cost_reached"
                # submit new work while allowed
                while (
                    fatal_error is None
                    and stop_reason not in abandon_reasons
                    and next_submit < len(measured_plan)
                    and len(pending) < worker_count
                ):
                    if interrupt_event is not None and interrupt_event.is_set():
                        stop_reason = "interrupted"
                        break
                    if (
                        limits.max_duration_seconds is not None
                        and elapsed() > limits.max_duration_seconds
                    ):
                        stop_reason = "max_duration_reached"
                        break
                    if (
                        limits.max_requests is not None
                        and total_adapter_calls >= limits.max_requests
                    ):
                        stop_reason = "max_requests_reached"
                        break
                    if limits.max_cost is not None and cost_spent >= limits.max_cost:
                        stop_reason = "max_cost_reached"
                        break
                    question, repeat_index, req_index = measured_plan[next_submit]
                    next_submit += 1
                    total_adapter_calls += 1
                    request = _make_request(
                        run_id=run_id,
                        candidate_id=candidate.candidate_id,
                        question=question,
                        repeat_index=repeat_index,
                        request_index=req_index,
                        random_seed=seed,
                        attempt="measured",
                    )
                    wall_start = _utcnow()
                    future = executor.submit(_call_adapter, adapter, request)
                    pending[future] = (request, time.monotonic(), wall_start)
                if not pending:
                    if next_submit < len(measured_plan) and fatal_error is None:
                        if stop_reason is None:
                            stop_reason = "max_requests_reached"
                    break
                if stop_reason in abandon_reasons and fatal_error is not None:
                    # fatal: abandon everything pending
                    for future in list(pending):
                        future.cancel()
                    pending.clear()
                    break
                if stop_reason in ("interrupted", "max_duration_reached"):
                    for future in list(pending):
                        future.cancel()
                    pending.clear()
                    break
                wait_timeout = 0.02 if (
                    limits.max_duration_seconds is not None
                    or timeout_seconds is not None
                    or interrupt_event is not None
                ) else None
                done, _ = wait(
                    list(pending), timeout=wait_timeout, return_when=FIRST_COMPLETED
                )
                for future in done:
                    entry = pending.pop(future, None)
                    if entry is None:
                        continue
                    request, _mono, wall_start = entry
                    status, payload = future.result()
                    if status == "fatal":
                        fatal_error = payload
                        stop_reason = "adapter_fatal"
                        append_event(
                            db_path,
                            run_id,
                            "error",
                            stage="execute",
                            message=redact_sensitive_text(str(payload), limit=800),
                            payload={
                                "code": getattr(payload, "code", "adapter_fatal"),
                                "request_index": request.request_index,
                            },
                        )
                        break
                    if status == "error":
                        exc = payload
                        code = getattr(exc, "code", "adapter_exception")
                        message = redact_sensitive_text(str(exc), limit=500)
                        append_event(
                            db_path,
                            run_id,
                            "error",
                            stage="execute",
                            message=message[:800],
                            payload={
                                "code": code,
                                "request_index": request.request_index,
                                "question_id": request.question_id,
                            },
                        )
                        response = _failed_response(
                            adapter=adapter,
                            outcome="error",
                            error_type=code,
                            message=message,
                        )
                    else:
                        response = payload
                    record_response(response, request, wall_start)
                    if fatal_error is not None:
                        break
                # enforce per-request timeout for still-pending requests
                if fatal_error is None:
                    now_mono = time.monotonic()
                    timed_out = [
                        (future, entry)
                        for future, entry in list(pending.items())
                        if now_mono - entry[1] > timeout_seconds
                    ]
                    for future, entry in timed_out:
                        pending.pop(future, None)
                        future.cancel()
                        record_timeout(entry[0], entry[2])
                        if fatal_error is not None:
                            break
        finally:
            if executor is not None:
                try:
                    executor.shutdown(wait=False, cancel_futures=True)
                except Exception:  # noqa: BLE001
                    pass

    # -- determine terminal status ------------------------------------------
    measured_done = len(observations)
    missing = len(measured_plan) - measured_done
    if fatal_error is not None:
        status = "failed"
        failure_stage = "execute" if measured_plan else "warmup"
        error_message = redact_sensitive_text(
            getattr(fatal_error, "message", None) or str(fatal_error), limit=1000
        )
        stop_reason = stop_reason or "adapter_fatal"
    elif missing > 0:
        status = "partial"
        failure_stage = None
        error_message = None
        stop_reason = stop_reason or "incomplete_measurement"
    else:
        status = "complete"
        failure_stage = None
        error_message = None
    limit_reasons: list[str] = []
    if stop_reason is not None and status != "complete":
        limit_reasons.append(stop_reason)
    if subset:
        limit_reasons.append("question_subset")
    if status == "complete" and limits.max_cost is not None and cost_unknown_requests:
        limit_reasons.append("cost_unknown_not_enforced")
    if missing > 0 and "incomplete_measurement" not in limit_reasons:
        limit_reasons.append("incomplete_measurement")

    failed_count = sum(
        1
        for item in observations
        if item.observation.outcome in ("failure", "timeout", "error", "invalid")
    )
    run_status_map = {
        "complete": "completed",
        "partial": "partial",
        "failed": "failed",
        "invalid": "invalid",
    }
    harness_status = "failed" if fatal_error is not None else "ok"
    aggregation: AggregationResult | None = None
    verdict: VerdictResult | None = None
    try:
        aggregation, verdict = _aggregate_and_judge(
            stored_items=observations,
            protocol=protocol,
            eval_set=eval_set,
            price_snapshot=price_snapshot,
            # A fast local run can finish within one clock tick; the aggregate
            # contract requires a finite positive measurement duration, so
            # never pass a zero/negative elapsed time.
            measurement_duration_seconds=max(elapsed(), 1e-6),
            run_status=run_status_map[status],
            environment_status=environment_status,
            harness_status=harness_status,
            expected_valid_requests=len(measured_plan),
            relevance_field=relevance_field,
            known_source_ids=known_source_ids,
        )
    except (BenchmarkContractError, ValueError) as exc:
        append_event(
            db_path,
            run_id,
            "error",
            stage="aggregate",
            message=redact_sensitive_text(str(exc), limit=800),
            payload={"code": getattr(exc, "code", "aggregation_error")},
        )
        verdict = None
        if status == "complete":
            status = "invalid"
        failure_stage = failure_stage or "aggregate"
        error_message = error_message or redact_sensitive_text(str(exc), limit=1000)
    outcome = _outcome_from_verdict(status, verdict)
    finished_at = _utcnow()
    metric_metadata: dict[str, Any] = {
        "simulated": simulated,
        "origin": origin.value,
        "adapter_id": adapter.adapter_id,
        "adapter_version": adapter.adapter_version,
        "runner_version": RUNNER_VERSION,
        "limits": limits.model_dump(mode="json"),
        "effective_concurrency": effective_concurrency,
        "effective_timeout_seconds": timeout_seconds,
        "stop_reason": stop_reason,
        "question_subset": subset,
        "selected_question_ids": [q.question_id for q in selected],
        "repeats": repeats,
        "usage_sources": dict(cost_sources),
        "cost_unknown_requests": cost_unknown_requests,
        "cost_spent_known": cost_spent if cost_known_any else None,
        "cost_limit": limits.max_cost,
        "source": "runner",
        "confidence": "none",
    }
    final_manifest = manifest.model_copy(update={"finished_at": finished_at})
    finalize_run(
        db_path,
        run_id,
        status=status,
        outcome=outcome,
        observations=observations,
        invalid_samples=invalid_samples,
        aggregate_result=aggregation,
        verdict=verdict,
        metric_metadata=metric_metadata,
        failure_stage=failure_stage,
        error_message=error_message,
        limit_reasons=limit_reasons,
        requests_completed=len(observations),
        requests_failed=failed_count,
        warmup_requests_completed=warmup_completed,
        finished_at=finished_at,
    )
    return RunExecutionResult(
        run_id=run_id,
        trace_id=trace_id,
        status=status,
        outcome=outcome,
        origin=origin.value,
        simulated=simulated,
        failure_stage=failure_stage,
        error_message=error_message,
        limit_reasons=tuple(limit_reasons),
        requests_planned=len(measured_plan),
        requests_completed=len(observations),
        requests_failed=failed_count,
        warmup_requests_completed=warmup_completed,
        observations=tuple(observations),
        invalid_samples=tuple(invalid_samples),
        aggregate_result=aggregation,
        verdict=verdict,
        manifest=final_manifest,
        metric_metadata=metric_metadata,
        cost_spent_known=cost_spent if cost_known_any else None,
    )


# ---------------------------------------------------------------------------
# Offline import of externally measured results
# ---------------------------------------------------------------------------
def import_external_benchmark_run(
    db_path: str | Path | Any,
    document: ExternalResultsDocument | Mapping[str, Any] | str | Path,
    *,
    protocol: BenchmarkProtocol,
    eval_set: EvalSet,
    run_id: str | None = None,
    price_snapshot: Any = None,
    known_source_ids: Sequence[str] | None = None,
    relevance_field: str = "document",
    environment_status: str = "available",
) -> RunExecutionResult:
    """Import an external measurement document offline (no network calls).

    The document is validated against the strict schema; ``origin=simulated``
    documents stay simulated and can never be promoted to real measurements.
    """
    if not isinstance(protocol, BenchmarkProtocol):
        protocol = BenchmarkProtocol.model_validate(protocol)
    if not isinstance(eval_set, EvalSet):
        eval_set = EvalSet.model_validate(eval_set)
    if isinstance(document, (str, Path)):
        loaded = load_external_results(document)
        raw_for_validation: Any = None
        doc = loaded
    elif isinstance(document, ExternalResultsDocument):
        doc = document
        raw_for_validation = None
    elif isinstance(document, Mapping):
        raw_for_validation = document
        doc = validate_external_results_document(document, source="<import>")
    else:
        raise BenchmarkImportError(
            "invalid_document",
            "document must be an ExternalResultsDocument, mapping or JSON path",
        )
    if raw_for_validation is None and isinstance(document, ExternalResultsDocument):
        # re-run marker checks on the model's dumped form
        validate_external_results_document(document.model_dump(mode="json"), source="<import>")
    validate_eval_set_against_protocol(eval_set, protocol)
    digest = eval_set_content_digest(eval_set)
    run_id = run_id or f"run-import-{uuid.uuid4().hex[:16]}"
    try:
        manifest = external_document_to_manifest(
            doc, protocol, run_id=run_id, eval_set_digest=digest
        )
    except BenchmarkContractError as exc:
        raise BenchmarkImportError(exc.code, exc.message, path=exc.path) from exc
    validate_run_manifest_against_protocol(manifest, protocol)
    effective_snapshot = price_snapshot or doc.price_snapshot
    create_run(
        db_path,
        manifest=manifest,
        protocol=protocol,
        eval_set=eval_set,
        price_snapshot=effective_snapshot,
        requests_planned=len(doc.observations),
    )
    transition_run(
        db_path,
        run_id,
        "running",
        warmup_requests_completed=0,
        requests_completed=0,
    )
    simulated = doc.simulated
    origin = MeasurementOrigin.SIMULATED if simulated else MeasurementOrigin.EXTERNAL_REAL
    try:
        observations, invalid_samples = external_document_to_observations(
            doc,
            protocol=protocol,
            run_id=run_id,
            price_snapshot=effective_snapshot,
        )
        append_event(
            db_path,
            run_id,
            "note",
            stage="import",
            message=(
                "imported external measurement document "
                f"origin={doc.origin} import_id={doc.import_id} simulated={simulated}"
            ),
            payload={
                "import_id": doc.import_id,
                "origin": doc.origin,
                "simulated": simulated,
                "observations": len(observations),
            },
        )
        failed_count = sum(
            1
            for item in observations
            if item.observation.outcome in ("failure", "timeout", "error", "invalid")
        )
        record_progress(
            db_path,
            run_id,
            stage="import",
            message=f"imported {len(observations)} observations",
            requests_completed=len(observations),
            requests_failed=failed_count,
            payload={"import_id": doc.import_id, "origin": doc.origin},
        )
        duration = max((doc.finished_at - doc.started_at).total_seconds(), 0.0)
        status = "complete"
        limit_reasons: list[str] = []
        # Coverage check: a document that does not cover every question/repeat
        # required by the protocol is explicitly partial, never complete.
        import_repeats = doc.repeats if doc.repeats is not None else protocol.statistics.repeats
        observed_keys = {
            (item.observation.question_id, item.observation.repeat_index)
            for item in observations
        }
        expected_keys = {
            (question.question_id, repeat_index)
            for question in eval_set.questions
            for repeat_index in range(1, import_repeats + 1)
        }
        if not expected_keys.issubset(observed_keys) or len(observations) < len(expected_keys):
            status = "partial"
            limit_reasons.append("incomplete_measurement")
        failure_stage = None
        error_message = None
        aggregation: AggregationResult | None = None
        verdict: VerdictResult | None = None
        try:
            aggregation, verdict = _aggregate_and_judge(
                stored_items=observations,
                protocol=protocol,
                eval_set=eval_set,
                price_snapshot=effective_snapshot,
                measurement_duration_seconds=max(duration, 1e-6),
                run_status="partial" if status == "partial" else "completed",
                environment_status=environment_status,
                harness_status="ok",
                expected_valid_requests=len(doc.observations),
                relevance_field=relevance_field,
                known_source_ids=known_source_ids,
            )
        except (BenchmarkContractError, ValueError) as exc:
            status = "invalid"
            failure_stage = "aggregate"
            error_message = redact_sensitive_text(str(exc), limit=1000)
            verdict = None
        outcome = _outcome_from_verdict(status, verdict)
        usage_sources = {"measured": 0, "estimated": 0, "unknown": 0}
        cost_unknown = 0
        cost_known_any = False
        cost_spent = 0.0
        for item in observations:
            src = item.extras.usage_source
            if src in usage_sources:
                usage_sources[src] += 1
            cost_value = item.observation.cost
            if cost_value is not None and cost_value.value is not None:
                cost_spent += cost_value.value
                cost_known_any = True
            else:
                cost_unknown += 1
        metric_metadata: dict[str, Any] = {
            "simulated": simulated,
            "origin": origin.value,
            "imported": True,
            "import_id": doc.import_id,
            "document_origin": doc.origin,
            "runner_version": RUNNER_VERSION,
            "source": "import",
            "usage_sources": usage_sources,
            "cost_unknown_requests": cost_unknown,
            "cost_spent_known": cost_spent if cost_known_any else None,
            "confidence": "none",
            "notes": [
                "imported offline; no network call was made",
                (
                    "SIMULATED import: not eligible for calibration"
                    if simulated
                    else "external_measured import"
                ),
            ],
        }
        if doc.notes:
            metric_metadata["document_notes"] = list(doc.notes)
        finalize_run(
            db_path,
            run_id,
            status=status,
            outcome=outcome,
            observations=observations,
            invalid_samples=invalid_samples,
            aggregate_result=aggregation,
            verdict=verdict,
            metric_metadata=metric_metadata,
            failure_stage=failure_stage,
            error_message=error_message,
            limit_reasons=limit_reasons,
            requests_completed=len(observations),
            requests_failed=failed_count,
            warmup_requests_completed=0,
            finished_at=doc.finished_at,
        )
    except (BenchmarkContractError, BenchmarkImportError, BenchmarkStoreError):
        raise
    return RunExecutionResult(
        run_id=run_id,
        trace_id=manifest.trace_id,
        status=status,
        outcome=outcome,
        origin=origin.value,
        simulated=simulated,
        failure_stage=failure_stage,
        error_message=error_message,
        requests_planned=len(doc.observations),
        requests_completed=len(observations),
        requests_failed=failed_count,
        warmup_requests_completed=0,
        observations=tuple(observations),
        invalid_samples=tuple(invalid_samples),
        aggregate_result=aggregation,
        verdict=verdict,
        manifest=manifest,
        metric_metadata=metric_metadata,
        limit_reasons=tuple(limit_reasons),
        cost_spent_known=cost_spent if cost_known_any else None,
        stored=True,
    )
