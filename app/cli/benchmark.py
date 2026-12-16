"""Stage-7 benchmark CLI: validate, execute local probes, import, query,
compare and calibrate.

Usage::

    python -m app.cli.benchmark validate-protocol --protocol <json>
    python -m app.cli.benchmark validate-eval-set --eval-set <json> [--protocol <json>]
    python -m app.cli.benchmark run --protocol <json> --eval-set <json> [options]
    python -m app.cli.benchmark import --protocol <json> --eval-set <json> --document <json> [options]
    python -m app.cli.benchmark query-run (--run-id <id> | --trace-id <id>) [--db-path <sqlite>]
    python -m app.cli.benchmark compare --run-id-a <id> --run-id-b <id> [--db-path <sqlite>]
    python -m app.cli.benchmark calibrate --mapping <json> --protocol <json> --run-id <id> \
        --baseline-report-id <id> --baseline-estimates <json> [options]

Safety model
------------
* **Zero network / zero paid calls by default.**  ``run`` always uses the local
  deterministic ``SimulatedAdapter`` unless ``--external`` is given.  The CLI
  never constructs a network transport: even the explicitly authorised
  ``--external`` path fails closed with ``adapter_not_configured`` before a run
  is created.  Real measurements are imported from a file via ``import``
  (which performs no network calls either).
* **Hard limits.**  ``run`` always passes request, concurrency, duration
  (60 s default), per-request timeout and optional cost limits to the runner.
  Going above the safe defaults (25 requests, concurrency 2, 60 s duration)
  requires ``--allow-high-load``, which additionally requires an explicit
  ``--max-cost`` (and therefore a price snapshot).  Absolute hard ceilings are
  200 requests, concurrency 8 and 600 s duration.
* **Simulated results never become real.**  Every output carries ``origin``
  and ``simulated``; simulated runs are stored as simulated and calibration
  refuses them.

Output is machine-readable JSON on stdout; failures print a JSON object
``{"error": {"code", "message", ...}}`` on stderr (stdout stays empty) with
messages redacted so answer bodies/secrets are never echoed.

Exit codes match ``app.cli.recompute``: ``0`` success / verdict pass /
comparable / calibration applied; ``1`` verdict not pass, run partial, runs not
comparable, or calibration needs a new test; ``2`` usage, validation, run,
import or structural error.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

from pydantic import BaseModel, ValidationError

from app.core.config import load_settings
from app.services.benchmark_adapters import (
    AdapterBoundaryError,
    BenchmarkImportError,
    ExternalAuthorization,
    ExternalRealAdapter,
    SimulatedAdapter,
    redact_sensitive_text,
)
from app.services.benchmark_calibration import CalibrationError, apply_calibration
from app.services.benchmark_contracts import (
    BenchmarkContractError,
    eval_set_content_digest,
    load_eval_set,
    load_metric_mapping,
    load_protocol,
    validate_eval_set_against_protocol,
    validate_protocol_document,
)
from app.services.benchmark_metrics import PriceSnapshot, check_comparability
from app.services.benchmark_runner import (
    ExecutionLimits,
    RunExecutionResult,
    RunnerError,
    import_external_benchmark_run,
    run_benchmark,
)
from app.services.benchmark_store import (
    get_aggregate,
    get_invalid_samples,
    get_observations,
    get_run,
    list_run_events,
    list_runs_by_trace,
)

__all__ = ["main", "build_parser"]

EXIT_OK = 0
EXIT_NOT_PASSED = 1
EXIT_ERROR = 2

# Safe defaults for local probes; going above them needs --allow-high-load.
SAFE_MAX_REQUESTS = 25
SAFE_MAX_CONCURRENCY = 2
DEFAULT_MAX_DURATION_SECONDS = 60.0
# Absolute ceilings that even --allow-high-load cannot exceed.
HARD_MAX_REQUESTS = 200
HARD_MAX_CONCURRENCY = 8
HARD_MAX_DURATION_SECONDS = 600.0

MAX_JSON_FILE_BYTES = 5 * 1024 * 1024
MAX_JSON_DEPTH = 32
MAX_ISSUES = 10

_BIG_SNAPSHOT_KEYS = (
    "protocol_snapshot",
    "eval_set_snapshot",
    "candidate_snapshot",
    "catalog_snapshot",
)


class _CliError(Exception):
    """Machine-readable CLI failure mapped to exit code 2."""

    def __init__(self, code: str, message: str, **context: Any) -> None:
        self.code = code
        self.message = message
        self.context = context
        super().__init__(f"{code}: {message}")


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------
def _jsonify(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _jsonify(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonify(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_jsonify(item) for item in value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    return value


def _json_text(payload: Any) -> str:
    return json.dumps(
        _jsonify(payload), ensure_ascii=False, sort_keys=True, allow_nan=False
    )


def _one_line(text: str, limit: int = 500) -> str:
    collapsed = " ".join(str(text).split())
    return collapsed[:limit]


def _redact(text: Any, limit: int = 500) -> str:
    return _one_line(redact_sensitive_text(str(text), limit=limit), limit=limit)


def _error_payload(
    code: str,
    message: str,
    *,
    issues: Sequence[Any] = (),
    context: Mapping[str, Any] | None = None,
) -> str:
    error: dict[str, Any] = {"code": code, "message": _redact(message)}
    for key in (
        "command",
        "run_id",
        "run_id_a",
        "run_id_b",
        "trace_id",
        "report_id",
        "version_id",
        "path",
    ):
        value = (context or {}).get(key)
        if isinstance(value, str) and value:
            error[key] = _redact(value, limit=200)
    cleaned_issues = [_redact(issue, limit=300) for issue in list(issues)[:MAX_ISSUES]]
    if cleaned_issues:
        error["issues"] = cleaned_issues
    return json.dumps({"error": error}, ensure_ascii=False, sort_keys=True)


def _format_validation_issues(exc: ValidationError) -> list[str]:
    formatted: list[str] = []
    for item in exc.errors()[:MAX_ISSUES]:
        location = ".".join(str(part) for part in item.get("loc", ())) or "<root>"
        formatted.append(f"{location}: {item.get('msg', 'invalid value')}")
    return formatted


# ---------------------------------------------------------------------------
# Strict JSON file helpers (finite numbers, no duplicate keys, bounded)
# ---------------------------------------------------------------------------
def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant {value!r} is not allowed")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _check_depth(value: Any, *, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ValueError("JSON nesting depth limit exceeded")
    if isinstance(value, Mapping):
        for item in value.values():
            _check_depth(item, depth=depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_depth(item, depth=depth + 1)


def _load_json_file(path_value: str, *, label: str) -> Any:
    path = Path(path_value).expanduser()
    if not path.exists():
        raise _CliError("file_not_found", f"{label} file does not exist")
    if not path.is_file():
        raise _CliError("not_a_file", f"{label} path is not a regular file")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise _CliError("io_error", f"cannot stat {label} file: {exc}") from exc
    if size > MAX_JSON_FILE_BYTES:
        raise _CliError("file_too_large", f"{label} file exceeds the size limit")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise _CliError("invalid_encoding", f"{label} file is not valid UTF-8") from exc
    except OSError as exc:
        raise _CliError("io_error", f"cannot read {label} file: {exc}") from exc
    try:
        data = json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
        _check_depth(data)
    except ValueError as exc:
        raise _CliError("invalid_json", f"{label} file is not valid strict JSON") from exc
    return data


def _load_json_object(value: str, *, label: str) -> dict[str, Any]:
    """Accept an inline JSON object string or a path to a JSON object file."""
    text = value.strip()
    if text.startswith("{"):
        try:
            data = json.loads(
                text,
                parse_constant=_reject_constant,
                object_pairs_hook=_reject_duplicate_keys,
            )
            _check_depth(data)
        except ValueError as exc:
            raise _CliError("invalid_json", f"{label} is not valid strict JSON") from exc
    else:
        data = _load_json_file(text, label=label)
    if not isinstance(data, Mapping):
        raise _CliError("invalid_json", f"{label} must be a JSON object")
    return dict(data)


def _load_price_snapshot(path_value: str) -> PriceSnapshot:
    data = _load_json_file(path_value, label="price snapshot")
    if not isinstance(data, Mapping):
        raise _CliError(
            "invalid_price_snapshot", "price snapshot must be a JSON object"
        )
    try:
        return PriceSnapshot.model_validate(dict(data))
    except ValidationError as exc:
        raise _CliError(
            "invalid_price_snapshot",
            "price snapshot failed contract validation",
            issues=_format_validation_issues(exc),
        ) from exc


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _resolve_db_path(value: str | None) -> Path:
    if value is None:
        return load_settings().db_path
    if not value.strip():
        raise _CliError("invalid_arguments", "db_path must not be empty")
    return Path(value).expanduser().resolve()


def _optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    if not value.strip():
        raise _CliError("invalid_arguments", "identifier arguments must not be empty")
    return value.strip()


def _positive_finite(value: float, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise _CliError("invalid_limits", f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise _CliError("invalid_limits", f"{name} must be a finite positive number")
    return number


def _positive_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _CliError("invalid_limits", f"{name} must be an integer >= 1")
    return value


def _run_exit_code(result: RunExecutionResult) -> int:
    if result.status in ("failed", "invalid"):
        return EXIT_ERROR
    if result.status != "complete":
        return EXIT_NOT_PASSED
    if "question_subset" in result.limit_reasons:
        # A subset run measured only part of the eval set: never reported as
        # a full pass.
        return EXIT_NOT_PASSED
    if result.verdict is None:
        return EXIT_NOT_PASSED
    return EXIT_OK if result.verdict.outcome == "pass" else EXIT_NOT_PASSED


def _run_payload(result: RunExecutionResult) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "run_id": result.run_id,
        "trace_id": result.trace_id,
        "status": result.status,
        "outcome": result.outcome,
        "origin": result.origin,
        "simulated": result.simulated,
        "failure_stage": result.failure_stage,
        "error_message": result.error_message,
        "limit_reasons": list(result.limit_reasons),
        "requests_planned": result.requests_planned,
        "requests_completed": result.requests_completed,
        "requests_failed": result.requests_failed,
        "warmup_requests_completed": result.warmup_requests_completed,
        "observations_recorded": len(result.observations),
        "invalid_samples": list(result.invalid_samples),
        "verdict": result.verdict,
        "aggregate_result": result.aggregate_result,
        "metric_metadata": result.metric_metadata,
        "cost_spent_known": result.cost_spent_known,
        "stored": result.stored,
    }
    if result.simulated:
        payload["simulated_notice"] = (
            "Simulated results are for framework verification only and are "
            "never eligible for formal calibration."
        )
    return payload


def _select_question_ids(
    values: Sequence[str] | None, eval_set: Any
) -> list[str] | None:
    if not values:
        return None
    known = {question.question_id for question in eval_set.questions}
    selected: list[str] = []
    for raw in values:
        qid = str(raw).strip()
        if not qid:
            raise _CliError("invalid_arguments", "question_id must not be empty")
        if qid not in known:
            raise _CliError(
                "unknown_question", f"question {qid!r} is not in the eval set"
            )
        if qid not in selected:
            selected.append(qid)
    return selected


def _build_adapter(args: argparse.Namespace) -> Any:
    if not args.external:
        return SimulatedAdapter(seed=args.seed)
    if not args.authorize_external:
        raise _CliError(
            "external_requires_authorization",
            "external mode is disabled by default; pass --authorize-external "
            "together with --authorized-by, --authorization-ref and --allow-network, "
            "or import measured results with the 'import' command",
        )
    if not (
        args.authorized_by and args.authorized_by.strip()
        and args.authorization_ref and args.authorization_ref.strip()
        and args.allow_network
    ):
        raise _CliError(
            "external_authorization_incomplete",
            "external mode requires --authorized-by, --authorization-ref and --allow-network",
        )
    try:
        authorization = ExternalAuthorization(
            enabled=True,
            authorized_by=args.authorized_by.strip(),
            authorization_ref=args.authorization_ref.strip(),
            allow_network=True,
        )
    except ValidationError as exc:
        raise _CliError(
            "external_authorization_invalid",
            "external authorization failed contract validation",
            issues=_format_validation_issues(exc),
        ) from exc
    # The offline CLI never configures a network transport.  Even with an
    # explicit authorisation the adapter fails closed in preflight, before
    # any run is created or any request is sent.
    return ExternalRealAdapter(authorization=authorization, transport=None)


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------
def _cmd_validate_protocol(args: argparse.Namespace) -> int:
    protocol = load_protocol(args.protocol)
    payload = {
        "valid": True,
        "kind": "protocol",
        "protocol_id": protocol.protocol_id,
        "protocol_version": protocol.protocol_version,
        "schema_version": protocol.schema_version,
        "candidate_ids": [c.candidate_id for c in protocol.candidates],
        "eval_set_id": protocol.dataset.eval_set_id,
        "eval_set_version": protocol.dataset.eval_set_version,
        "concurrency": protocol.load.concurrency,
        "warmup_requests": protocol.load.warmup_requests,
        "repeats": protocol.statistics.repeats,
        "pass_rule_count": len(protocol.thresholds.pass_criteria),
    }
    print(_json_text(payload))
    return EXIT_OK


def _cmd_validate_eval_set(args: argparse.Namespace) -> int:
    eval_set = load_eval_set(args.eval_set)
    payload: dict[str, Any] = {
        "valid": True,
        "kind": "eval_set",
        "eval_set_id": eval_set.eval_set_id,
        "eval_set_version": eval_set.eval_set_version,
        "schema_version": eval_set.schema_version,
        "question_count": len(eval_set.questions),
        "content_digest": eval_set_content_digest(eval_set),
    }
    if args.protocol:
        protocol = load_protocol(args.protocol)
        validate_eval_set_against_protocol(eval_set, protocol)
        payload["protocol_checked"] = True
        payload["protocol_id"] = protocol.protocol_id
        payload["protocol_version"] = protocol.protocol_version
    else:
        payload["protocol_checked"] = False
    print(_json_text(payload))
    return EXIT_OK


def _cmd_run(args: argparse.Namespace) -> int:
    protocol = load_protocol(args.protocol)
    eval_set = load_eval_set(args.eval_set)
    price_snapshot = (
        _load_price_snapshot(args.price_snapshot) if args.price_snapshot else None
    )
    selected_ids = _select_question_ids(args.question_id, eval_set)
    question_count = (
        len(selected_ids) if selected_ids is not None else len(eval_set.questions)
    )
    planned_measured = question_count * protocol.statistics.repeats
    warmup = protocol.load.warmup_requests

    if args.max_requests is not None:
        max_requests = _positive_int(args.max_requests, "max_requests")
    else:
        max_requests = planned_measured + warmup
    if args.max_concurrency is not None:
        requested_concurrency = _positive_int(args.max_concurrency, "max_concurrency")
    else:
        requested_concurrency = protocol.load.concurrency
    effective_concurrency = min(protocol.load.concurrency, requested_concurrency)
    if args.max_duration_seconds is not None:
        duration = _positive_finite(args.max_duration_seconds, "max_duration_seconds")
    else:
        duration = DEFAULT_MAX_DURATION_SECONDS
    max_cost = (
        _positive_finite(args.max_cost, "max_cost") if args.max_cost is not None else None
    )
    timeout_seconds = (
        _positive_finite(args.timeout_seconds, "timeout_seconds")
        if args.timeout_seconds is not None
        else None
    )

    high_load = (
        max_requests > SAFE_MAX_REQUESTS
        or effective_concurrency > SAFE_MAX_CONCURRENCY
        or duration > DEFAULT_MAX_DURATION_SECONDS
    )
    if high_load and not args.allow_high_load:
        raise _CliError(
            "high_load_requires_flag",
            "requested limits exceed the safe defaults "
            f"(requests<={SAFE_MAX_REQUESTS}, concurrency<={SAFE_MAX_CONCURRENCY}, "
            f"duration<={DEFAULT_MAX_DURATION_SECONDS:g}s); lower the limits, "
            "select fewer questions with --question-id, or pass --allow-high-load "
            "with an explicit --max-cost",
        )
    if (
        max_requests > HARD_MAX_REQUESTS
        or effective_concurrency > HARD_MAX_CONCURRENCY
        or duration > HARD_MAX_DURATION_SECONDS
    ):
        raise _CliError(
            "limit_exceeds_hard_cap",
            "requested limits exceed the CLI hard ceilings "
            f"(requests<={HARD_MAX_REQUESTS}, concurrency<={HARD_MAX_CONCURRENCY}, "
            f"duration<={HARD_MAX_DURATION_SECONDS:g}s)",
        )
    if high_load and max_cost is None:
        raise _CliError(
            "max_cost_required_for_high_load",
            "--allow-high-load requires an explicit --max-cost",
        )
    if max_cost is not None and price_snapshot is None:
        raise _CliError(
            "price_snapshot_required_for_cost_limit",
            "--max-cost requires --price-snapshot so the cost cap can be enforced",
        )

    adapter = _build_adapter(args)
    db_path = _resolve_db_path(args.db_path)
    limits = ExecutionLimits(
        max_requests=max_requests,
        max_concurrency=effective_concurrency,
        max_duration_seconds=duration,
        max_cost=max_cost,
        timeout_seconds=timeout_seconds,
    )
    result = run_benchmark(
        db_path=db_path,
        adapter=adapter,
        protocol=protocol,
        eval_set=eval_set,
        run_id=_optional_str(args.run_id),
        trace_id=_optional_str(args.trace_id),
        candidate_id=_optional_str(args.candidate_id),
        limits=limits,
        price_snapshot=price_snapshot,
        question_ids=selected_ids,
        known_source_ids=list(args.known_source_id) if args.known_source_id else None,
        relevance_field=args.relevance_field,
    )
    print(_json_text(_run_payload(result)))
    return _run_exit_code(result)


def _cmd_import(args: argparse.Namespace) -> int:
    protocol = load_protocol(args.protocol)
    eval_set = load_eval_set(args.eval_set)
    price_snapshot = (
        _load_price_snapshot(args.price_snapshot) if args.price_snapshot else None
    )
    db_path = _resolve_db_path(args.db_path)
    document_path = Path(args.document).expanduser()
    result = import_external_benchmark_run(
        db_path,
        document_path,
        protocol=protocol,
        eval_set=eval_set,
        run_id=_optional_str(args.run_id),
        price_snapshot=price_snapshot,
        known_source_ids=list(args.known_source_id) if args.known_source_id else None,
        relevance_field=args.relevance_field,
    )
    print(_json_text(_run_payload(result)))
    return _run_exit_code(result)


def _run_identity(run: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: run.get(key)
        for key in (
            "run_id",
            "trace_id",
            "status",
            "outcome",
            "origin",
            "simulated",
            "failure_stage",
            "error_message",
            "limit_reasons",
            "protocol_id",
            "protocol_version",
            "eval_set_id",
            "eval_set_version",
            "candidate_id",
            "probe_name",
            "probe_version",
            "executor",
            "started_at",
            "finished_at",
            "requests_planned",
            "requests_completed",
            "requests_failed",
            "warmup_requests_completed",
        )
    }


def _cmd_query_run(args: argparse.Namespace) -> int:
    db_path = _resolve_db_path(args.db_path)
    if args.run_id is not None:
        run_id = _optional_str(args.run_id)
        run = get_run(db_path, run_id)
        if run is None:
            raise _CliError(
                "run_not_found", f"benchmark run not found: {run_id!r}", run_id=run_id
            )
        aggregate = get_aggregate(db_path, run_id)
        observations = get_observations(db_path, run_id)
        invalid_samples = get_invalid_samples(db_path, run_id)
        outcome_counts: dict[str, int] = {}
        for stored in observations:
            key = stored.observation.outcome
            outcome_counts[key] = outcome_counts.get(key, 0) + 1
        payload = {
            "run": {**_run_identity(run), "manifest": run.get("manifest")},
            "snapshots_present": {
                key: run.get(key) is not None for key in _BIG_SNAPSHOT_KEYS
            },
            "environment": run.get("environment"),
            "source_versions": run.get("source_versions"),
            "price_snapshot": run.get("price_snapshot"),
            "aggregate": aggregate,
            "verdict": aggregate.get("verdict") if aggregate else None,
            "observations": {
                "count": len(observations),
                "outcome_counts": outcome_counts,
                "simulated": bool(run.get("simulated")),
                "all_observations_simulated": bool(
                    observations
                    and all(item.extras.simulated for item in observations)
                ),
            },
            "invalid_samples": list(invalid_samples),
            "events": list_run_events(db_path, run_id),
        }
        print(_json_text(payload))
        return EXIT_OK

    trace_id = _optional_str(args.trace_id)
    runs = list_runs_by_trace(db_path, trace_id)
    if not runs:
        raise _CliError(
            "run_not_found",
            f"no benchmark run found for trace {trace_id!r}",
            trace_id=trace_id,
        )
    summaries: list[dict[str, Any]] = []
    for run in runs:
        aggregate = get_aggregate(db_path, run["run_id"])
        summaries.append(
            {
                **_run_identity(run),
                "verdict": aggregate.get("verdict") if aggregate else None,
            }
        )
    payload = {
        "trace_id": trace_id,
        "run_count": len(summaries),
        "runs": summaries,
    }
    print(_json_text(payload))
    return EXIT_OK


def _run_summary(db_path: Path, run: Mapping[str, Any]) -> dict[str, Any]:
    aggregate = get_aggregate(db_path, run["run_id"])
    return {
        **_run_identity(run),
        "verdict": aggregate.get("verdict") if aggregate else None,
        "aggregate": aggregate.get("aggregate") if aggregate else None,
        "aggregate_sha256": aggregate.get("aggregate_sha256") if aggregate else None,
    }


def _protocol_from_run(run: Mapping[str, Any], *, run_id: str) -> Any:
    snapshot = run.get("protocol_snapshot")
    if not isinstance(snapshot, Mapping):
        raise _CliError(
            "snapshot_missing",
            "saved protocol snapshot is missing for the run",
            run_id=run_id,
        )
    try:
        return validate_protocol_document(dict(snapshot), source=f"run:{run_id}")
    except BenchmarkContractError as exc:
        raise BenchmarkContractError(
            "snapshot_invalid",
            f"saved protocol snapshot failed validation: {exc.message}",
            issues=exc.issues,
        ) from exc


def _cmd_compare(args: argparse.Namespace) -> int:
    db_path = _resolve_db_path(args.db_path)
    run_id_a = _optional_str(args.run_id_a)
    run_id_b = _optional_str(args.run_id_b)
    run_a = get_run(db_path, run_id_a)
    if run_a is None:
        raise _CliError(
            "run_not_found",
            f"benchmark run not found: {run_id_a!r}",
            run_id=run_id_a,
        )
    run_b = get_run(db_path, run_id_b)
    if run_b is None:
        raise _CliError(
            "run_not_found",
            f"benchmark run not found: {run_id_b!r}",
            run_id=run_id_b,
        )
    protocol_a = _protocol_from_run(run_a, run_id=run_id_a)
    protocol_b = _protocol_from_run(run_b, run_id=run_id_b)
    protocol_result = check_comparability(protocol_a, protocol_b)
    reasons: list[dict[str, Any]] = [
        {
            "code": reason.code,
            "message": reason.message,
            "field": reason.field,
        }
        for reason in protocol_result.reasons
    ]

    def add(code: str, field: str, message: str) -> None:
        reasons.append({"code": code, "message": message, "field": field})

    manifest_a = run_a.get("manifest") or {}
    manifest_b = run_b.get("manifest") or {}
    digest_a = manifest_a.get("eval_set_content_digest")
    digest_b = manifest_b.get("eval_set_content_digest")
    if digest_a != digest_b:
        add(
            "eval_set_content_mismatch",
            "eval_set_content_digest",
            "the two runs were measured against different eval set content digests",
        )
    if run_a.get("origin") != run_b.get("origin"):
        add(
            "origin_mismatch",
            "origin",
            f"the two runs have different origins "
            f"({run_a.get('origin')!r} vs {run_b.get('origin')!r}); simulated and "
            "real measurements are never comparable",
        )
    for side, run in (("left", run_a), ("right", run_b)):
        if run.get("status") != "complete":
            add(
                "run_not_complete",
                f"{side}.status",
                f"the {side} run status is {run.get('status')!r}, not 'complete'",
            )
        elif "question_subset" in (run.get("limit_reasons") or []):
            add(
                "run_question_subset",
                f"{side}.limit_reasons",
                f"the {side} run measured only a subset of the eval set "
                "(question_subset)",
            )
    aggregates = {}
    for side, run in (("left", run_a), ("right", run_b)):
        aggregate = get_aggregate(db_path, run["run_id"])
        aggregates[side] = aggregate
        if aggregate is None or aggregate.get("aggregate") is None:
            add(
                "aggregate_missing",
                f"{side}.aggregate",
                f"the {side} run has no stored aggregate",
            )

    comparable = not reasons
    payload = {
        "comparable": comparable,
        "reasons": reasons,
        "identity": {
            "same_protocol": (
                run_a.get("protocol_id") == run_b.get("protocol_id")
                and run_a.get("protocol_version") == run_b.get("protocol_version")
            ),
            "same_eval_set": (
                run_a.get("eval_set_id") == run_b.get("eval_set_id")
                and run_a.get("eval_set_version") == run_b.get("eval_set_version")
                and digest_a == digest_b
            ),
            "same_candidate": run_a.get("candidate_id") == run_b.get("candidate_id"),
            "same_origin": run_a.get("origin") == run_b.get("origin"),
            "same_status": run_a.get("status") == run_b.get("status"),
        },
        "left": _run_summary(db_path, run_a),
        "right": _run_summary(db_path, run_b),
    }
    print(_json_text(payload))
    return EXIT_OK if comparable else EXIT_NOT_PASSED


def _cmd_calibrate(args: argparse.Namespace) -> int:
    mapping = load_metric_mapping(args.mapping)
    protocol = load_protocol(args.protocol)
    eval_set = load_eval_set(args.eval_set) if args.eval_set else None
    estimates = _load_json_file(args.baseline_estimates, label="baseline estimates")
    if not isinstance(estimates, Mapping):
        raise _CliError(
            "invalid_baseline_estimates",
            "baseline estimates must be a JSON object",
        )
    score_targets = (
        _load_json_object(args.score_targets, label="score targets")
        if args.score_targets
        else None
    )
    db_path = _resolve_db_path(args.db_path)
    outcome = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id=_optional_str(args.run_id),
        baseline_report_id=_optional_str(args.baseline_report_id),
        baseline_estimates=dict(estimates),
        eval_set=eval_set,
        target_template_id=_optional_str(args.target_template_id),
        score_targets=score_targets,
        created_at=_optional_str(args.created_at),
        require_finished_after=_optional_str(args.require_finished_after),
        version_id=_optional_str(args.version_id),
    )
    print(_json_text(outcome))
    return EXIT_OK if outcome.status == "calibrated" else EXIT_NOT_PASSED


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
def _add_db_path(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--db-path",
        default=None,
        help=(
            "SQLite database path. Defaults to RAG_PLANNER_DB_PATH / the "
            "configured default database."
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.benchmark",
        description=(
            "Stage-7 benchmark CLI: validate protocols/eval sets, run bounded "
            "local simulated probes, import externally measured results, query "
            "runs, compare runs and apply qualified calibration."
        ),
        epilog=(
            "Exit codes: 0 success / verdict pass / comparable / calibrated; "
            "1 verdict not pass, partial run, not comparable or calibration "
            "needs a new test; 2 usage, validation, run, import or structural "
            "error. Default behaviour performs zero network and zero paid "
            "calls."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_protocol = subparsers.add_parser(
        "validate-protocol", help="Validate a BenchmarkProtocol JSON file."
    )
    validate_protocol.add_argument("--protocol", required=True)
    validate_protocol.set_defaults(handler=_cmd_validate_protocol)

    validate_eval_set = subparsers.add_parser(
        "validate-eval-set",
        help="Validate an EvalSet JSON file (optionally against a protocol).",
    )
    validate_eval_set.add_argument("--eval-set", required=True)
    validate_eval_set.add_argument("--protocol", default=None)
    validate_eval_set.set_defaults(handler=_cmd_validate_eval_set)

    run = subparsers.add_parser(
        "run",
        help=(
            "Run a bounded probe against the local simulated adapter (default) "
            "or the disabled external adapter."
        ),
    )
    run.add_argument("--protocol", required=True)
    run.add_argument("--eval-set", required=True)
    _add_db_path(run)
    run.add_argument("--run-id", default=None)
    run.add_argument("--trace-id", default=None)
    run.add_argument("--candidate-id", default=None)
    run.add_argument(
        "--question-id",
        action="append",
        default=None,
        help="Run only this question (repeatable). A subset makes the run partial.",
    )
    run.add_argument("--seed", type=int, default=0)
    run.add_argument(
        "--known-source-id",
        action="append",
        default=None,
        help="Known source id used for citation existence checks (repeatable).",
    )
    run.add_argument(
        "--relevance-field",
        choices=("document", "segment"),
        default="document",
    )
    run.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help=(
            "Hard cap on total adapter requests including warmup. Defaults to "
            f"the planned requests; above {SAFE_MAX_REQUESTS} needs --allow-high-load."
        ),
    )
    run.add_argument(
        "--max-concurrency",
        type=int,
        default=None,
        help=(
            "Hard concurrency cap (never above the protocol concurrency). "
            f"Above {SAFE_MAX_CONCURRENCY} needs --allow-high-load."
        ),
    )
    run.add_argument(
        "--max-duration-seconds",
        type=float,
        default=None,
        help=(
            "Hard wall-clock cap. Defaults to "
            f"{DEFAULT_MAX_DURATION_SECONDS:g}s; longer needs --allow-high-load."
        ),
    )
    run.add_argument(
        "--max-cost",
        type=float,
        default=None,
        help="Hard cost cap (needs --price-snapshot). Mandatory with --allow-high-load.",
    )
    run.add_argument("--timeout-seconds", type=float, default=None)
    run.add_argument(
        "--price-snapshot",
        default=None,
        help="PriceSnapshot JSON file used for cost computation.",
    )
    run.add_argument(
        "--allow-high-load",
        action="store_true",
        help="Explicitly allow limits above the safe defaults (requires --max-cost).",
    )
    run.add_argument(
        "--external",
        action="store_true",
        help="Select the external real adapter (disabled by default; fails closed).",
    )
    run.add_argument(
        "--authorize-external",
        action="store_true",
        help="Explicitly authorise the external real adapter for this invocation.",
    )
    run.add_argument("--authorized-by", default=None)
    run.add_argument("--authorization-ref", default=None)
    run.add_argument("--allow-network", action="store_true")
    run.set_defaults(handler=_cmd_run)

    import_parser = subparsers.add_parser(
        "import",
        help="Import an externally measured results document (no network calls).",
    )
    import_parser.add_argument("--protocol", required=True)
    import_parser.add_argument("--eval-set", required=True)
    import_parser.add_argument("--document", required=True)
    _add_db_path(import_parser)
    import_parser.add_argument("--run-id", default=None)
    import_parser.add_argument("--price-snapshot", default=None)
    import_parser.add_argument(
        "--known-source-id", action="append", default=None
    )
    import_parser.add_argument(
        "--relevance-field", choices=("document", "segment"), default="document"
    )
    import_parser.set_defaults(handler=_cmd_import)

    query = subparsers.add_parser(
        "query-run", help="Query a run by run_id or trace_id."
    )
    selector = query.add_mutually_exclusive_group(required=True)
    selector.add_argument("--run-id", default=None)
    selector.add_argument("--trace-id", default=None)
    _add_db_path(query)
    query.set_defaults(handler=_cmd_query_run)

    compare = subparsers.add_parser(
        "compare", help="Check whether two runs are comparable."
    )
    compare.add_argument("--run-id-a", required=True)
    compare.add_argument("--run-id-b", required=True)
    _add_db_path(compare)
    compare.set_defaults(handler=_cmd_compare)

    calibrate = subparsers.add_parser(
        "calibrate",
        help=(
            "Apply a qualified real measurement run as a new calibration "
            "version and recompute the recommendation/report."
        ),
    )
    calibrate.add_argument("--mapping", required=True)
    calibrate.add_argument("--protocol", required=True)
    calibrate.add_argument("--run-id", required=True)
    calibrate.add_argument("--baseline-report-id", required=True)
    calibrate.add_argument("--baseline-estimates", required=True)
    calibrate.add_argument("--eval-set", default=None)
    calibrate.add_argument("--target-template-id", default=None)
    calibrate.add_argument(
        "--score-targets",
        default=None,
        help="Inline JSON object or path to a JSON object of score targets.",
    )
    calibrate.add_argument("--created-at", default=None)
    calibrate.add_argument("--require-finished-after", default=None)
    calibrate.add_argument("--version-id", default=None)
    _add_db_path(calibrate)
    calibrate.set_defaults(handler=_cmd_calibrate)

    return parser


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse already printed usage
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR

    handler = getattr(args, "handler", None)
    if handler is None:
        print(
            _error_payload(
                "invalid_arguments",
                "a subcommand is required",
                context={"command": getattr(args, "command", None)},
            ),
            file=sys.stderr,
        )
        return EXIT_ERROR

    context = {
        "command": args.command,
        "run_id": getattr(args, "run_id", None),
        "trace_id": getattr(args, "trace_id", None),
        "run_id_a": getattr(args, "run_id_a", None),
        "run_id_b": getattr(args, "run_id_b", None),
        "report_id": getattr(args, "baseline_report_id", None),
        "version_id": getattr(args, "version_id", None),
    }
    try:
        return handler(args)
    except _CliError as exc:
        merged = {**context, **exc.context}
        issues = merged.pop("issues", ())
        print(
            _error_payload(
                exc.code, exc.message, issues=issues, context=merged
            ),
            file=sys.stderr,
        )
        return EXIT_ERROR
    except BenchmarkImportError as exc:
        print(
            _error_payload(
                exc.code, exc.message, issues=exc.issues, context=context
            ),
            file=sys.stderr,
        )
        return EXIT_ERROR
    except BenchmarkContractError as exc:
        error_context = dict(context)
        if exc.path:
            error_context["path"] = exc.path
        print(
            _error_payload(
                exc.code, exc.message, issues=exc.issues, context=error_context
            ),
            file=sys.stderr,
        )
        return EXIT_ERROR
    except AdapterBoundaryError as exc:
        print(
            _error_payload(exc.code, exc.message, context=context), file=sys.stderr
        )
        return EXIT_ERROR
    except RunnerError as exc:
        print(
            _error_payload(exc.code, exc.message, context=context), file=sys.stderr
        )
        return EXIT_ERROR
    except CalibrationError as exc:
        print(
            _error_payload(exc.code, exc.message, context=context), file=sys.stderr
        )
        return EXIT_ERROR
    except ValidationError as exc:
        print(
            _error_payload(
                "validation_failed",
                "input failed contract validation",
                issues=_format_validation_issues(exc),
                context=context,
            ),
            file=sys.stderr,
        )
        return EXIT_ERROR
    except sqlite3.Error as exc:
        print(
            _error_payload(
                "storage_error", f"database error: {exc}", context=context
            ),
            file=sys.stderr,
        )
        return EXIT_ERROR
    except OSError as exc:
        print(
            _error_payload("io_error", f"I/O error: {exc}", context=context),
            file=sys.stderr,
        )
        return EXIT_ERROR
    except ValueError as exc:
        print(
            _error_payload("invalid_input", str(exc), context=context),
            file=sys.stderr,
        )
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
