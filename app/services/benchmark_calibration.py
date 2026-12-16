"""Stage 7 calibration: apply qualified real measurements to estimates.

This module is the only write path that turns a qualified real benchmark run
into a *new* estimate version.  It never mutates an existing estimate profile,
recommendation or report: every application creates a new calibration version
(and, when at least one mapped estimate is replaced, a brand-new recommendation
and report built from the pinned baseline snapshots plus calibrated evidence).

Hard rules enforced here:

* only ``origin=external_real`` runs whose raw observations and aggregate are
  traceable (aggregate digest, manifest, protocol/eval-set snapshots) and whose
  verdict is ``pass`` are eligible; ``simulated``, ``partial``, ``failed``,
  ``invalid`` and ``unknown``/``not_evaluated`` runs are rejected;
* the run's protocol snapshot (candidate, hardware, model, precision, context,
  concurrency, metric definitions) and the current protocol used for estimation
  must match exactly; the eval-set identity must match as well;
* every mapping entry must evaluate its required comparability conditions to
  ``True``, the measured unit must equal the estimate unit, and cost currency
  must match the previous estimate;
* only explicitly mapped fields are replaced (direct substitution,
  ``lower == upper == measured``); all other fields — mapped-but-rejected and
  unmapped/unknown — keep their previous estimate untouched;
* a rejection keeps the previous estimate and returns structured
  ``needs_new_test`` reasons; failure never turns an estimate into ``0``;
* recomputation is rerun on the new report and must match exactly.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.schemas.benchmark import (
    AggregateMetrics,
    BenchmarkProtocol,
    CalibrationLedger,
    CalibrationRecord,
    EvalSet,
    EstimateValue,
    MeasurementOrigin,
    MetricMappingEntry,
    MetricToEstimateMapping,
    MetricValue,
    RunManifest,
    ValueStatus,
)
from app.schemas.common import Confidence, CurrencySpec
from app.schemas.company_profile import PreferenceDimension

__all__ = [
    "APPLIED_REPLACEMENT_REASON",
    "CALIBRATION_SCHEMA_VERSION",
    "CalibrationError",
    "CalibrationOutcome",
    "CalibrationReason",
    "CalibrationRecalculation",
    "CalibrationEstimateVersion",
    "apply_calibration",
    "get_calibration_version",
    "get_latest_calibration_version",
    "list_calibration_versions",
]

CALIBRATION_SCHEMA_VERSION = "1.0.0"
APPLIED_REPLACEMENT_REASON = "qualified_measured_value_substitution"

_UTC_FORMAT_RE = re.compile(r"Z$")

_INSERT_CALIBRATION_SQL = """
INSERT INTO benchmark_calibration_versions (
    version_id,
    schema_version,
    created_at,
    status,
    run_id,
    trace_id,
    mapping_id,
    mapping_version,
    ledger_id,
    baseline_report_id,
    baseline_recommendation_id,
    new_report_id,
    new_recommendation_id,
    target_template_id,
    payload_json,
    payload_sha256
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_CALIBRATION_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS benchmark_calibration_versions (
        version_id TEXT PRIMARY KEY,
        schema_version TEXT NOT NULL,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('calibrated', 'needs_new_test')),
        run_id TEXT NOT NULL,
        trace_id TEXT NOT NULL,
        mapping_id TEXT NOT NULL,
        mapping_version TEXT NOT NULL,
        ledger_id TEXT NOT NULL,
        baseline_report_id TEXT NOT NULL,
        baseline_recommendation_id TEXT NOT NULL,
        new_report_id TEXT,
        new_recommendation_id TEXT,
        target_template_id TEXT,
        payload_json TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_benchmark_calibration_versions_no_update
    BEFORE UPDATE ON benchmark_calibration_versions
    BEGIN
        SELECT RAISE(ABORT, 'calibration versions are immutable (no update)');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_benchmark_calibration_versions_no_delete
    BEFORE DELETE ON benchmark_calibration_versions
    BEGIN
        SELECT RAISE(ABORT, 'calibration versions are immutable (no delete)');
    END
    """,
)


# ---------------------------------------------------------------------------
# Errors and result models
# ---------------------------------------------------------------------------
class CalibrationError(ValueError):
    """Stable, machine-readable calibration failure (fail closed)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class CalibrationReason(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    category: str
    message: str
    estimate_field: str | None = None
    entry_id: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class CalibrationEstimateVersion(BaseModel):
    """New estimate version.  Old estimate objects are never modified."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = CALIBRATION_SCHEMA_VERSION
    version_id: str
    created_at: datetime
    status: str
    run_id: str
    trace_id: str
    mapping_id: str
    mapping_version: str
    ledger_id: str
    target_template_id: str | None = None
    baseline_report_id: str
    baseline_recommendation_id: str
    calibration_ids: list[str] = Field(default_factory=list)
    estimates: dict[str, EstimateValue] = Field(default_factory=dict)
    estimate_sources: dict[str, str] = Field(default_factory=dict)
    applied_fields: list[str] = Field(default_factory=list)
    preserved_fields: list[str] = Field(default_factory=list)
    rejected_fields: list[str] = Field(default_factory=list)
    replacement_reasons: dict[str, str] = Field(default_factory=dict)
    new_report_id: str | None = None
    new_recommendation_id: str | None = None
    notes: list[str] = Field(default_factory=list)


class CalibrationRecalculation(BaseModel):
    """Summary of the re-run recommendation / report / fixed recomputation."""

    model_config = ConfigDict(extra="forbid")

    baseline_report_id: str
    new_report_id: str
    new_recommendation_id: str
    recommendation_status: str
    tier_statuses: dict[str, str] = Field(default_factory=dict)
    tier_templates: dict[str, str | None] = Field(default_factory=dict)
    calibrated_dimensions: list[str] = Field(default_factory=list)
    score_evidence_entries: list[dict[str, Any]] = Field(default_factory=list)
    cost_snapshot_id: str | None = None
    cost_status: str | None = None
    phases_rerun: list[str] = Field(default_factory=list)
    recompute_status: str
    recompute_report_digest: str
    recompute_differences: int
    run_id: str
    trace_id: str
    calibration_ids: list[str] = Field(default_factory=list)


class CalibrationOutcome(BaseModel):
    """Persisted immutable result of one calibration attempt."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = CALIBRATION_SCHEMA_VERSION
    status: str
    run_id: str
    trace_id: str
    mapping_id: str
    mapping_version: str
    created_at: datetime
    ledger: CalibrationLedger
    records: list[CalibrationRecord] = Field(default_factory=list)
    reasons: list[CalibrationReason] = Field(default_factory=list)
    version: CalibrationEstimateVersion
    recalculation: CalibrationRecalculation | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: datetime | str | None, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if _UTC_FORMAT_RE.search(text):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise CalibrationError(
                "invalid_timestamp", f"{field_name} must be an ISO-8601 timestamp"
            ) from exc
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise CalibrationError(
            "invalid_timestamp", f"{field_name} must be a datetime or ISO string"
        )
    if parsed.tzinfo is None:
        raise CalibrationError("invalid_timestamp", f"{field_name} must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def _init_db(db_path: str | Path | Any) -> Path:
    from app.db.init_db import init_db

    path = db_path if isinstance(db_path, (str, Path)) else getattr(db_path, "db_path", None)
    if path is None:
        raise CalibrationError("invalid_db_path", "db_path must be a path")
    resolved = init_db(Path(path))
    from app.db.connection import open_connection

    with open_connection(resolved) as connection:
        for statement in _CALIBRATION_DDL:
            connection.execute(statement)
    return resolved


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _dimension_value(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _enum_value(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _currency_matches(left: CurrencySpec | None, right: CurrencySpec | None) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return _canonical_json(left.model_dump(mode="json")) == _canonical_json(
        right.model_dump(mode="json")
    )


def _diff_documents(left: Any, right: Any, prefix: str = "", limit: int = 20) -> list[str]:
    """Return dotted paths whose values differ (used for comparability reasons)."""

    changes: list[str] = []

    def visit(a: Any, b: Any, path: str) -> None:
        if len(changes) >= limit:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                child = f"{path}.{key}" if path else key
                if key not in a or key not in b:
                    changes.append(child)
                    if len(changes) >= limit:
                        return
                else:
                    visit(a[key], b[key], child)
            return
        if isinstance(a, list) and isinstance(b, list):
            if len(a) != len(b):
                changes.append(f"{path}[len]")
                return
            for index, (item_a, item_b) in enumerate(zip(a, b)):
                visit(item_a, item_b, f"{path}[{index}]")
                if len(changes) >= limit:
                    return
            return
        if _canonical_json(a) != _canonical_json(b):
            changes.append(path or "$")

    visit(left, right, prefix)
    return changes


# ---------------------------------------------------------------------------
# Run eligibility / comparability gate
# ---------------------------------------------------------------------------
@dataclass
class _RunGate:
    ok: bool
    rejection_reason: str | None
    code: str | None
    message: str | None
    detail: dict[str, Any]
    category: str
    stored_protocol: BenchmarkProtocol | None
    aggregate: AggregateMetrics | None
    eval_set: EvalSet | None
    measurement_origin: MeasurementOrigin
    failure_stage: str | None = None


def _gate_ok(
    stored_protocol: BenchmarkProtocol | None,
    aggregate: AggregateMetrics | None,
    eval_set: EvalSet | None,
    origin: MeasurementOrigin,
) -> _RunGate:
    return _RunGate(
        ok=True,
        rejection_reason=None,
        code=None,
        message=None,
        detail={},
        category="ok",
        stored_protocol=stored_protocol,
        aggregate=aggregate,
        eval_set=eval_set,
        measurement_origin=origin,
    )


def _evaluate_run_gate(
    path: Path,
    run: Mapping[str, Any],
    *,
    run_id: str,
    protocol: BenchmarkProtocol,
    eval_set: EvalSet | None,
    require_finished_after: datetime | None,
) -> _RunGate:
    from app.db.connection import open_connection
    from app.services import benchmark_store
    from app.services.benchmark_contracts import (
        BenchmarkContractError,
        eval_set_content_digest,
        validate_eval_set_against_protocol,
    )

    simulated = bool(run.get("simulated")) or run.get("origin") == "simulated"
    origin = MeasurementOrigin.SIMULATED if simulated else MeasurementOrigin.EXTERNAL_REAL
    aggregate_record = benchmark_store.get_aggregate(path, run_id)
    stored_protocol: BenchmarkProtocol | None = None
    aggregate: AggregateMetrics | None = None
    stored_eval: EvalSet | None = None

    def blocked(
        code: str,
        rejection: str | None,
        category: str,
        message: str,
        detail: Mapping[str, Any] | None = None,
        *,
        failure_stage: str | None = None,
    ) -> _RunGate:
        return _RunGate(
            ok=False,
            rejection_reason=rejection,
            code=code,
            message=message,
            detail=dict(detail or {}),
            category=category,
            stored_protocol=stored_protocol,
            aggregate=aggregate,
            eval_set=stored_eval,
            measurement_origin=origin,
            failure_stage=failure_stage,
        )

    # --- simulated origins are never eligible -------------------------------
    metadata = aggregate_record.get("metric_metadata") if aggregate_record else None
    metadata_simulated = bool(metadata.get("simulated")) if isinstance(metadata, dict) else False
    if simulated or metadata_simulated:
        return blocked(
            "simulated_origin",
            "simulated_origin",
            "run_eligibility",
            "simulated measurements can never participate in formal calibration",
            {
                "run_simulated": bool(run.get("simulated")),
                "run_origin": run.get("origin"),
                "metric_metadata_simulated": metadata_simulated,
            },
        )

    # --- run status / verdict -------------------------------------------------
    status = run.get("status")
    outcome = run.get("outcome")
    if status != "complete":
        code = "run_partial" if status == "partial" else "run_not_complete"
        return blocked(
            code,
            "failed_run",
            "run_eligibility",
            f"run status is {status!r}; only complete runs are eligible",
            {
                "status": status,
                "outcome": outcome,
                "failure_stage": run.get("failure_stage"),
                "limit_reasons": run.get("limit_reasons") or [],
            },
            failure_stage="status",
        )
    if outcome != "pass":
        if outcome in ("unknown", "not_evaluated", None):
            code = "verdict_unknown"
        else:
            code = "verdict_not_pass"
        return blocked(
            code,
            "failed_run",
            "run_eligibility",
            f"run outcome is {outcome!r}; only verdict=pass runs are eligible",
            {"status": status, "outcome": outcome, "verdict_outcome": outcome},
            failure_stage="verdict",
        )

    # --- aggregate provenance -------------------------------------------------
    if aggregate_record is None:
        return blocked(
            "aggregate_missing",
            "other",
            "traceability",
            "run has no stored aggregate/verdict",
            {"run_id": run_id},
            failure_stage="aggregate",
        )
    raw_aggregate = aggregate_record.get("aggregate")
    try:
        aggregate = AggregateMetrics.model_validate(raw_aggregate)
    except (ValidationError, TypeError, ValueError) as exc:
        return blocked(
            "aggregate_invalid",
            "other",
            "traceability",
            "stored aggregate failed contract validation",
            {"error": type(exc).__name__},
        )
    try:
        aggregate_digest = "sha256:" + _sha256(_canonical_json(raw_aggregate))
    except (TypeError, ValueError):
        return blocked(
            "aggregate_invalid",
            "other",
            "traceability",
            "stored aggregate is not canonical JSON",
            {},
        )
    if aggregate_digest != aggregate_record.get("aggregate_sha256"):
        return blocked(
            "aggregate_digest_mismatch",
            "other",
            "traceability",
            "stored aggregate does not match its recorded digest",
            {"run_id": run_id},
        )
    verdict = aggregate_record.get("verdict")
    verdict_outcome = verdict.get("outcome") if isinstance(verdict, dict) else None
    if verdict_outcome != "pass":
        code = "verdict_unknown" if verdict_outcome in ("unknown", None) else "verdict_not_pass"
        return blocked(
            code,
            "failed_run",
            "run_eligibility",
            f"stored verdict outcome is {verdict_outcome!r}; only pass is eligible",
            {"verdict_outcome": verdict_outcome},
            failure_stage="verdict",
        )

    observations = benchmark_store.get_observations(path, run_id)
    if not observations:
        return blocked(
            "observations_missing",
            "other",
            "traceability",
            "run has no stored raw observations",
            {"run_id": run_id},
            failure_stage="observations",
        )

    # --- manifest traceability ------------------------------------------------
    manifest_payload = run.get("manifest")
    if not isinstance(manifest_payload, dict):
        return blocked(
            "manifest_missing",
            "other",
            "traceability",
            "run manifest is missing",
            {"run_id": run_id},
        )
    try:
        manifest = RunManifest.model_validate(manifest_payload)
    except (ValidationError, TypeError, ValueError) as exc:
        return blocked(
            "manifest_invalid",
            "other",
            "traceability",
            "run manifest failed contract validation",
            {"error": type(exc).__name__},
        )
    manifest_mismatches: list[str] = []
    if manifest.run_id != run_id:
        manifest_mismatches.append("run_id")
    if manifest.trace_id != run.get("trace_id"):
        manifest_mismatches.append("trace_id")
    if manifest.protocol_id != run.get("protocol_id") or manifest.protocol_version != run.get(
        "protocol_version"
    ):
        manifest_mismatches.append("protocol")
    if manifest.candidate_id != run.get("candidate_id"):
        manifest_mismatches.append("candidate_id")
    if manifest.eval_set_id != run.get("eval_set_id") or manifest.eval_set_version != run.get(
        "eval_set_version"
    ):
        manifest_mismatches.append("eval_set")
    if manifest_mismatches:
        return blocked(
            "manifest_inconsistent",
            "other",
            "traceability",
            "run manifest does not match the stored run identity",
            {"fields": manifest_mismatches},
        )

    # --- protocol snapshot identity and comparability -------------------------
    protocol_payload = run.get("protocol_snapshot")
    if not isinstance(protocol_payload, dict):
        return blocked(
            "protocol_snapshot_missing",
            "other",
            "traceability",
            "run has no stored protocol snapshot",
            {"run_id": run_id},
        )
    try:
        stored_protocol = BenchmarkProtocol.model_validate(protocol_payload)
    except (ValidationError, TypeError, ValueError) as exc:
        return blocked(
            "protocol_snapshot_invalid",
            "other",
            "traceability",
            "stored protocol snapshot failed contract validation",
            {"error": type(exc).__name__},
        )
    if (
        stored_protocol.protocol_id != protocol.protocol_id
        or stored_protocol.protocol_version != protocol.protocol_version
    ):
        return blocked(
            "protocol_version_mismatch",
            "version_mismatch",
            "comparability",
            "measured protocol identity/version differs from the current estimate protocol",
            {
                "measured_protocol_id": stored_protocol.protocol_id,
                "measured_protocol_version": stored_protocol.protocol_version,
                "current_protocol_id": protocol.protocol_id,
                "current_protocol_version": protocol.protocol_version,
            },
        )
    stored_doc = stored_protocol.model_dump(mode="json")
    current_doc = protocol.model_dump(mode="json")
    if _canonical_json(stored_doc) != _canonical_json(current_doc):
        changed = _diff_documents(current_doc, stored_doc)
        return blocked(
            "protocol_content_mismatch",
            "unmet_comparability",
            "comparability",
            "candidate/hardware/model/params/load/metric definitions or units differ "
            "from the current estimate conditions",
            {"changed_fields": changed},
        )

    # --- eval set snapshot / identity -----------------------------------------
    eval_payload = run.get("eval_set_snapshot")
    if not isinstance(eval_payload, dict):
        return blocked(
            "eval_set_snapshot_missing",
            "other",
            "traceability",
            "run has no stored eval-set snapshot",
            {"run_id": run_id},
        )
    try:
        stored_eval = EvalSet.model_validate(eval_payload)
        validate_eval_set_against_protocol(stored_eval, stored_protocol)
    except BenchmarkContractError as exc:
        return blocked(
            "eval_set_invalid",
            "unmet_comparability",
            "comparability",
            "stored eval set is invalid or inconsistent with the protocol",
            {"contract_code": exc.code},
        )
    except (ValidationError, TypeError, ValueError) as exc:
        return blocked(
            "eval_set_snapshot_invalid",
            "other",
            "traceability",
            "stored eval-set snapshot failed contract validation",
            {"error": type(exc).__name__},
        )
    if eval_set is not None:
        current_eval_doc = eval_set.model_dump(mode="json")
        if _canonical_json(eval_set.model_dump(mode="json")) != _canonical_json(
            stored_eval.model_dump(mode="json")
        ) or eval_set_content_digest(eval_set) != eval_set_content_digest(stored_eval):
            return blocked(
                "eval_set_mismatch",
                "unmet_comparability",
                "comparability",
                "current eval set differs from the measured eval set",
                {
                    "measured_eval_set_id": stored_eval.eval_set_id,
                    "measured_eval_set_version": stored_eval.eval_set_version,
                    "current_eval_set_id": eval_set.eval_set_id,
                    "current_eval_set_version": eval_set.eval_set_version,
                    "changed_fields": _diff_documents(current_eval_doc, stored_eval.model_dump(mode="json")),
                },
            )
    else:
        current_eval_doc = None

    # --- stale run checks ------------------------------------------------------
    finished_at_raw = run.get("finished_at")
    finished_at = _parse_utc(finished_at_raw, field_name="finished_at") if finished_at_raw else None
    if require_finished_after is not None:
        if finished_at is None or finished_at < require_finished_after:
            return blocked(
                "run_older_than_required",
                "stale_run",
                "staleness",
                "run finished before the required measurement date",
                {
                    "finished_at": finished_at_raw,
                    "require_finished_after": require_finished_after.isoformat(),
                },
            )
    try:
        with open_connection(path) as connection:
            rows = connection.execute(
                "SELECT run_id, protocol_snapshot_json, finished_at FROM benchmark_runs "
                "WHERE candidate_id = ? AND origin = 'external_real' AND simulated = 0 "
                "AND status = 'complete' AND outcome = 'pass' AND run_id <> ?",
                (run.get("candidate_id"), run_id),
            ).fetchall()
    except Exception:  # pragma: no cover - defensive; never fail open
        rows = []
    current_protocol_canonical = _canonical_json(current_doc)
    newer_ids: list[str] = []
    for row in rows:
        try:
            other_protocol = json.loads(row["protocol_snapshot_json"])
        except (TypeError, ValueError):
            continue
        if _canonical_json(other_protocol) != current_protocol_canonical:
            continue
        other_finished = None
        if row["finished_at"]:
            try:
                other_finished = _parse_utc(row["finished_at"], field_name="finished_at")
            except CalibrationError:
                other_finished = None
        if finished_at is not None and other_finished is not None and other_finished > finished_at:
            newer_ids.append(str(row["run_id"]))
    if newer_ids:
        return blocked(
            "newer_qualified_run_exists",
            "stale_run",
            "staleness",
            "a newer qualified real run exists under the same comparable conditions",
            {"newer_run_ids": sorted(newer_ids), "finished_at": finished_at_raw},
        )

    return _gate_ok(stored_protocol, aggregate, stored_eval, origin)


# ---------------------------------------------------------------------------
# Measurement lookup
# ---------------------------------------------------------------------------
_LATENCY_FIELDS = {
    "first_token_latency": "first_token_latency",
    "full_answer_latency": "full_answer_latency",
    "queue_latency": "queue_latency",
    "residency_latency": "residency_latency",
    "retrieval_latency": "retrieval_latency",
}
_LATENCY_STATS = ("mean", "p50", "p95", "p99", "min", "max")
_SCALAR_METRICS = (
    "success_rate",
    "failure_rate",
    "invalid_ratio",
    "throughput",
    "cost_per_successful_task",
    "cost_per_request",
)


@dataclass
class _MeasurementLookup:
    measured: MetricValue | None
    error_code: str | None
    message: str
    detail: dict[str, Any] = field(default_factory=dict)


def _extract_measurement(
    entry: MetricMappingEntry, aggregate: AggregateMetrics | None
) -> _MeasurementLookup:
    name = entry.benchmark_metric
    statistic = entry.aggregate_statistic
    if aggregate is None:
        return _MeasurementLookup(None, "aggregate_unavailable", "no aggregate is available", {})
    if name in _LATENCY_FIELDS:
        summary = getattr(aggregate, _LATENCY_FIELDS[name], None)
        if summary is None:
            return _MeasurementLookup(
                None,
                "metric_not_found",
                f"latency metric {name!r} is not present in the aggregate",
                {"benchmark_metric": name},
            )
        if statistic not in _LATENCY_STATS:
            return _MeasurementLookup(
                None,
                "statistic_not_applicable",
                f"statistic {statistic!r} does not apply to latency metric {name!r}",
                {"benchmark_metric": name, "statistic": statistic},
            )
        return _MeasurementLookup(getattr(summary, statistic), None, "ok")
    if name in _SCALAR_METRICS:
        if statistic not in ("value", "mean") and not (
            name == "success_rate" and statistic == "success_rate"
        ):
            return _MeasurementLookup(
                None,
                "statistic_not_applicable",
                f"statistic {statistic!r} does not apply to scalar metric {name!r}",
                {"benchmark_metric": name, "statistic": statistic},
            )
        value = getattr(aggregate, name, None)
        if value is None:
            return _MeasurementLookup(
                None,
                "metric_not_found",
                f"scalar metric {name!r} is not present in the aggregate",
                {"benchmark_metric": name},
            )
        return _MeasurementLookup(value, None, "ok")
    for attribute in ("retrieval_metrics", "answer_metrics"):
        matches = [item for item in getattr(aggregate, attribute) if item.metric_name == name]
        if not matches:
            continue
        if statistic not in ("value", "mean"):
            return _MeasurementLookup(
                None,
                "statistic_not_applicable",
                f"statistic {statistic!r} does not apply to named metric {name!r}",
                {"benchmark_metric": name, "statistic": statistic},
            )
        distinct = {
            (
                item.value.value_status.value,
                item.value.value,
                item.value.unit,
            )
            for item in matches
        }
        if len(distinct) > 1:
            return _MeasurementLookup(
                None,
                "metric_ambiguous_multiple_k",
                f"metric {name!r} appears with different values/k; the mapping cannot "
                "identify which measurement to use",
                {"benchmark_metric": name, "k_values": sorted(item.k for item in matches if item.k is not None)},
            )
        return _MeasurementLookup(matches[0].value, None, "ok")
    return _MeasurementLookup(
        None,
        "metric_not_found",
        f"metric {name!r} is not defined in the stored aggregate",
        {"benchmark_metric": name},
    )


# ---------------------------------------------------------------------------
# Structured reason categories
# ---------------------------------------------------------------------------
_REJECTION_BY_CODE: dict[str, str] = {
    "simulated_origin": "simulated_origin",
    "run_not_complete": "failed_run",
    "run_partial": "failed_run",
    "verdict_not_pass": "failed_run",
    "verdict_unknown": "failed_run",
    "aggregate_missing": "other",
    "aggregate_invalid": "other",
    "aggregate_digest_mismatch": "other",
    "observations_missing": "other",
    "manifest_missing": "other",
    "manifest_invalid": "other",
    "manifest_inconsistent": "other",
    "protocol_snapshot_missing": "other",
    "protocol_snapshot_invalid": "other",
    "eval_set_snapshot_missing": "other",
    "eval_set_snapshot_invalid": "other",
    "protocol_version_mismatch": "version_mismatch",
    "eval_set_mismatch": "unmet_comparability",
    "eval_set_invalid": "unmet_comparability",
    "protocol_content_mismatch": "unmet_comparability",
    "run_older_than_required": "stale_run",
    "newer_qualified_run_exists": "stale_run",
    "required_condition_unmet": "unmet_comparability",
    "measurement_unit_mismatch": "unmet_comparability",
    "cost_currency_mismatch": "unmet_comparability",
    "measurement_value_unknown": "unknown_measurement",
    "metric_not_found": "unknown_measurement",
    "metric_ambiguous_multiple_k": "unknown_measurement",
    "statistic_not_applicable": "unknown_measurement",
    "aggregate_unavailable": "unknown_measurement",
}

_CATEGORY_BY_CODE: dict[str, str] = {
    "simulated_origin": "run_eligibility",
    "run_not_complete": "run_eligibility",
    "run_partial": "run_eligibility",
    "verdict_not_pass": "run_eligibility",
    "verdict_unknown": "run_eligibility",
    "aggregate_missing": "traceability",
    "aggregate_invalid": "traceability",
    "aggregate_digest_mismatch": "traceability",
    "observations_missing": "traceability",
    "manifest_missing": "traceability",
    "manifest_invalid": "traceability",
    "manifest_inconsistent": "traceability",
    "protocol_snapshot_missing": "traceability",
    "protocol_snapshot_invalid": "traceability",
    "eval_set_snapshot_missing": "traceability",
    "eval_set_snapshot_invalid": "traceability",
    "protocol_version_mismatch": "comparability",
    "protocol_content_mismatch": "comparability",
    "eval_set_mismatch": "comparability",
    "eval_set_invalid": "comparability",
    "run_older_than_required": "staleness",
    "newer_qualified_run_exists": "staleness",
    "required_condition_unmet": "comparability",
    "measurement_unit_mismatch": "comparability",
    "cost_currency_mismatch": "comparability",
    "estimate_unit_mismatch": "comparability",
    "estimate_field_not_estimated": "mapping",
    "metric_not_found": "measurement",
    "metric_ambiguous_multiple_k": "measurement",
    "statistic_not_applicable": "measurement",
    "measurement_value_unknown": "measurement",
    "aggregate_unavailable": "measurement",
}


def _reason(
    code: str,
    message: str,
    *,
    category: str | None = None,
    entry: MetricMappingEntry | None = None,
    detail: Mapping[str, Any] | None = None,
) -> CalibrationReason:
    return CalibrationReason(
        code=code,
        category=category or _CATEGORY_BY_CODE.get(code, "other"),
        message=message,
        estimate_field=entry.estimate_field if entry is not None else None,
        entry_id=entry.entry_id if entry is not None else None,
        detail=dict(detail or {}),
    )


# ---------------------------------------------------------------------------
# Score evidence recalibration
# ---------------------------------------------------------------------------
_DOMAIN_TO_DIMENSION = {
    "latency": PreferenceDimension.LATENCY,
    "quality": PreferenceDimension.QUALITY,
    "cost": PreferenceDimension.COST,
}


@dataclass
class _CalibratedContribution:
    key: tuple[Any, Any]
    dimension: PreferenceDimension
    score: float | None
    basis: str
    sources: tuple[str, ...]
    assumptions: tuple[str, ...]
    confidence: Confidence
    entry: MetricMappingEntry
    record: CalibrationRecord


def _resolve_score_target(
    score_targets: Mapping[str, Any] | None, entry: MetricMappingEntry
) -> float | None:
    if not score_targets:
        return None
    raw = None
    if entry.estimate_field in score_targets:
        raw = score_targets[entry.estimate_field]
    elif entry.estimate_domain in score_targets:
        raw = score_targets[entry.estimate_domain]
    if raw is None:
        return None
    value = _float(raw)
    if value is None or value <= 0:
        raise CalibrationError(
            "invalid_score_target",
            f"score target for {entry.estimate_field!r} must be a positive number",
        )
    return value


def _build_evidence(
    context: Mapping[str, Any],
    *,
    target_template_id: str,
    applied_pairs: Sequence[tuple[CalibrationRecord, MetricMappingEntry, float]],
    score_targets: Mapping[str, Any] | None,
    run_id: str,
    trace_id: str,
    baseline_report_id: str,
) -> tuple[
    dict[tuple[Any, Any], Any],
    list[dict[str, Any]],
    list[str],
]:
    from app.services.scoring_engine import DimensionEvidence

    existing = dict(context.get("score_evidence") or {})
    updated = dict(existing)
    contributions: list[_CalibratedContribution] = []
    for record, entry, measured_value in applied_pairs:
        dimension = _DOMAIN_TO_DIMENSION.get(entry.estimate_domain)
        if dimension is None:
            # throughput / capacity are not soft-score dimensions; they stay
            # recorded in the estimate version only.
            continue
        target = _resolve_score_target(score_targets, entry)
        lower_is_better = entry.estimate_domain in ("latency", "cost")
        if target is not None:
            if lower_is_better:
                score = 1.0 if measured_value <= 0 else _clamp01(target / measured_value)
            else:
                score = _clamp01(measured_value / target)
            confidence = Confidence.HIGH
        elif entry.estimate_domain == "quality" and entry.estimate_unit in ("ratio", "percent"):
            ratio = measured_value / 100.0 if entry.estimate_unit == "percent" else measured_value
            score = _clamp01(ratio)
            confidence = Confidence.MEDIUM
        else:
            score = None
            confidence = Confidence.LOW
        basis = (
            f"calibrated from qualified real run {run_id} (trace {trace_id}) "
            f"via calibration {record.calibration_id} (mapping {entry.entry_id} "
            f"version {record.mapping_version}); measured {entry.benchmark_metric}="
            f"{measured_value} {entry.estimate_unit}; target={target!r}; "
            f"direction={'lower_is_better' if lower_is_better else 'higher_is_better'}"
        )
        sources = (
            f"run:{run_id}",
            f"trace:{trace_id}",
            f"calibration:{record.calibration_id}",
            f"baseline_report:{baseline_report_id}",
        )
        assumptions = (
            f"direct substitution of measured value into estimate field {entry.estimate_field}",
        )
        contributions.append(
            _CalibratedContribution(
                key=(target_template_id, dimension),
                dimension=dimension,
                score=score,
                basis=basis,
                sources=sources,
                assumptions=assumptions,
                confidence=confidence,
                entry=entry,
                record=record,
            )
        )

    # Group contributions by (template, dimension), matching existing keys by
    # semantic value regardless of whether the key holds an enum or a string.
    grouped: dict[tuple[str, str], list[_CalibratedContribution]] = {}
    for contribution in contributions:
        grouped.setdefault(
            (contribution.key[0], contribution.dimension.value), []
        ).append(contribution)

    confidence_order = {Confidence.LOW: 0, Confidence.MEDIUM: 1, Confidence.HIGH: 2}
    entries_out: list[dict[str, Any]] = []
    dimensions_out: list[str] = []
    for (template_id, dimension_value), group in sorted(grouped.items()):
        dimension = PreferenceDimension(dimension_value)
        existing_key = None
        existing_evidence: DimensionEvidence | None = None
        for key, evidence in updated.items():
            if str(_enum_value(key[0])) == template_id and _dimension_value(key[1]) == dimension_value:
                existing_key = key
                existing_evidence = evidence
                break
        all_scores: list[float] = []
        all_sources: list[str] = []
        all_assumptions: list[str] = []
        bases: list[str] = []
        confidences: list[Confidence] = []
        any_unknown = False
        if existing_evidence is not None:
            if existing_evidence.score is None:
                any_unknown = True
            else:
                all_scores.append(float(existing_evidence.score))
            all_sources.extend(existing_evidence.sources)
            all_assumptions.extend(existing_evidence.assumptions)
            bases.append(f"baseline evidence: {existing_evidence.basis}")
            confidences.append(existing_evidence.confidence)
        for contribution in group:
            if contribution.score is None:
                any_unknown = True
            else:
                all_scores.append(contribution.score)
            all_sources.extend(contribution.sources)
            all_assumptions.extend(contribution.assumptions)
            bases.append(contribution.basis)
            confidences.append(contribution.confidence)
        combined_score = min(all_scores) if all_scores else None
        if combined_score is None:
            combined_confidence = Confidence.LOW
        else:
            combined_confidence = (
                Confidence.LOW
                if any_unknown
                else min(confidences, key=lambda item: confidence_order[item])
            )
        if len(group) > 1 or existing_evidence is not None:
            all_assumptions.append(
                "combined conservatively: minimum known calibrated score, sources merged"
            )
        evidence = DimensionEvidence(
            score=combined_score,
            basis=" | ".join(bases)[:1000],
            sources=tuple(dict.fromkeys(item for item in all_sources if item)),
            assumptions=tuple(dict.fromkeys(item for item in all_assumptions if item))[:50],
            confidence=combined_confidence,
        )
        combined_key = existing_key if existing_key is not None else (template_id, dimension)
        updated[combined_key] = evidence
        dimensions_out.append(f"{template_id}:{dimension_value}")
        entries_out.append(
            {
                "architecture_id": template_id,
                "dimension": dimension_value,
                "score": evidence.score,
                "basis": evidence.basis,
                "sources": list(evidence.sources),
                "assumptions": list(evidence.assumptions),
                "confidence": _enum_value(evidence.confidence),
                "calibration_ids": sorted(
                    {contribution.record.calibration_id for contribution in group}
                ),
                "estimate_fields": sorted({contribution.entry.estimate_field for contribution in group}),
            }
        )

    return updated, entries_out, dimensions_out


# ---------------------------------------------------------------------------
# Persisting the new report (new immutable object; old rows untouched)
# ---------------------------------------------------------------------------
def _persist_calibrated_report(
    path: Path,
    *,
    report: Any,
    recommendation: Any,
    trace: Any,
    version_id: str,
    trace_id: str,
    now_iso: str,
) -> None:
    from app.db.connection import open_connection
    from app.services.recommendation_store import _INSERT_RECOMMENDATION_SQL
    from app.services.report_store import (
        _INSERT_REPORT_SQL,
        _INSERT_SNAPSHOT_SQL,
        _canonical_json,
        _snapshot_rows,
        report_digest,
    )

    report_json = _canonical_json(report.model_dump(mode="json"))
    recommendation_json = _canonical_json(recommendation.model_dump(mode="json"))
    trace_json = _canonical_json(trace.model_dump(mode="json"))
    digest = report_digest(report)
    with open_connection(path) as connection:
        existing = connection.execute(
            "SELECT report_id FROM reports WHERE report_id = ?", (report.id,)
        ).fetchone()
        if existing is not None:
            raise CalibrationError(
                "calibrated_report_exists",
                f"report id {report.id!r} already exists; refusing to overwrite",
            )
        existing_recommendation = connection.execute(
            "SELECT recommendation_json FROM recommendations "
            "WHERE recommendation_id = ?",
            (recommendation.id,),
        ).fetchone()
        if existing_recommendation is not None:
            if (
                existing_recommendation["recommendation_json"]
                != recommendation_json
            ):
                raise CalibrationError(
                    "calibrated_recommendation_exists",
                    f"recommendation id {recommendation.id!r} already exists "
                    "with a different payload; refusing to overwrite",
                )
        else:
            connection.execute(
                _INSERT_RECOMMENDATION_SQL,
                (
                    recommendation.id,
                    trace_id,
                    recommendation.schema_version,
                    recommendation.status.value,
                    recommendation_json,
                    trace_json,
                    recommendation.created_at.isoformat(),
                    now_iso,
                ),
            )
        connection.execute(
            _INSERT_REPORT_SQL,
            (
                report.id,
                recommendation.id,
                trace_id,
                report.status.value,
                report.input_snapshot.snapshot_id,
                report.input_snapshot.canonical_sha256,
                f"calibration:{version_id}",
                None,
                report_json,
                recommendation_json,
                trace_json,
                digest,
                report.created_at.isoformat(),
                now_iso,
            ),
        )
        for row in _snapshot_rows(report):
            connection.execute(_INSERT_SNAPSHOT_SQL, row)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def _coerce_baseline(
    baseline_estimates: Mapping[str, EstimateValue | Mapping[str, Any]]
) -> dict[str, EstimateValue]:
    result: dict[str, EstimateValue] = {}
    for field_name, value in baseline_estimates.items():
        if not isinstance(field_name, str) or not field_name.strip():
            raise CalibrationError("invalid_estimate_field", "estimate field names must be non-empty strings")
        if field_name in result:
            raise CalibrationError("duplicate_estimate_field", f"duplicate estimate field {field_name!r}")
        try:
            result[field_name] = (
                value if isinstance(value, EstimateValue) else EstimateValue.model_validate(value)
            )
        except (ValidationError, TypeError, ValueError) as exc:
            raise CalibrationError(
                "invalid_estimate_value", f"invalid estimate for {field_name!r}"
            ) from exc
    return result


def apply_calibration(
    db_path: str | Path | Any,
    *,
    mapping: MetricToEstimateMapping | Mapping[str, Any],
    protocol: BenchmarkProtocol | Mapping[str, Any],
    run_id: str,
    baseline_report_id: str,
    baseline_estimates: Mapping[str, EstimateValue | Mapping[str, Any]],
    eval_set: EvalSet | Mapping[str, Any] | None = None,
    target_template_id: str | None = None,
    score_targets: Mapping[str, Any] | None = None,
    created_at: datetime | str | None = None,
    require_finished_after: datetime | str | None = None,
    version_id: str | None = None,
) -> CalibrationOutcome:
    """Apply a qualified real measurement run as a *new* calibration version.

    A rejection never raises for measurement reasons: it persists a
    ``needs_new_test`` version that keeps the baseline estimates unchanged and
    returns structured reasons.  Structural misuse (unknown run, missing
    baseline report, unknown target template, contract violation of our own
    output) raises :class:`CalibrationError` (fail closed).
    """
    from app.db.connection import open_connection
    from app.services import benchmark_store
    from app.services.benchmark_contracts import (
        BenchmarkContractError,
        evaluate_condition_checks,
        validate_calibration_record_against_mapping,
    )
    from app.services.report_store import get_report_record, load_report_context
    from app.services.recompute import recompute_report

    if not isinstance(run_id, str) or not run_id.strip():
        raise CalibrationError("invalid_run_id", "run_id must be a non-empty string")
    if not isinstance(baseline_report_id, str) or not baseline_report_id.strip():
        raise CalibrationError(
            "invalid_baseline_report_id", "baseline_report_id must be a non-empty string"
        )
    try:
        mapping_model = (
            mapping
            if isinstance(mapping, MetricToEstimateMapping)
            else MetricToEstimateMapping.model_validate(mapping)
        )
    except (ValidationError, TypeError, ValueError) as exc:
        raise CalibrationError("invalid_mapping", "mapping failed contract validation") from exc
    try:
        protocol_model = (
            protocol
            if isinstance(protocol, BenchmarkProtocol)
            else BenchmarkProtocol.model_validate(protocol)
        )
    except (ValidationError, TypeError, ValueError) as exc:
        raise CalibrationError("invalid_protocol", "protocol failed contract validation") from exc
    eval_set_model: EvalSet | None = None
    if eval_set is not None:
        try:
            eval_set_model = (
                eval_set if isinstance(eval_set, EvalSet) else EvalSet.model_validate(eval_set)
            )
        except (ValidationError, TypeError, ValueError) as exc:
            raise CalibrationError("invalid_eval_set", "eval_set failed contract validation") from exc

    created = _parse_utc(created_at, field_name="created_at") or _utcnow()
    required_after = _parse_utc(require_finished_after, field_name="require_finished_after")
    baseline = _coerce_baseline(baseline_estimates)
    version = version_id or f"calver-{uuid.uuid4().hex[:24]}"
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$", version):
        raise CalibrationError("invalid_version_id", "version_id is not a valid artifact id")

    path = _init_db(db_path)
    with open_connection(path) as connection:
        existing_version = connection.execute(
            "SELECT version_id FROM benchmark_calibration_versions WHERE version_id = ?",
            (version,),
        ).fetchone()
    if existing_version is not None:
        raise CalibrationError(
            "calibration_version_exists",
            f"calibration version {version!r} already exists; versions are append-only",
        )

    run = benchmark_store.get_run(path, run_id)
    if run is None:
        raise CalibrationError("run_not_found", f"benchmark run not found: {run_id!r}")
    baseline_record = get_report_record(path, baseline_report_id)
    if baseline_record is None:
        raise CalibrationError(
            "baseline_report_not_found",
            f"baseline report not found: {baseline_report_id!r}",
        )

    gate = _evaluate_run_gate(
        path,
        run,
        run_id=run_id,
        protocol=protocol_model,
        eval_set=eval_set_model,
        require_finished_after=required_after,
    )
    run_trace_id = str(run.get("trace_id") or "")

    reasons: list[CalibrationReason] = []
    records: list[CalibrationRecord] = []
    applied_pairs: list[tuple[CalibrationRecord, MetricMappingEntry, float]] = []
    applied_estimates: dict[str, EstimateValue] = {}
    applied_fields: list[str] = []
    rejected_fields: list[str] = []
    replacement_reasons: dict[str, str] = {}

    for entry in mapping_model.entries:
        previous = baseline.get(entry.estimate_field)
        if previous is None:
            reasons.append(
                _reason(
                    "estimate_field_not_estimated",
                    f"baseline has no estimate for mapped field {entry.estimate_field!r}; "
                    "it is not invented or overwritten",
                    entry=entry,
                    detail={"baseline_fields": sorted(baseline)},
                )
            )
            rejected_fields.append(entry.estimate_field)
            replacement_reasons[entry.estimate_field] = "estimate_field_not_estimated"
            records.append(
                CalibrationRecord(
                    calibration_id=f"cal-{uuid.uuid4().hex[:20]}",
                    mapping_id=mapping_model.mapping_id,
                    mapping_version=mapping_model.mapping_version,
                    entry_id=entry.entry_id,
                    estimate_field=entry.estimate_field,
                    run_id=run_id,
                    trace_id=run_trace_id,
                    origin=gate.measurement_origin,
                    previous_estimate=EstimateValue(
                        value_status=ValueStatus.UNKNOWN,
                        lower=None,
                        upper=None,
                        unit=entry.estimate_unit,
                    ),
                    measured=MetricValue(
                        value_status=ValueStatus.UNKNOWN,
                        value=None,
                        unit=entry.estimate_unit,
                    ),
                    condition_checks=[],
                    applied=False,
                    rejection_reason="other",
                    rejection_detail=(
                        f"estimate_field_not_estimated: baseline has no estimate for "
                        f"mapped field {entry.estimate_field!r}; it is not invented or overwritten"
                    )[:1000],
                    applied_at=None,
                    new_estimate=None,
                    notes=[
                        "baseline has no estimate for this mapped field; estimate preserved "
                        "and a new test is required before calibration"
                    ],
                )
            )
            continue
        if previous.unit != entry.estimate_unit:
            reasons.append(
                _reason(
                    "estimate_unit_mismatch",
                    f"previous estimate unit {previous.unit!r} differs from mapping "
                    f"estimate unit {entry.estimate_unit!r}; estimate preserved",
                    entry=entry,
                    detail={
                        "previous_unit": previous.unit,
                        "mapping_estimate_unit": entry.estimate_unit,
                    },
                )
            )
            rejected_fields.append(entry.estimate_field)
            replacement_reasons[entry.estimate_field] = "estimate_unit_mismatch"
            continue

        lookup = _extract_measurement(entry, gate.aggregate)
        condition_checks: list[Any] = []
        condition_error: str | None = None
        if gate.stored_protocol is not None:
            try:
                condition_checks = evaluate_condition_checks(entry, gate.stored_protocol)
            except BenchmarkContractError as exc:
                condition_error = exc.code
                condition_checks = []
        measured = lookup.measured
        rejection_reason: str | None = None
        code: str | None = None
        message: str = ""
        detail: dict[str, Any] = dict(lookup.detail)
        rejection_detail: str | None = None

        if not gate.ok:
            code = gate.code or "other"
            rejection_reason = gate.rejection_reason or _REJECTION_BY_CODE.get(code, "other")
            message = gate.message or "run is not eligible for calibration"
            detail = {**gate.detail, **detail}
            rejection_detail = f"{code}: {message}"
        elif condition_error is not None:
            code = "condition_evaluation_failed"
            rejection_reason = "unmet_comparability"
            message = f"required comparability conditions could not be evaluated ({condition_error})"
            rejection_detail = f"{code}: {message}"
        elif lookup.error_code is not None:
            code = lookup.error_code
            rejection_reason = _REJECTION_BY_CODE.get(code, "unknown_measurement")
            message = lookup.message
            rejection_detail = f"{code}: {message}"
        elif measured is None or measured.value_status is not ValueStatus.KNOWN or measured.value is None:
            code = "measurement_value_unknown"
            rejection_reason = "unknown_measurement"
            message = "measured value is unknown; the estimate is preserved"
            rejection_detail = f"{code}: {message}"
        elif measured.unit != entry.estimate_unit:
            code = "measurement_unit_mismatch"
            rejection_reason = "unmet_comparability"
            message = (
                f"measured unit {measured.unit!r} differs from mapping estimate unit "
                f"{entry.estimate_unit!r}; the estimate is preserved"
            )
            detail = {
                **detail,
                "measured_unit": measured.unit,
                "mapping_estimate_unit": entry.estimate_unit,
                "measured_value": measured.value,
            }
            rejection_detail = f"{code}: {message}"
        elif entry.estimate_domain == "cost" and not _currency_matches(
            gate.aggregate.currency if gate.aggregate is not None else None, previous.currency
        ):
            code = "cost_currency_mismatch"
            rejection_reason = "unmet_comparability"
            message = (
                "measured cost currency differs from (or is missing against) the previous "
                "estimate currency; the estimate is preserved"
            )
            detail = {
                **detail,
                "previous_currency": previous.currency.model_dump(mode="json")
                if previous.currency is not None
                else None,
                "measured_currency": gate.aggregate.currency.model_dump(mode="json")
                if gate.aggregate is not None and gate.aggregate.currency is not None
                else None,
            }
            rejection_detail = f"{code}: {message}"
        else:
            unsatisfied = [check for check in condition_checks if check.satisfied is not True]
            if unsatisfied:
                code = "required_condition_unmet"
                rejection_reason = "unmet_comparability"
                message = (
                    "required comparability conditions are not satisfied: "
                    + ", ".join(check.condition_id for check in unsatisfied)
                )
                detail = {
                    **detail,
                    "unsatisfied_conditions": [check.model_dump(mode="json") for check in unsatisfied],
                }
                rejection_detail = f"{code}: {message}"

        measured_for_record = measured
        if measured_for_record is None or measured_for_record.unit != previous.unit:
            measured_for_record = MetricValue(
                value_status=ValueStatus.UNKNOWN, value=None, unit=previous.unit
            )

        if rejection_reason is None:
            assert measured is not None and measured.value is not None
            value = float(measured.value)
            new_estimate = EstimateValue(
                value_status=ValueStatus.KNOWN,
                lower=value,
                upper=value,
                unit=previous.unit,
                currency=previous.currency,
            )
            record = CalibrationRecord(
                calibration_id=f"cal-{uuid.uuid4().hex[:20]}",
                mapping_id=mapping_model.mapping_id,
                mapping_version=mapping_model.mapping_version,
                entry_id=entry.entry_id,
                estimate_field=entry.estimate_field,
                run_id=run_id,
                trace_id=run_trace_id,
                origin=gate.measurement_origin,
                previous_estimate=previous,
                measured=measured_for_record,
                condition_checks=condition_checks,
                applied=True,
                rejection_reason=None,
                rejection_detail=None,
                applied_at=created,
                new_estimate=new_estimate,
                notes=[
                    f"replaced by qualified real measurement via mapping entry {entry.entry_id} "
                    f"(version {mapping_model.mapping_version})"
                ],
            )
            try:
                validate_calibration_record_against_mapping(
                    record, mapping_model, protocol=gate.stored_protocol
                )
            except BenchmarkContractError as exc:
                raise CalibrationError(
                    "calibration_contract_violation",
                    f"constructed calibration record failed contract validation: {exc.code}",
                ) from exc
            records.append(record)
            applied_pairs.append((record, entry, value))
            applied_estimates[entry.estimate_field] = new_estimate
            applied_fields.append(entry.estimate_field)
            replacement_reasons[entry.estimate_field] = APPLIED_REPLACEMENT_REASON
        else:
            record = CalibrationRecord(
                calibration_id=f"cal-{uuid.uuid4().hex[:20]}",
                mapping_id=mapping_model.mapping_id,
                mapping_version=mapping_model.mapping_version,
                entry_id=entry.entry_id,
                estimate_field=entry.estimate_field,
                run_id=run_id,
                trace_id=run_trace_id,
                origin=gate.measurement_origin,
                previous_estimate=previous,
                measured=measured_for_record,
                condition_checks=condition_checks,
                applied=False,
                rejection_reason=rejection_reason,
                rejection_detail=(rejection_detail or message)[:1000],
                applied_at=None,
                new_estimate=None,
                notes=["estimate preserved; a new test is required before calibration"],
            )
            records.append(record)
            reasons.append(
                _reason(
                    code or "other",
                    message or "measurement rejected",
                    entry=entry,
                    detail=detail,
                )
            )
            rejected_fields.append(entry.estimate_field)
            replacement_reasons[entry.estimate_field] = code or rejection_reason or "other"

    new_estimates: dict[str, EstimateValue] = dict(baseline)
    new_estimates.update(applied_estimates)
    estimate_sources: dict[str, str] = {}
    calibration_by_field = {record.estimate_field: record for record in records}
    for field_name in new_estimates:
        if field_name in applied_estimates:
            estimate_sources[field_name] = f"calibration:{calibration_by_field[field_name].calibration_id}"
        else:
            estimate_sources[field_name] = "baseline"
    preserved_fields = sorted(field_name for field_name in new_estimates if field_name not in applied_estimates)

    recalculation: CalibrationRecalculation | None = None
    new_report_id: str | None = None
    new_recommendation_id: str | None = None
    new_report_for_id: str | None = None

    if applied_pairs:
        if target_template_id is None or not str(target_template_id).strip():
            raise CalibrationError(
                "target_template_required",
                "target_template_id is required when an applied measurement feeds score evidence",
            )
        try:
            context = load_report_context(path, baseline_report_id)
        except Exception as exc:  # noqa: BLE001 - fail closed with stable code
            raise CalibrationError(
                "baseline_context_invalid",
                f"baseline report snapshots cannot be loaded: {type(exc).__name__}",
            ) from exc
        architectures = context.get("architectures")
        if architectures is not None:
            try:
                architectures.get(target_template_id)
            except KeyError as exc:
                raise CalibrationError(
                    "unknown_target_template",
                    f"target template {target_template_id!r} is not present in the pinned catalog",
                ) from exc

        evidence, evidence_entries, calibrated_dimensions = _build_evidence(
            context,
            target_template_id=target_template_id,
            applied_pairs=applied_pairs,
            score_targets=score_targets,
            run_id=run_id,
            trace_id=run_trace_id,
            baseline_report_id=baseline_report_id,
        )

        from app.services.recommendation_engine import build_recommendation
        from app.services.report_engine import build_report

        new_report_id = "rep-" + _sha256(f"{version}|{baseline_report_id}")[:28]
        try:
            result = build_recommendation(
                context["profile"],
                templates=context["architectures"],
                catalogs=context["rule_catalogs"],
                catalog_snapshot=context["engine_catalog_snapshot"],
                workload=context["workload"],
                score_evidence=evidence,
            )
            new_report = build_report(
                context["profile"],
                result,
                rule_catalogs=context["rule_catalogs"],
                architectures=context["architectures"],
                catalogs=context["catalogs"],
                engine_catalog_snapshot=context["engine_catalog_snapshot"],
                workload=context["workload"],
                score_evidence=evidence,
                created_at=created,
                report_id=new_report_id,
            )
        except CalibrationError:
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed
            raise CalibrationError(
                "recalibration_build_failed",
                f"recalculation of recommendation/report failed: {type(exc).__name__}: {exc}",
            ) from exc
        from app.schemas.report import Report as ReportModel
        from app.services.benchmark_provenance import build_calibration_provenance

        try:
            baseline_report = ReportModel.model_validate(context["report"])
            provenance = build_calibration_provenance(
                calibration_version_id=version,
                mapping=mapping_model,
                run_id=run_id,
                run_trace_id=run_trace_id,
                baseline_report=baseline_report,
                baseline_estimates=baseline,
                calibrated_report=new_report,
                records=records,
                replacement_reasons=replacement_reasons,
                target_template_id=target_template_id,
            )
            new_report = new_report.model_copy(update={"provenance": provenance})
            result = replace(
                result,
                recommendation=result.recommendation.model_copy(
                    update={"provenance": provenance}
                ),
            )
        except Exception as exc:  # noqa: BLE001 - fail closed
            raise CalibrationError(
                "recalibration_provenance_failed",
                f"provenance link could not be built for the calibrated report: {type(exc).__name__}: {exc}",
            ) from exc
        new_report_id = new_report.id
        new_recommendation_id = result.recommendation.id

        _persist_calibrated_report(
            path,
            report=new_report,
            recommendation=result.recommendation,
            trace=result.trace,
            version_id=version,
            trace_id=str(context["profile"].trace_id),
            now_iso=_utcnow().isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        )
        comparison = recompute_report(path, new_report.id)
        if comparison.status != "matched":
            raise CalibrationError(
                "recalibration_recompute_mismatch",
                f"fixed recomputation of new report {new_report.id!r} did not match "
                f"({len(comparison.differences)} differences)",
            )
        cost_summary = new_report.cost_summary
        tier_statuses = {tier.tier.value: tier.status.value for tier in new_report.tiers}
        tier_templates = {
            tier.tier.value: (
                tier.solution.architecture_template_id if tier.solution is not None else None
            )
            for tier in new_report.tiers
        }
        recalculation = CalibrationRecalculation(
            baseline_report_id=baseline_report_id,
            new_report_id=new_report.id,
            new_recommendation_id=new_recommendation_id,
            recommendation_status=result.recommendation.status.value,
            tier_statuses=tier_statuses,
            tier_templates=tier_templates,
            calibrated_dimensions=calibrated_dimensions,
            score_evidence_entries=evidence_entries,
            cost_snapshot_id=cost_summary.price_snapshot_id if cost_summary is not None else None,
            cost_status=cost_summary.status.value if cost_summary is not None else None,
            phases_rerun=[
                "resource_and_load_validation",
                "cost_estimation",
                "soft_scoring",
                "three_tier_selection",
                "report_generation",
                "fixed_recompute",
            ],
            recompute_status=comparison.status,
            recompute_report_digest=comparison.report_digest,
            recompute_differences=len(comparison.differences),
            run_id=run_id,
            trace_id=run_trace_id,
            calibration_ids=[record.calibration_id for record, _, _ in applied_pairs],
        )

    outcome_status = "calibrated" if applied_fields else "needs_new_test"
    ledger = CalibrationLedger(
        ledger_id=f"ledger-{version}",
        created_at=created,
        trace_id=run_trace_id or None,
        records=records,
        notes=[
            f"run {run_id} (trace {run_trace_id}) mapped with {mapping_model.mapping_id} "
            f"v{mapping_model.mapping_version}",
            f"applied {len(applied_fields)} field(s); rejected {len(rejected_fields)} field(s)",
            "simulated measurements are never applied",
        ],
    )
    notes: list[str] = [
        f"calibration version {version} created for baseline report {baseline_report_id}",
        f"source run {run_id} (trace {run_trace_id})",
    ]
    if not applied_fields:
        notes.append("no estimate replaced; baseline estimates preserved; new test required")
    version_model = CalibrationEstimateVersion(
        version_id=version,
        created_at=created,
        status=outcome_status,
        run_id=run_id,
        trace_id=run_trace_id,
        mapping_id=mapping_model.mapping_id,
        mapping_version=mapping_model.mapping_version,
        ledger_id=ledger.ledger_id,
        target_template_id=target_template_id,
        baseline_report_id=baseline_report_id,
        baseline_recommendation_id=str(baseline_record["recommendation_id"]),
        calibration_ids=[record.calibration_id for record, _, _ in applied_pairs],
        estimates=new_estimates,
        estimate_sources=estimate_sources,
        applied_fields=applied_fields,
        preserved_fields=preserved_fields,
        rejected_fields=rejected_fields,
        replacement_reasons=replacement_reasons,
        new_report_id=new_report_id,
        new_recommendation_id=new_recommendation_id,
        notes=notes,
    )
    outcome = CalibrationOutcome(
        status=outcome_status,
        run_id=run_id,
        trace_id=run_trace_id,
        mapping_id=mapping_model.mapping_id,
        mapping_version=mapping_model.mapping_version,
        created_at=created,
        ledger=ledger,
        records=records,
        reasons=reasons,
        version=version_model,
        recalculation=recalculation,
    )
    payload_json = _canonical_json(outcome.model_dump(mode="json"))
    payload_sha256 = _sha256(payload_json)
    with open_connection(path) as connection:
        connection.execute(
            _INSERT_CALIBRATION_SQL,
            (
                version_model.version_id,
                CALIBRATION_SCHEMA_VERSION,
                created.isoformat(),
                outcome_status,
                run_id,
                run_trace_id,
                mapping_model.mapping_id,
                mapping_model.mapping_version,
                ledger.ledger_id,
                baseline_report_id,
                version_model.baseline_recommendation_id,
                new_report_id,
                new_recommendation_id,
                target_template_id,
                payload_json,
                payload_sha256,
            ),
        )
    return outcome


def get_calibration_version(
    db_path: str | Path | Any, version_id: str
) -> CalibrationOutcome | None:
    """Read a persisted calibration version, verifying its payload digest."""
    if not isinstance(version_id, str) or not version_id:
        raise CalibrationError("invalid_version_id", "version_id must be a non-empty string")
    path = _init_db(db_path)
    from app.db.connection import open_connection

    with open_connection(path) as connection:
        row = connection.execute(
            "SELECT * FROM benchmark_calibration_versions WHERE version_id = ?",
            (version_id,),
        ).fetchone()
    if row is None:
        return None
    payload_json = row["payload_json"]
    if _sha256(payload_json) != row["payload_sha256"]:
        raise CalibrationError(
            "calibration_payload_corrupt",
            f"calibration version {version_id!r} payload does not match its digest",
        )
    try:
        outcome = CalibrationOutcome.model_validate(json.loads(payload_json))
    except (ValidationError, TypeError, ValueError) as exc:
        raise CalibrationError(
            "calibration_payload_corrupt",
            f"calibration version {version_id!r} payload failed validation",
        ) from exc
    if outcome.version.version_id != version_id or outcome.status != row["status"]:
        raise CalibrationError(
            "calibration_payload_corrupt",
            f"calibration version {version_id!r} payload does not match its row",
        )
    return outcome


def list_calibration_versions(
    db_path: str | Path | Any,
    *,
    run_id: str | None = None,
    baseline_report_id: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """List calibration version summaries (newest first), without payloads."""
    path = _init_db(db_path)
    from app.db.connection import open_connection

    clauses: list[str] = []
    parameters: list[Any] = []
    if run_id is not None:
        clauses.append("run_id = ?")
        parameters.append(run_id)
    if baseline_report_id is not None:
        clauses.append("baseline_report_id = ?")
        parameters.append(baseline_report_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    parameters.append(max(1, int(limit)))
    with open_connection(path) as connection:
        rows = connection.execute(
            "SELECT version_id, created_at, status, run_id, trace_id, baseline_report_id, "
            "new_report_id, new_recommendation_id, target_template_id, mapping_id, "
            "mapping_version, ledger_id FROM benchmark_calibration_versions "
            f"{where} ORDER BY created_at DESC, rowid DESC LIMIT ?",
            parameters,
        ).fetchall()
    return [dict(row) for row in rows]


def get_latest_calibration_version(
    db_path: str | Path | Any, baseline_report_id: str | None = None
) -> CalibrationOutcome | None:
    """Read the newest persisted calibration version (optionally for one baseline report)."""
    versions = list_calibration_versions(
        db_path, baseline_report_id=baseline_report_id, limit=1
    )
    if not versions:
        return None
    return get_calibration_version(db_path, versions[0]["version_id"])
