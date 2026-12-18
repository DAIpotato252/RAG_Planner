"""Durable, non-overwritable persistence for stage-7 benchmark runs.

Design:
- ``benchmark_runs`` holds run metadata and immutable input snapshots
  (protocol / eval set / candidate / catalog / price / environment).
  Rows move forward through ``queued -> running -> complete|partial|failed|invalid``;
  once a run reaches a terminal status it is immutable at the SQLite level
  (trigger), and rows can never be deleted.
- Raw observations live in their own append-only table.  Each observation is
  write-once; re-running the same protocol/candidate creates a new run id.
- Aggregates / verdicts live in a separate write-once table.  There is no
  "update aggregate" path: a new measurement must produce a new run.
- Invalid samples have their own table (retained with rule code and reason).
- Progress and error events are append-only rows, so an interrupted run keeps
  its history and is finalized as ``partial``.

The module never talks to the network and never executes imported code.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.schemas.benchmark import (
    BenchmarkProtocol,
    BenchmarkRun,
    EvalSet,
    InvalidSample,
    MeasurementOrigin,
    RunManifest,
)
from app.services.benchmark_adapters import (
    BenchmarkImportError,
    ObservationExtras,
    StoredObservation,
    assert_no_sensitive_material,
    redact_sensitive_text,
)
from app.services.benchmark_contracts import (
    BenchmarkContractError,
    eval_set_content_digest,
    validate_eval_set_against_protocol,
    validate_run_manifest_against_protocol,
)
from app.services.benchmark_metrics import (
    AggregationResult,
    PriceSnapshot,
    VerdictResult,
)

__all__ = [
    "BENCHMARK_DDL_STATEMENTS",
    "BENCHMARK_RUNS_DDL",
    "BENCHMARK_RUNS_IDENTITY_IMMUTABLE_DDL",
    "BENCHMARK_RUNS_NO_DELETE_DDL",
    "BENCHMARK_RUNS_TERMINAL_IMMUTABLE_DDL",
    "BENCHMARK_RUNS_TRACE_INDEX_DDL",
    "BENCHMARK_OBSERVATIONS_DDL",
    "BENCHMARK_OBSERVATIONS_INDEX_DDL",
    "BENCHMARK_OBSERVATIONS_IMMUTABLE_DDL",
    "BENCHMARK_OBSERVATIONS_NO_DELETE_DDL",
    "BENCHMARK_AGGREGATES_DDL",
    "BENCHMARK_AGGREGATES_IMMUTABLE_DDL",
    "BENCHMARK_AGGREGATES_NO_DELETE_DDL",
    "BENCHMARK_INVALID_SAMPLES_DDL",
    "BENCHMARK_INVALID_SAMPLES_INDEX_DDL",
    "BENCHMARK_INVALID_SAMPLES_IMMUTABLE_DDL",
    "BENCHMARK_INVALID_SAMPLES_NO_DELETE_DDL",
    "BENCHMARK_RUN_EVENTS_DDL",
    "BENCHMARK_RUN_EVENTS_INDEX_DDL",
    "BENCHMARK_RUN_EVENTS_IMMUTABLE_DDL",
    "BENCHMARK_RUN_EVENTS_NO_DELETE_DDL",
    "RUN_STATUSES",
    "TERMINAL_STATUSES",
    "ALLOWED_RUN_TRANSITIONS",
    "BenchmarkStoreError",
    "create_run",
    "transition_run",
    "record_progress",
    "append_event",
    "append_observations",
    "save_invalid_samples",
    "save_aggregate",
    "finalize_run",
    "get_run",
    "list_runs",
    "list_runs_by_trace",
    "get_observations",
    "get_aggregate",
    "get_invalid_samples",
    "list_run_events",
]

# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------
RUN_STATUSES = ("queued", "running", "complete", "partial", "failed", "invalid")
TERMINAL_STATUSES = ("complete", "partial", "failed", "invalid")
ALLOWED_RUN_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "queued": ("running", "failed", "invalid"),
    "running": ("complete", "partial", "failed", "invalid"),
    "complete": (),
    "partial": (),
    "failed": (),
    "invalid": (),
}

BENCHMARK_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS benchmark_runs (
    run_id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL,
    protocol_id TEXT NOT NULL,
    protocol_version TEXT NOT NULL,
    eval_set_id TEXT NOT NULL,
    eval_set_version TEXT NOT NULL,
    eval_set_content_digest TEXT,
    candidate_id TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('simulated', 'external_real')),
    simulated INTEGER NOT NULL CHECK (simulated IN (0, 1)),
    probe_name TEXT NOT NULL,
    probe_version TEXT,
    executor TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'complete', 'partial', 'failed', 'invalid')
    ),
    outcome TEXT NOT NULL DEFAULT 'not_evaluated' CHECK (
        outcome IN ('pass', 'fail', 'partial', 'invalid', 'unknown', 'not_evaluated')
    ),
    failure_stage TEXT,
    error_message TEXT,
    requests_planned INTEGER NOT NULL DEFAULT 0 CHECK (requests_planned >= 0),
    requests_completed INTEGER NOT NULL DEFAULT 0 CHECK (requests_completed >= 0),
    requests_failed INTEGER NOT NULL DEFAULT 0 CHECK (requests_failed >= 0),
    warmup_requests_completed INTEGER NOT NULL DEFAULT 0 CHECK (warmup_requests_completed >= 0),
    limit_reasons_json TEXT NOT NULL DEFAULT '[]',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    manifest_json TEXT NOT NULL,
    environment_json TEXT NOT NULL,
    source_versions_json TEXT,
    protocol_snapshot_json TEXT NOT NULL,
    eval_set_snapshot_json TEXT NOT NULL,
    candidate_snapshot_json TEXT NOT NULL,
    catalog_snapshot_json TEXT NOT NULL,
    price_snapshot_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

BENCHMARK_RUNS_TRACE_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_benchmark_runs_trace "
    "ON benchmark_runs (trace_id, started_at)"
)

BENCHMARK_RUNS_TERMINAL_IMMUTABLE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_runs_terminal_immutable "
    "BEFORE UPDATE ON benchmark_runs "
    "WHEN OLD.status IN ('complete', 'partial', 'failed', 'invalid') "
    "BEGIN SELECT RAISE(ABORT, 'benchmark run is terminal and immutable'); END"
)

BENCHMARK_RUNS_IDENTITY_IMMUTABLE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_runs_identity_immutable "
    "BEFORE UPDATE OF run_id, schema_version, protocol_id, protocol_version, "
    "eval_set_id, eval_set_version, eval_set_content_digest, candidate_id, trace_id, "
    "origin, simulated, probe_name, probe_version, executor, started_at, created_at, "
    "manifest_json, environment_json, source_versions_json, protocol_snapshot_json, "
    "eval_set_snapshot_json, candidate_snapshot_json, catalog_snapshot_json, "
    "price_snapshot_json ON benchmark_runs "
    "BEGIN SELECT RAISE(ABORT, 'benchmark run identity and input snapshots are immutable'); END"
)

BENCHMARK_RUNS_NO_DELETE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_runs_no_delete "
    "BEFORE DELETE ON benchmark_runs "
    "BEGIN SELECT RAISE(ABORT, 'benchmark runs cannot be deleted'); END"
)

BENCHMARK_OBSERVATIONS_DDL = """
CREATE TABLE IF NOT EXISTS benchmark_observations (
    run_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    repeat_index INTEGER NOT NULL CHECK (repeat_index >= 1),
    request_index INTEGER NOT NULL CHECK (request_index >= 0),
    trace_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (
        outcome IN ('success', 'failure', 'timeout', 'error', 'invalid')
    ),
    valid INTEGER NOT NULL CHECK (valid IN (0, 1)),
    origin TEXT NOT NULL CHECK (origin IN ('simulated', 'external_real')),
    simulated INTEGER NOT NULL CHECK (simulated IN (0, 1)),
    retrieval_status TEXT NOT NULL DEFAULT 'not_applicable',
    error_type TEXT,
    error_message TEXT,
    observation_json TEXT NOT NULL,
    extras_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (run_id, observation_id),
    FOREIGN KEY (run_id) REFERENCES benchmark_runs (run_id)
)
"""

BENCHMARK_OBSERVATIONS_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_benchmark_observations_trace "
    "ON benchmark_observations (trace_id, run_id)"
)

BENCHMARK_OBSERVATIONS_IMMUTABLE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_observations_no_update "
    "BEFORE UPDATE ON benchmark_observations "
    "BEGIN SELECT RAISE(ABORT, 'benchmark raw observations are immutable'); END"
)

BENCHMARK_OBSERVATIONS_NO_DELETE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_observations_no_delete "
    "BEFORE DELETE ON benchmark_observations "
    "BEGIN SELECT RAISE(ABORT, 'benchmark raw observations are immutable'); END"
)

BENCHMARK_AGGREGATES_DDL = """
CREATE TABLE IF NOT EXISTS benchmark_run_aggregates (
    run_id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL,
    aggregate_json TEXT NOT NULL,
    verdict_json TEXT,
    metric_metadata_json TEXT NOT NULL,
    aggregate_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES benchmark_runs (run_id)
)
"""

BENCHMARK_AGGREGATES_IMMUTABLE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_aggregates_no_update "
    "BEFORE UPDATE ON benchmark_run_aggregates "
    "BEGIN SELECT RAISE(ABORT, 'benchmark aggregates are write-once'); END"
)

BENCHMARK_AGGREGATES_NO_DELETE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_aggregates_no_delete "
    "BEFORE DELETE ON benchmark_run_aggregates "
    "BEGIN SELECT RAISE(ABORT, 'benchmark aggregates are write-once'); END"
)

BENCHMARK_INVALID_SAMPLES_DDL = """
CREATE TABLE IF NOT EXISTS benchmark_invalid_samples (
    run_id TEXT NOT NULL,
    invalid_sample_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    rule_code TEXT NOT NULL,
    failure_category TEXT NOT NULL,
    reason TEXT NOT NULL,
    excluded_from_aggregates INTEGER NOT NULL CHECK (excluded_from_aggregates = 1),
    recorded_at TEXT,
    sample_json TEXT NOT NULL,
    PRIMARY KEY (run_id, invalid_sample_id),
    FOREIGN KEY (run_id) REFERENCES benchmark_runs (run_id)
)
"""

BENCHMARK_INVALID_SAMPLES_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_benchmark_invalid_samples_observation "
    "ON benchmark_invalid_samples (run_id, observation_id)"
)

BENCHMARK_INVALID_SAMPLES_IMMUTABLE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_invalid_samples_no_update "
    "BEFORE UPDATE ON benchmark_invalid_samples "
    "BEGIN SELECT RAISE(ABORT, 'benchmark invalid samples are immutable'); END"
)

BENCHMARK_INVALID_SAMPLES_NO_DELETE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_invalid_samples_no_delete "
    "BEFORE DELETE ON benchmark_invalid_samples "
    "BEGIN SELECT RAISE(ABORT, 'benchmark invalid samples are immutable'); END"
)

BENCHMARK_RUN_EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS benchmark_run_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (
        event_type IN ('status', 'progress', 'error', 'note')
    ),
    stage TEXT,
    message TEXT,
    payload_json TEXT,
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES benchmark_runs (run_id)
)
"""

BENCHMARK_RUN_EVENTS_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_benchmark_run_events_run "
    "ON benchmark_run_events (run_id, event_id)"
)

BENCHMARK_RUN_EVENTS_IMMUTABLE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_run_events_no_update "
    "BEFORE UPDATE ON benchmark_run_events "
    "BEGIN SELECT RAISE(ABORT, 'benchmark run events are append-only'); END"
)

BENCHMARK_RUN_EVENTS_NO_DELETE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_benchmark_run_events_no_delete "
    "BEFORE DELETE ON benchmark_run_events "
    "BEGIN SELECT RAISE(ABORT, 'benchmark run events are append-only'); END"
)

BENCHMARK_DDL_STATEMENTS: tuple[str, ...] = (
    BENCHMARK_RUNS_DDL,
    BENCHMARK_RUNS_TRACE_INDEX_DDL,
    BENCHMARK_RUNS_TERMINAL_IMMUTABLE_DDL,
    BENCHMARK_RUNS_IDENTITY_IMMUTABLE_DDL,
    BENCHMARK_RUNS_NO_DELETE_DDL,
    BENCHMARK_OBSERVATIONS_DDL,
    BENCHMARK_OBSERVATIONS_INDEX_DDL,
    BENCHMARK_OBSERVATIONS_IMMUTABLE_DDL,
    BENCHMARK_OBSERVATIONS_NO_DELETE_DDL,
    BENCHMARK_AGGREGATES_DDL,
    BENCHMARK_AGGREGATES_IMMUTABLE_DDL,
    BENCHMARK_AGGREGATES_NO_DELETE_DDL,
    BENCHMARK_INVALID_SAMPLES_DDL,
    BENCHMARK_INVALID_SAMPLES_INDEX_DDL,
    BENCHMARK_INVALID_SAMPLES_IMMUTABLE_DDL,
    BENCHMARK_INVALID_SAMPLES_NO_DELETE_DDL,
    BENCHMARK_RUN_EVENTS_DDL,
    BENCHMARK_RUN_EVENTS_INDEX_DDL,
    BENCHMARK_RUN_EVENTS_IMMUTABLE_DDL,
    BENCHMARK_RUN_EVENTS_NO_DELETE_DDL,
)


class BenchmarkStoreError(ValueError):
    """Explicit persistence failure (never a silent overwrite)."""

    def __init__(self, code: str, message: str, *, run_id: str | None = None) -> None:
        self.code = code
        self.message = message
        self.run_id = run_id
        super().__init__(f"{code}: {message}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _db_path(db_path: str | Path | Any) -> Path:
    if isinstance(db_path, (str, Path)):
        return Path(db_path)
    resolved = getattr(db_path, "db_path", None)
    if resolved is not None:
        return Path(resolved)
    raise BenchmarkStoreError("invalid_db_path", "db_path must be a path or Settings")


def _init(db_path: str | Path | Any) -> Path:
    from app.db.init_db import init_db

    return init_db(_db_path(db_path))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _model_json(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _json_object(raw: str | None) -> Any:
    if raw is None:
        return None
    return json.loads(raw)


def _sha256(text: str) -> str:
    import hashlib

    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _clean_message(message: str | None, *, limit: int = 1000) -> str | None:
    if message is None:
        return None
    cleaned = redact_sensitive_text(message, limit=limit).strip()
    if not cleaned:
        return None
    assert_no_sensitive_material(cleaned, context="error_message")
    return cleaned[:limit]


def _connect(db_path: str | Path | Any) -> tuple[Path, Any]:
    from app.db.connection import open_connection

    path = _init(db_path)
    return path, open_connection(path)


def _row_to_run(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["simulated"] = bool(data["simulated"])
    data["limit_reasons"] = _json_object(data.pop("limit_reasons_json")) or []
    data["manifest"] = _json_object(data.pop("manifest_json"))
    data["environment"] = _json_object(data.pop("environment_json"))
    data["source_versions"] = _json_object(data.pop("source_versions_json"))
    data["protocol_snapshot"] = _json_object(data.pop("protocol_snapshot_json"))
    data["eval_set_snapshot"] = _json_object(data.pop("eval_set_snapshot_json"))
    data["candidate_snapshot"] = _json_object(data.pop("candidate_snapshot_json"))
    data["catalog_snapshot"] = _json_object(data.pop("catalog_snapshot_json"))
    data["price_snapshot"] = _json_object(data.pop("price_snapshot_json"))
    return data


def _check_run_row(connection: Any, run_id: str) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM benchmark_runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row is None:
        raise BenchmarkStoreError("run_not_found", f"benchmark run not found: {run_id!r}", run_id=run_id)
    return row


def _append_event(
    connection: Any,
    run_id: str,
    event_type: str,
    *,
    stage: str | None = None,
    message: str | None = None,
    payload: Mapping[str, Any] | None = None,
    recorded_at: datetime | None = None,
) -> None:
    safe_payload = None
    if payload is not None:
        assert_no_sensitive_material(payload, context="event_payload")
        safe_payload = _dump(payload)
    connection.execute(
        "INSERT INTO benchmark_run_events (run_id, event_type, stage, message, payload_json, recorded_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            run_id,
            event_type,
            stage,
            _clean_message(message),
            safe_payload,
            _iso(recorded_at or _now()),
        ),
    )


# ---------------------------------------------------------------------------
# Run lifecycle
# ---------------------------------------------------------------------------
def create_run(
    db_path: str | Path | Any,
    *,
    manifest: RunManifest,
    protocol: BenchmarkProtocol,
    eval_set: EvalSet,
    price_snapshot: PriceSnapshot | None = None,
    requests_planned: int = 0,
) -> dict[str, Any]:
    """Create a queued run with immutable snapshots of every input document."""
    if not isinstance(manifest, RunManifest):
        manifest = RunManifest.model_validate(manifest)
    if not isinstance(protocol, BenchmarkProtocol):
        protocol = BenchmarkProtocol.model_validate(protocol)
    if not isinstance(eval_set, EvalSet):
        eval_set = EvalSet.model_validate(eval_set)
    if not isinstance(requests_planned, int) or isinstance(requests_planned, bool) or requests_planned < 0:
        raise BenchmarkStoreError("invalid_requests_planned", "requests_planned must be a non-negative int")
    try:
        validate_eval_set_against_protocol(eval_set, protocol)
        validate_run_manifest_against_protocol(manifest, protocol)
    except BenchmarkContractError as exc:
        raise BenchmarkContractError(exc.code, exc.message, path=exc.path, issues=exc.issues) from exc
    digest = eval_set_content_digest(eval_set)
    if manifest.eval_set_content_digest is not None and manifest.eval_set_content_digest != digest:
        raise BenchmarkContractError(
            "eval_set_digest_mismatch",
            "manifest eval_set_content_digest does not match the supplied eval set",
        )
    candidate = next(
        (c for c in protocol.candidates if c.candidate_id == manifest.candidate_id), None
    )
    if candidate is None:
        raise BenchmarkContractError(
            "candidate_not_in_protocol",
            f"candidate {manifest.candidate_id!r} is not declared in the protocol",
        )
    if price_snapshot is not None and not isinstance(price_snapshot, PriceSnapshot):
        price_snapshot = PriceSnapshot.model_validate(price_snapshot)
    simulated = manifest.origin is MeasurementOrigin.SIMULATED
    now = _now()
    created_at = now
    started_at = manifest.started_at
    path = _init(db_path)
    from app.db.connection import open_connection

    try:
        with open_connection(path) as connection:
            connection.execute(
                "INSERT INTO benchmark_runs ("
                "run_id, schema_version, protocol_id, protocol_version, eval_set_id, "
                "eval_set_version, eval_set_content_digest, candidate_id, trace_id, origin, "
                "simulated, probe_name, probe_version, executor, status, outcome, "
                "requests_planned, manifest_json, environment_json, source_versions_json, "
                "protocol_snapshot_json, eval_set_snapshot_json, candidate_snapshot_json, "
                "catalog_snapshot_json, price_snapshot_json, started_at, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 'not_evaluated', "
                "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    manifest.run_id,
                    manifest.schema_version,
                    manifest.protocol_id,
                    manifest.protocol_version,
                    manifest.eval_set_id,
                    manifest.eval_set_version,
                    digest,
                    manifest.candidate_id,
                    manifest.trace_id,
                    manifest.origin.value,
                    1 if simulated else 0,
                    manifest.probe_name,
                    manifest.probe_version,
                    manifest.executor,
                    requests_planned,
                    _dump(manifest.model_dump(mode="json")),
                    _dump(protocol.environment.model_dump(mode="json")),
                    _dump(manifest.source_versions.model_dump(mode="json"))
                    if manifest.source_versions is not None
                    else None,
                    _dump(protocol.model_dump(mode="json")),
                    _dump(eval_set.model_dump(mode="json")),
                    _dump(candidate.model_dump(mode="json")),
                    _dump([c.model_dump(mode="json") for c in protocol.candidates]),
                    _dump(price_snapshot.model_dump(mode="json"))
                    if price_snapshot is not None
                    else None,
                    _iso(started_at),
                    _iso(created_at),
                    _iso(now),
                ),
            )
            _append_event(
                connection,
                manifest.run_id,
                "status",
                stage="queued",
                message="run created",
                payload={"status": "queued", "simulated": simulated},
                recorded_at=now,
            )
    except sqlite3.IntegrityError as exc:
        raise BenchmarkStoreError(
            "run_exists",
            f"benchmark run id already exists: {manifest.run_id!r} (re-runs must use a new run id)",
            run_id=manifest.run_id,
        ) from exc
    return get_run(path, manifest.run_id)  # type: ignore[return-value]


def transition_run(
    db_path: str | Path | Any,
    run_id: str,
    to_status: str,
    *,
    outcome: str | None = None,
    failure_stage: str | None = None,
    error_message: str | None = None,
    limit_reasons: Sequence[str] | None = None,
    requests_completed: int | None = None,
    requests_failed: int | None = None,
    warmup_requests_completed: int | None = None,
    finished_at: datetime | None = None,
) -> dict[str, Any]:
    """Move a run forward.  Terminal rows can never transition again."""
    if to_status not in RUN_STATUSES or to_status == "queued":
        raise BenchmarkStoreError("invalid_status", f"unsupported target status: {to_status!r}", run_id=run_id)
    if outcome is not None and outcome not in ("pass", "fail", "partial", "invalid", "unknown", "not_evaluated"):
        raise BenchmarkStoreError("invalid_outcome", f"unsupported outcome: {outcome!r}", run_id=run_id)
    for name, value in (
        ("requests_completed", requests_completed),
        ("requests_failed", requests_failed),
        ("warmup_requests_completed", warmup_requests_completed),
    ):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise BenchmarkStoreError("invalid_count", f"{name} must be a non-negative int", run_id=run_id)
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        row = _check_run_row(connection, run_id)
        current = row["status"]
        if current in TERMINAL_STATUSES:
            raise BenchmarkStoreError(
                "run_immutable",
                f"run {run_id!r} is already terminal ({current}) and cannot be modified",
                run_id=run_id,
            )
        if to_status not in ALLOWED_RUN_TRANSITIONS.get(current, ()):
            raise BenchmarkStoreError(
                "invalid_transition",
                f"run {run_id!r} cannot transition {current} -> {to_status}",
                run_id=run_id,
            )
        terminal = to_status in TERMINAL_STATUSES
        now = _now()
        reasons = _json_object(row["limit_reasons_json"]) or []
        if limit_reasons:
            for reason in limit_reasons:
                if not isinstance(reason, str) or not reason.strip():
                    raise BenchmarkStoreError(
                        "invalid_limit_reason", "limit reasons must be non-empty strings", run_id=run_id
                    )
                clean = redact_sensitive_text(reason, limit=120).strip()[:120]
                if clean and clean not in reasons:
                    reasons.append(clean)
        new_outcome = outcome if outcome is not None else row["outcome"]
        connection.execute(
            "UPDATE benchmark_runs SET status = ?, outcome = ?, failure_stage = ?, "
            "error_message = ?, limit_reasons_json = ?, requests_completed = ?, "
            "requests_failed = ?, warmup_requests_completed = ?, finished_at = ?, "
            "updated_at = ? WHERE run_id = ?",
            (
                to_status,
                new_outcome,
                _clean_message(failure_stage, limit=120) if failure_stage is not None else row["failure_stage"],
                _clean_message(error_message) if error_message is not None else row["error_message"],
                _dump(reasons),
                requests_completed if requests_completed is not None else row["requests_completed"],
                requests_failed if requests_failed is not None else row["requests_failed"],
                warmup_requests_completed
                if warmup_requests_completed is not None
                else row["warmup_requests_completed"],
                _iso(finished_at or now) if terminal else None,
                _iso(now),
                run_id,
            ),
        )
        _append_event(
            connection,
            run_id,
            "status",
            stage=to_status,
            message=f"status {current} -> {to_status}",
            payload={"from": current, "to": to_status, "outcome": new_outcome},
            recorded_at=now,
        )
    return get_run(path, run_id)  # type: ignore[return-value]


def record_progress(
    db_path: str | Path | Any,
    run_id: str,
    *,
    stage: str = "execute",
    message: str | None = None,
    requests_completed: int | None = None,
    requests_failed: int | None = None,
    warmup_requests_completed: int | None = None,
    payload: Mapping[str, Any] | None = None,
    recorded_at: datetime | None = None,
) -> None:
    """Append a progress event, updating counters while the run is active."""
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        row = _check_run_row(connection, run_id)
        if row["status"] in TERMINAL_STATUSES:
            raise BenchmarkStoreError(
                "run_immutable", f"run {run_id!r} is terminal; progress cannot change", run_id=run_id
            )
        for name, value in (
            ("requests_completed", requests_completed),
            ("requests_failed", requests_failed),
            ("warmup_requests_completed", warmup_requests_completed),
        ):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise BenchmarkStoreError("invalid_count", f"{name} must be a non-negative int", run_id=run_id)
        now = _now()
        connection.execute(
            "UPDATE benchmark_runs SET requests_completed = COALESCE(?, requests_completed), "
            "requests_failed = COALESCE(?, requests_failed), "
            "warmup_requests_completed = COALESCE(?, warmup_requests_completed), "
            "updated_at = ? WHERE run_id = ?",
            (requests_completed, requests_failed, warmup_requests_completed, _iso(now), run_id),
        )
        _append_event(
            connection,
            run_id,
            "progress",
            stage=stage,
            message=message or "progress",
            payload=payload,
            recorded_at=recorded_at or now,
        )


def append_event(
    db_path: str | Path | Any,
    run_id: str,
    event_type: str,
    *,
    stage: str | None = None,
    message: str | None = None,
    payload: Mapping[str, Any] | None = None,
    recorded_at: datetime | None = None,
) -> None:
    """Append an append-only run event (error/note/...), even on terminal runs."""
    if event_type not in ("status", "progress", "error", "note"):
        raise BenchmarkStoreError("invalid_event_type", f"unsupported event type: {event_type!r}", run_id=run_id)
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        _check_run_row(connection, run_id)
        _append_event(
            connection,
            run_id,
            event_type,
            stage=stage,
            message=message,
            payload=payload,
            recorded_at=recorded_at,
        )


# ---------------------------------------------------------------------------
# Observations / invalid samples / aggregates
# ---------------------------------------------------------------------------
def _coerce_stored(value: StoredObservation | Mapping[str, Any]) -> StoredObservation:
    if isinstance(value, StoredObservation):
        return value
    if isinstance(value, Mapping):
        return StoredObservation.model_validate(value)
    raise BenchmarkStoreError("invalid_observation", "observation must be a StoredObservation")


def _validate_obs_against_run(row: sqlite3.Row, stored: StoredObservation) -> None:
    observation = stored.observation
    extras = stored.extras
    if observation.run_id != row["run_id"]:
        raise BenchmarkStoreError(
            "observation_run_mismatch",
            f"observation run_id {observation.run_id!r} does not match run {row['run_id']!r}",
            run_id=row["run_id"],
        )
    if observation.trace_id != row["trace_id"]:
        raise BenchmarkStoreError(
            "observation_trace_mismatch",
            "observation trace_id does not match the run trace_id",
            run_id=row["run_id"],
        )
    if observation.candidate_id != row["candidate_id"]:
        raise BenchmarkStoreError(
            "observation_candidate_mismatch",
            "observation candidate_id does not match the run candidate_id",
            run_id=row["run_id"],
        )
    run_simulated = bool(row["simulated"])
    if extras.simulated != run_simulated or extras.origin.value != row["origin"]:
        raise BenchmarkStoreError(
            "observation_origin_mismatch",
            "observation origin/simulated marker does not match the run origin",
            run_id=row["run_id"],
        )
    if extras.origin is MeasurementOrigin.EXTERNAL_REAL and observation.answer_text is not None:
        raise BenchmarkStoreError(
            "sensitive_material",
            "external real observations must not persist answer bodies",
            run_id=row["run_id"],
        )


def _insert_observation(connection: Any, run_row: sqlite3.Row, stored: StoredObservation, recorded_at: str) -> None:
    observation = stored.observation
    extras = stored.extras
    connection.execute(
        "INSERT INTO benchmark_observations ("
        "run_id, observation_id, candidate_id, question_id, repeat_index, request_index, "
        "trace_id, started_at, outcome, valid, origin, simulated, retrieval_status, "
        "error_type, error_message, observation_json, extras_json, recorded_at"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            observation.run_id,
            observation.observation_id,
            observation.candidate_id,
            observation.question_id,
            observation.repeat_index,
            observation.request_index,
            observation.trace_id,
            _iso(observation.started_at),
            observation.outcome,
            1 if observation.valid else 0,
            extras.origin.value,
            1 if extras.simulated else 0,
            extras.retrieval_status,
            observation.error_type,
            observation.error_message,
            _dump(observation.model_dump(mode="json")),
            _dump(extras.model_dump(mode="json")),
            recorded_at,
        ),
    )


def append_observations(
    db_path: str | Path | Any,
    run_id: str,
    observations: Sequence[StoredObservation | Mapping[str, Any]],
) -> int:
    """Append raw observations to an active run.  Duplicate ids abort the batch."""
    items = [_coerce_stored(item) for item in observations]
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        row = _check_run_row(connection, run_id)
        if row["status"] in TERMINAL_STATUSES:
            raise BenchmarkStoreError(
                "run_immutable",
                f"run {run_id!r} is terminal; observations cannot be added",
                run_id=run_id,
            )
        seen: set[str] = set()
        now = _iso(_now())
        for stored in items:
            _validate_obs_against_run(row, stored)
            if stored.observation.observation_id in seen:
                raise BenchmarkStoreError(
                    "observation_exists",
                    f"duplicate observation_id in batch: {stored.observation.observation_id!r}",
                    run_id=run_id,
                )
            seen.add(stored.observation.observation_id)
            try:
                _insert_observation(connection, row, stored, now)
            except sqlite3.IntegrityError as exc:
                raise BenchmarkStoreError(
                    "observation_exists",
                    f"observation already stored (raw observations are immutable): "
                    f"{stored.observation.observation_id!r}",
                    run_id=run_id,
                ) from exc
    return len(items)


def save_invalid_samples(
    db_path: str | Path | Any,
    run_id: str,
    samples: Sequence[InvalidSample | Mapping[str, Any]],
) -> int:
    """Store invalid samples (write-once) for a run."""
    items: list[InvalidSample] = []
    for sample in samples:
        if not isinstance(sample, InvalidSample):
            try:
                sample = InvalidSample.model_validate(sample)
            except Exception as exc:  # noqa: BLE001 - explicit store error
                raise BenchmarkStoreError("invalid_sample", str(exc), run_id=run_id) from exc
        items.append(sample)
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        row = _check_run_row(connection, run_id)
        now = _iso(_now())
        for sample in items:
            if sample.run_id != run_id:
                raise BenchmarkStoreError(
                    "invalid_sample_run_mismatch",
                    "invalid sample run_id does not match the run",
                    run_id=run_id,
                )
            try:
                connection.execute(
                    "INSERT INTO benchmark_invalid_samples ("
                    "run_id, invalid_sample_id, observation_id, rule_code, failure_category, "
                    "reason, excluded_from_aggregates, recorded_at, sample_json"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        sample.invalid_sample_id,
                        sample.observation_id,
                        sample.rule_code,
                        sample.failure_category,
                        sample.reason,
                        1 if sample.excluded_from_aggregates else 0,
                        _iso(sample.recorded_at),
                        _dump(sample.model_dump(mode="json")),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise BenchmarkStoreError(
                    "invalid_sample_exists",
                    f"invalid sample already stored: {sample.invalid_sample_id!r}",
                    run_id=run_id,
                ) from exc
    return len(items)


def save_aggregate(
    db_path: str | Path | Any,
    run_id: str,
    *,
    aggregate_result: AggregationResult | Mapping[str, Any],
    verdict: VerdictResult | Mapping[str, Any] | None = None,
    metric_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write the aggregate/verdict pair once.  A second write is rejected."""
    if not isinstance(aggregate_result, AggregationResult):
        aggregate_result = AggregationResult.model_validate(aggregate_result)
    if verdict is not None and not isinstance(verdict, VerdictResult):
        verdict = VerdictResult.model_validate(verdict)
    aggregate_json = _dump(aggregate_result.aggregate_metrics.model_dump(mode="json"))
    verdict_json = _dump(verdict.model_dump(mode="json")) if verdict is not None else None
    metadata = _default_metric_metadata(aggregate_result, metric_metadata)
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        row = _check_run_row(connection, run_id)
        try:
            connection.execute(
                "INSERT INTO benchmark_run_aggregates ("
                "run_id, schema_version, aggregate_json, verdict_json, metric_metadata_json, "
                "aggregate_sha256, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    row["schema_version"],
                    aggregate_json,
                    verdict_json,
                    _dump(metadata),
                    _sha256(aggregate_json),
                    _iso(_now()),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise BenchmarkStoreError(
                "aggregate_exists",
                f"aggregate already stored for run {run_id!r} (aggregates are write-once)",
                run_id=run_id,
            ) from exc
    return get_aggregate(path, run_id)  # type: ignore[return-value]


def _default_metric_metadata(
    aggregate_result: AggregationResult, extra: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    metrics = aggregate_result.aggregate_metrics
    units: dict[str, str] = {}
    for stage in ("first_token_latency", "full_answer_latency", "queue_latency", "residency_latency", "retrieval_latency"):
        summary = getattr(metrics, stage)
        if summary is not None:
            units[stage] = summary.p50.unit
            units[f"{stage}.p95"] = summary.p95.unit
    for metric in metrics.retrieval_metrics:
        key = metric.metric_name if metric.k is None else f"{metric.metric_name}@{metric.k}"
        units[key] = metric.value.unit
    for metric in metrics.answer_metrics:
        units[metric.metric_name] = metric.value.unit
    units["success_rate"] = metrics.success_rate.unit
    units["invalid_ratio"] = metrics.invalid_ratio.unit
    if metrics.failure_rate is not None:
        units["failure_rate"] = metrics.failure_rate.unit
    if metrics.throughput is not None:
        units["throughput"] = metrics.throughput.unit
    for name in ("cost_per_successful_task", "cost_per_request"):
        value = getattr(metrics, name)
        if value is not None:
            units[name] = value.unit
    metadata: dict[str, Any] = {
        "metric_units": units,
        "latency_unit": aggregate_result.aggregate_metrics.first_token_latency.p50.unit,
        "percentile_method": None,
        "repeat_aggregation": None,
        "confidence_interval": {"method": "none", "reported": False, "note": "no interval is computed unless explicitly reported"},
        "deterministic_metrics": True,
        "raw_request_count": aggregate_result.raw_request_count,
        "raw_request_digest": aggregate_result.raw_request_digest,
        "cost": {
            "status": aggregate_result.cost.status,
            "price_snapshot_id": aggregate_result.cost.price_snapshot_id,
            "price_unit": aggregate_result.cost.price_unit,
        },
        "definition_issues": list(aggregate_result.definition_issues),
        "notes": list(aggregate_result.notes),
    }
    if extra:
        assert_no_sensitive_material(dict(extra), context="metric_metadata")
        metadata.update(dict(extra))
    return metadata


def finalize_run(
    db_path: str | Path | Any,
    run_id: str,
    *,
    status: str,
    outcome: str = "not_evaluated",
    observations: Sequence[StoredObservation | Mapping[str, Any]] = (),
    invalid_samples: Sequence[InvalidSample | Mapping[str, Any]] = (),
    aggregate_result: AggregationResult | Mapping[str, Any] | None = None,
    verdict: VerdictResult | Mapping[str, Any] | None = None,
    metric_metadata: Mapping[str, Any] | None = None,
    failure_stage: str | None = None,
    error_message: str | None = None,
    limit_reasons: Sequence[str] = (),
    requests_completed: int | None = None,
    requests_failed: int | None = None,
    warmup_requests_completed: int | None = None,
    finished_at: datetime | None = None,
) -> dict[str, Any]:
    """Atomically write the terminal state, raw observations, invalid samples and aggregates."""
    if status not in TERMINAL_STATUSES:
        raise BenchmarkStoreError("invalid_status", f"finalize requires a terminal status, got {status!r}", run_id=run_id)
    if outcome not in ("pass", "fail", "partial", "invalid", "unknown", "not_evaluated"):
        raise BenchmarkStoreError("invalid_outcome", f"unsupported outcome: {outcome!r}", run_id=run_id)
    stored_items = [_coerce_stored(item) for item in observations]
    invalid_items: list[InvalidSample] = []
    for sample in invalid_samples:
        if not isinstance(sample, InvalidSample):
            try:
                sample = InvalidSample.model_validate(sample)
            except Exception as exc:  # noqa: BLE001
                raise BenchmarkStoreError("invalid_sample", str(exc), run_id=run_id) from exc
        invalid_items.append(sample)
    if aggregate_result is not None and not isinstance(aggregate_result, AggregationResult):
        aggregate_result = AggregationResult.model_validate(aggregate_result)
    if verdict is not None and not isinstance(verdict, VerdictResult):
        verdict = VerdictResult.model_validate(verdict)
    for name, value in (
        ("requests_completed", requests_completed),
        ("requests_failed", requests_failed),
        ("warmup_requests_completed", warmup_requests_completed),
    ):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise BenchmarkStoreError("invalid_count", f"{name} must be a non-negative int", run_id=run_id)
    path = _init(db_path)
    from app.db.connection import open_connection

    now = _now()
    finished = finished_at or now
    with open_connection(path) as connection:
        row = _check_run_row(connection, run_id)
        current = row["status"]
        if current in TERMINAL_STATUSES:
            raise BenchmarkStoreError(
                "run_immutable",
                f"run {run_id!r} is already terminal ({current}); use a new run id for a new measurement",
                run_id=run_id,
            )
        if status not in ALLOWED_RUN_TRANSITIONS.get(current, ()):
            raise BenchmarkStoreError(
                "invalid_transition",
                f"run {run_id!r} cannot transition {current} -> {status}",
                run_id=run_id,
            )
        seen: set[str] = set()
        for stored in stored_items:
            _validate_obs_against_run(row, stored)
            obs_id = stored.observation.observation_id
            if obs_id in seen:
                raise BenchmarkStoreError(
                    "observation_exists", f"duplicate observation_id in batch: {obs_id!r}", run_id=run_id
                )
            seen.add(obs_id)
            try:
                _insert_observation(connection, row, stored, _iso(now))
            except sqlite3.IntegrityError as exc:
                raise BenchmarkStoreError(
                    "observation_exists",
                    f"observation already stored (raw observations are immutable): {obs_id!r}",
                    run_id=run_id,
                ) from exc
        invalid_ids: set[str] = set()
        for sample in invalid_items:
            if sample.run_id != run_id:
                raise BenchmarkStoreError(
                    "invalid_sample_run_mismatch", "invalid sample run_id does not match the run", run_id=run_id
                )
            if sample.invalid_sample_id in invalid_ids:
                raise BenchmarkStoreError(
                    "invalid_sample_exists",
                    f"duplicate invalid_sample_id: {sample.invalid_sample_id!r}",
                    run_id=run_id,
                )
            invalid_ids.add(sample.invalid_sample_id)
            try:
                connection.execute(
                    "INSERT INTO benchmark_invalid_samples ("
                    "run_id, invalid_sample_id, observation_id, rule_code, failure_category, "
                    "reason, excluded_from_aggregates, recorded_at, sample_json"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        sample.invalid_sample_id,
                        sample.observation_id,
                        sample.rule_code,
                        sample.failure_category,
                        sample.reason,
                        1 if sample.excluded_from_aggregates else 0,
                        _iso(sample.recorded_at),
                        _dump(sample.model_dump(mode="json")),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise BenchmarkStoreError(
                    "invalid_sample_exists",
                    f"invalid sample already stored: {sample.invalid_sample_id!r}",
                    run_id=run_id,
                ) from exc
        if aggregate_result is not None:
            aggregate_json = _dump(aggregate_result.aggregate_metrics.model_dump(mode="json"))
            verdict_json = _dump(verdict.model_dump(mode="json")) if verdict is not None else None
            metadata = _default_metric_metadata(aggregate_result, metric_metadata)
            try:
                connection.execute(
                    "INSERT INTO benchmark_run_aggregates ("
                    "run_id, schema_version, aggregate_json, verdict_json, metric_metadata_json, "
                    "aggregate_sha256, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        row["schema_version"],
                        aggregate_json,
                        verdict_json,
                        _dump(metadata),
                        _sha256(aggregate_json),
                        _iso(now),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise BenchmarkStoreError(
                    "aggregate_exists",
                    f"aggregate already stored for run {run_id!r} (aggregates are write-once)",
                    run_id=run_id,
                ) from exc
        reasons = _json_object(row["limit_reasons_json"]) or []
        for reason in limit_reasons:
            clean = redact_sensitive_text(str(reason), limit=120).strip()[:120]
            if clean and clean not in reasons:
                reasons.append(clean)
        connection.execute(
            "UPDATE benchmark_runs SET status = ?, outcome = ?, failure_stage = ?, "
            "error_message = ?, limit_reasons_json = ?, requests_completed = ?, "
            "requests_failed = ?, warmup_requests_completed = ?, finished_at = ?, "
            "updated_at = ? WHERE run_id = ?",
            (
                status,
                outcome,
                _clean_message(failure_stage, limit=120),
                _clean_message(error_message),
                _dump(reasons),
                requests_completed if requests_completed is not None else row["requests_completed"],
                requests_failed if requests_failed is not None else row["requests_failed"],
                warmup_requests_completed
                if warmup_requests_completed is not None
                else row["warmup_requests_completed"],
                _iso(finished),
                _iso(now),
                run_id,
            ),
        )
        _append_event(
            connection,
            run_id,
            "status",
            stage=status,
            message=f"status {current} -> {status}",
            payload={
                "from": current,
                "to": status,
                "outcome": outcome,
                "observations": len(stored_items),
                "invalid_samples": len(invalid_items),
                "limits": list(limit_reasons),
            },
            recorded_at=now,
        )
    return get_run(path, run_id)  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------
def get_run(db_path: str | Path | Any, run_id: str) -> dict[str, Any] | None:
    """Return the run metadata, or None when absent."""
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        row = connection.execute(
            "SELECT * FROM benchmark_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        return _row_to_run(row) if row is not None else None


def list_runs(db_path: str | Path | Any, *, limit: int = 1000) -> list[dict[str, Any]]:
    """List runs in start order (newest last)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise BenchmarkStoreError("invalid_limit", "limit must be a positive int")
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        rows = connection.execute(
            "SELECT * FROM benchmark_runs ORDER BY started_at ASC, run_id ASC LIMIT ?",
            (limit,),
        ).fetchall()
        return [_row_to_run(row) for row in rows]


def list_runs_by_trace(db_path: str | Path | Any, trace_id: str) -> list[dict[str, Any]]:
    """All runs that share a trace id, in start order."""
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        rows = connection.execute(
            "SELECT * FROM benchmark_runs WHERE trace_id = ? ORDER BY started_at ASC, run_id ASC",
            (trace_id,),
        ).fetchall()
        return [_row_to_run(row) for row in rows]


def get_observations(db_path: str | Path | Any, run_id: str) -> list[StoredObservation]:
    """Reconstruct stored raw observations for a run, in request order."""
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        _check_run_row(connection, run_id)
        rows = connection.execute(
            "SELECT observation_json, extras_json FROM benchmark_observations "
            "WHERE run_id = ? ORDER BY repeat_index ASC, request_index ASC, observation_id ASC",
            (run_id,),
        ).fetchall()
    result: list[StoredObservation] = []
    for row in rows:
        observation = json.loads(row["observation_json"])
        extras = json.loads(row["extras_json"])
        result.append(
            StoredObservation(
                observation=observation,
                extras=extras,
            )
        )
    return result


def get_aggregate(db_path: str | Path | Any, run_id: str) -> dict[str, Any] | None:
    """Return the stored aggregate/verdict/metadata, or None when absent."""
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        _check_run_row(connection, run_id)
        row = connection.execute(
            "SELECT * FROM benchmark_run_aggregates WHERE run_id = ?", (run_id,)
        ).fetchone()
    if row is None:
        return None
    return {
        "run_id": row["run_id"],
        "schema_version": row["schema_version"],
        "aggregate": json.loads(row["aggregate_json"]),
        "verdict": json.loads(row["verdict_json"]) if row["verdict_json"] is not None else None,
        "metric_metadata": json.loads(row["metric_metadata_json"]),
        "aggregate_sha256": row["aggregate_sha256"],
        "created_at": row["created_at"],
    }


def get_invalid_samples(db_path: str | Path | Any, run_id: str) -> list[InvalidSample]:
    """Return stored invalid samples for a run."""
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        _check_run_row(connection, run_id)
        rows = connection.execute(
            "SELECT sample_json FROM benchmark_invalid_samples WHERE run_id = ? "
            "ORDER BY invalid_sample_id ASC",
            (run_id,),
        ).fetchall()
    return [InvalidSample.model_validate(json.loads(row["sample_json"])) for row in rows]


def list_run_events(db_path: str | Path | Any, run_id: str) -> list[dict[str, Any]]:
    """Return append-only run events in order."""
    path = _init(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        _check_run_row(connection, run_id)
        rows = connection.execute(
            "SELECT event_id, run_id, event_type, stage, message, payload_json, recorded_at "
            "FROM benchmark_run_events WHERE run_id = ? ORDER BY event_id ASC",
            (run_id,),
        ).fetchall()
    events: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json")) if item.get("payload_json") else None
        events.append(item)
    return events
