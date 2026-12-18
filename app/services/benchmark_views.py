"""Read-only views behind the Stage-7 benchmark API and page.

Everything here is pure presentation logic: runs and observations are read
from the append-only benchmark store, calibration versions from the
append-only calibration store and report provenance from the persisted
report.  No function writes, triggers a measurement or opens a network
connection, and no view returns an answer body, raw observation metadata or
credential-like values — only identifiers, metrics, timings and statuses.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

from app.schemas.benchmark import BenchmarkProtocol, EvalSet
from app.services.benchmark_calibration import (
    CalibrationOutcome,
    get_calibration_version,
    list_calibration_versions,
)
from app.services.benchmark_contracts import (
    BenchmarkContractError,
    eval_set_content_digest,
    validate_eval_set_document,
    validate_protocol_document,
)
from app.services.benchmark_metrics import check_comparability
from app.services.benchmark_provenance import classify_estimate_source
from app.services.benchmark_store import (
    get_aggregate,
    get_invalid_samples,
    get_observations,
    get_run,
    list_run_events,
)
from app.services.report_store import get_report_record

__all__ = [
    "RUN_IDENTITY_FIELDS",
    "build_metric_sources",
    "build_report_provenance",
    "build_run_detail",
    "calibration_links",
    "compare_runs",
    "eval_set_from_run",
    "list_observations_view",
    "protocol_from_run",
    "run_summary",
    "safe_observation_view",
]

RUN_IDENTITY_FIELDS: tuple[str, ...] = (
    "run_id",
    "trace_id",
    "protocol_id",
    "protocol_version",
    "eval_set_id",
    "eval_set_version",
    "candidate_id",
    "origin",
    "simulated",
    "status",
    "outcome",
)

_RUN_DETAIL_FIELDS: tuple[str, ...] = (
    "schema_version",
    "eval_set_content_digest",
    "probe_name",
    "probe_version",
    "executor",
    "requests_planned",
    "requests_completed",
    "requests_failed",
    "warmup_requests_completed",
    "started_at",
    "finished_at",
    "created_at",
    "updated_at",
)

_LATENCY_STATS: tuple[str, ...] = ("p50", "p95", "p99", "mean", "min", "max")
_LATENCY_KEYS: tuple[tuple[str, str], ...] = (
    ("queue", "queue_latency"),
    ("first_token", "first_token_latency"),
    ("full_answer", "full_answer_latency"),
    ("residency", "residency_latency"),
    ("retrieval", "retrieval_latency"),
)
_STAGE_KEYS: tuple[str, ...] = (
    "first_char_ms",
    "embedding_ms",
    "rerank_ms",
    "generation_ms",
    "client_total_ms",
    "server_total_ms",
)
_MAX_SAFE_TEXT = 500
_MAX_EVENT_TEXT = 300
_MAX_EVENTS = 100


def _safe_text(value: Any, limit: int = _MAX_SAFE_TEXT) -> str | None:
    """Return printable, bounded text without control characters."""
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch if ch.isprintable() else " " for ch in value).strip()
    if not cleaned:
        return None
    return cleaned[:limit]


def _jsonable(value: Any) -> Any:
    """Convert model objects (if any) to JSON-safe dicts recursively."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def run_identity(run: Mapping[str, Any]) -> dict[str, Any]:
    """Identity subset shared by list items and the detail view."""
    return {field: _jsonable(run.get(field)) for field in RUN_IDENTITY_FIELDS}


def protocol_from_run(
    run: Mapping[str, Any],
) -> tuple[BenchmarkProtocol | None, str | None]:
    """Validate the run's protocol snapshot; return (protocol, error_code)."""
    snapshot = run.get("protocol_snapshot")
    if not isinstance(snapshot, Mapping):
        return None, "protocol_snapshot_missing"
    try:
        return validate_protocol_document(
            dict(snapshot), source="run protocol snapshot"
        ), None
    except BenchmarkContractError:
        return None, "protocol_snapshot_invalid"


def eval_set_from_run(run: Mapping[str, Any]) -> tuple[EvalSet | None, str | None]:
    """Validate the run's eval-set snapshot; return (eval_set, error_code)."""
    snapshot = run.get("eval_set_snapshot")
    if not isinstance(snapshot, Mapping):
        return None, "eval_set_snapshot_missing"
    try:
        return validate_eval_set_document(
            dict(snapshot), source="run eval-set snapshot"
        ), None
    except BenchmarkContractError:
        return None, "eval_set_snapshot_invalid"


def run_summary(db_path: str | Path, run: Mapping[str, Any]) -> dict[str, Any]:
    """Compact run listing item: identity, verdict outcome and failure hints."""
    aggregate_row = get_aggregate(db_path, str(run["run_id"]))
    verdict = aggregate_row.get("verdict") if aggregate_row else None
    verdict_outcome = (
        verdict.get("outcome") if isinstance(verdict, Mapping) else None
    )
    return {
        **run_identity(run),
        "failure_stage": run.get("failure_stage"),
        "limit_reasons": _jsonable(run.get("limit_reasons") or []),
        "verdict_outcome": verdict_outcome,
        "requests_planned": run.get("requests_planned"),
        "requests_completed": run.get("requests_completed"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "links": {"self": f"/api/v1/benchmarks/runs/{run['run_id']}"},
    }


def safe_observation_view(stored: Any) -> dict[str, Any]:
    """Safe observation projection: no answer body, error text or raw metadata."""
    data = stored.model_dump(mode="json")
    observation = data.get("observation") or {}
    extras = data.get("extras") or {}
    latency: dict[str, Any] = {}
    for label, key in _LATENCY_KEYS:
        value = observation.get(key)
        if isinstance(value, Mapping):
            latency[label] = {
                "value": value.get("value"),
                "unit": value.get("unit"),
                "value_status": value.get("value_status"),
            }
        else:
            latency[label] = None
    stages = {
        key: extras.get(key)
        for key in _STAGE_KEYS
        if extras.get(key) is not None
    }
    cost = observation.get("cost")
    return {
        "observation_id": observation.get("observation_id"),
        "run_id": observation.get("run_id"),
        "candidate_id": observation.get("candidate_id"),
        "question_id": observation.get("question_id"),
        "repeat_index": observation.get("repeat_index"),
        "request_index": observation.get("request_index"),
        "trace_id": observation.get("trace_id"),
        "started_at": observation.get("started_at"),
        "outcome": observation.get("outcome"),
        "valid": observation.get("valid"),
        "error_type": observation.get("error_type"),
        "latency": latency,
        "stages_ms": stages,
        "retrieved_document_count": len(observation.get("retrieved_document_ids") or []),
        "retrieved_segment_count": len(observation.get("retrieved_segment_ids") or []),
        "citations": [str(item) for item in (extras.get("citations") or [])],
        "permission_violation": observation.get("permission_violation"),
        "retrieval_status": extras.get("retrieval_status"),
        "human_reviewed": extras.get("human_reviewed"),
        "refusal": extras.get("refusal"),
        "usage": _jsonable(extras.get("usage")),
        "usage_source": extras.get("usage_source"),
        "cost": _jsonable(cost) if isinstance(cost, Mapping) else None,
        "origin": extras.get("origin"),
        "simulated": bool(extras.get("simulated")),
        "invalid_rule_code": extras.get("invalid_rule_code"),
        "invalid_failure_category": extras.get("invalid_failure_category"),
        "answer_score_count": len(observation.get("answer_scores") or []),
        "tool_call_count": len(observation.get("tool_calls") or []),
    }


def _protocol_summary(protocol: BenchmarkProtocol | None) -> dict[str, Any] | None:
    if protocol is None:
        return None
    return {
        "protocol_id": protocol.protocol_id,
        "protocol_version": protocol.protocol_version,
        "title": protocol.title,
        "objective": protocol.objective,
        "candidate_ids": [candidate.candidate_id for candidate in protocol.candidates],
        "eval_set_id": protocol.dataset.eval_set_id,
        "eval_set_version": protocol.dataset.eval_set_version,
    }


def _eval_set_summary(
    eval_set: EvalSet | None, run: Mapping[str, Any]
) -> dict[str, Any] | None:
    if eval_set is None:
        return None
    digest = eval_set_content_digest(eval_set)
    return {
        "eval_set_id": eval_set.eval_set_id,
        "eval_set_version": eval_set.eval_set_version,
        "title": eval_set.title,
        "question_count": len(eval_set.questions),
        "content_digest": digest,
        "matches_run_digest": digest == run.get("eval_set_content_digest"),
    }


def _safe_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    trimmed = events[-_MAX_EVENTS:]
    return [
        {
            "event_id": event.get("event_id"),
            "event_type": event.get("event_type"),
            "stage": event.get("stage"),
            "message": _safe_text(event.get("message"), _MAX_EVENT_TEXT),
            "recorded_at": event.get("recorded_at"),
        }
        for event in trimmed
    ]


def build_run_detail(
    db_path: str | Path, run_id: str, *, observation_limit: int = 20
) -> dict[str, Any] | None:
    """Run status, results, failure reasons and safe observation samples."""
    run = get_run(db_path, run_id)
    if run is None:
        return None
    resolved_run_id = str(run["run_id"])
    aggregate_row = get_aggregate(db_path, resolved_run_id)
    stored_observations = get_observations(db_path, resolved_run_id)
    invalid_samples = get_invalid_samples(db_path, resolved_run_id)
    events = list_run_events(db_path, resolved_run_id)

    outcome_counts: dict[str, int] = {}
    for stored in stored_observations:
        key = str(getattr(stored.observation, "outcome", "unknown"))
        outcome_counts[key] = outcome_counts.get(key, 0) + 1
    all_simulated = bool(stored_observations) and all(
        bool(stored.extras.simulated)
        for stored in stored_observations
    )

    protocol, protocol_error = protocol_from_run(run)
    eval_set, eval_set_error = eval_set_from_run(run)
    verdict = aggregate_row.get("verdict") if aggregate_row else None
    verdict_outcome = (
        verdict.get("outcome") if isinstance(verdict, Mapping) else None
    )
    verdict_reasons = (
        list(verdict.get("reasons") or []) if isinstance(verdict, Mapping) else []
    )
    limit_reasons = run.get("limit_reasons") or []
    has_failure = bool(
        run.get("failure_stage")
        or run.get("error_message")
        or limit_reasons
        or run.get("status") in {"failed", "partial", "invalid"}
        or verdict_outcome in {"fail", "invalid", "unknown"}
        or verdict_reasons
    )
    simulated = bool(run.get("simulated"))
    safe_limit = max(0, min(int(observation_limit), 500))

    notes: list[str] = []
    if simulated:
        notes.append(
            "该运行是本地 simulated 模拟结果，不会也不得用于正式校准（simulated 结果不参与校准）。"
        )
    else:
        notes.append(
            "该运行是外部真实实测结果；是否可用于校准取决于通过判定、complete 状态、"
            "协议/评测集/条件可比性与显式映射，校准确认会返回结构化判定原因。"
        )

    return {
        "run": {
            **run_identity(run),
            **{
                field: _jsonable(run.get(field))
                for field in _RUN_DETAIL_FIELDS
                if field not in RUN_IDENTITY_FIELDS
            },
        },
        "simulated": simulated,
        "verdict": verdict,
        "aggregate": aggregate_row.get("aggregate") if aggregate_row else None,
        "aggregate_sha256": (
            aggregate_row.get("aggregate_sha256") if aggregate_row else None
        ),
        "metric_metadata": (
            aggregate_row.get("metric_metadata") if aggregate_row else None
        ),
        "failure": {
            "has_failure": has_failure,
            "status": run.get("status"),
            "outcome": run.get("outcome"),
            "verdict_outcome": verdict_outcome,
            "failure_stage": run.get("failure_stage"),
            "error_message": _safe_text(run.get("error_message")),
            "limit_reasons": _jsonable(limit_reasons),
            "verdict_reasons": verdict_reasons,
        },
        "environment": _jsonable(run.get("environment")),
        "source_versions": _jsonable(run.get("source_versions")),
        "price_snapshot": _jsonable(run.get("price_snapshot")),
        "snapshots_present": {
            "protocol": isinstance(run.get("protocol_snapshot"), Mapping),
            "eval_set": isinstance(run.get("eval_set_snapshot"), Mapping),
            "candidate": isinstance(run.get("candidate_snapshot"), Mapping),
            "catalog": isinstance(run.get("catalog_snapshot"), Mapping),
            "price": isinstance(run.get("price_snapshot"), Mapping),
        },
        "protocol_validation": {
            "valid": protocol_error is None,
            "error_code": protocol_error,
        },
        "protocol_summary": _protocol_summary(protocol),
        "eval_set_validation": {
            "valid": eval_set_error is None,
            "error_code": eval_set_error,
        },
        "eval_set_summary": _eval_set_summary(eval_set, run),
        "observations": {
            "count": len(stored_observations),
            "outcome_counts": outcome_counts,
            "simulated": simulated,
            "all_observations_simulated": all_simulated,
            "items": [
                safe_observation_view(stored)
                for stored in stored_observations[:safe_limit]
            ],
            "truncated": len(stored_observations) > safe_limit,
            "observation_limit": safe_limit,
        },
        "invalid_samples": [
            {
                "invalid_sample_id": sample.invalid_sample_id,
                "observation_id": sample.observation_id,
                "rule_code": sample.rule_code,
                "failure_category": sample.failure_category,
                "reason": _safe_text(sample.reason, _MAX_EVENT_TEXT),
                "excluded_from_aggregates": sample.excluded_from_aggregates,
                "recorded_at": sample.recorded_at,
            }
            for sample in invalid_samples
        ],
        "events": _safe_events(events),
        "notes": notes,
        "links": {
            "self": f"/api/v1/benchmarks/runs/{resolved_run_id}",
            "observations": f"/api/v1/benchmarks/runs/{resolved_run_id}/observations",
            "protocol": f"/api/v1/benchmarks/runs/{resolved_run_id}/protocol",
            "metric_sources": f"/api/v1/benchmarks/runs/{resolved_run_id}/metric-sources",
            "comparability": f"/api/v1/benchmarks/runs/{resolved_run_id}/comparability",
            "calibrations": f"/api/v1/benchmarks/calibrations?run_id={resolved_run_id}",
        },
    }


def list_observations_view(
    db_path: str | Path,
    run_id: str,
    *,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any] | None:
    """Paginated safe observation list for one run."""
    run = get_run(db_path, run_id)
    if run is None:
        return None
    stored_observations = get_observations(db_path, run_id)
    safe_limit = max(1, min(int(limit), 500))
    safe_offset = max(0, int(offset))
    window = stored_observations[safe_offset : safe_offset + safe_limit]
    return {
        "run_id": run_id,
        "trace_id": run.get("trace_id"),
        "simulated": bool(run.get("simulated")),
        "count": len(stored_observations),
        "limit": safe_limit,
        "offset": safe_offset,
        "items": [safe_observation_view(stored) for stored in window],
        "truncated": safe_offset + len(window) < len(stored_observations),
        "links": {
            "self": f"/api/v1/benchmarks/runs/{run_id}/observations",
            "run": f"/api/v1/benchmarks/runs/{run_id}",
        },
    }


def _metric_entry(
    metric_name: str,
    value: Any,
    *,
    statistic: str = "value",
    k: Any = None,
    method_id: Any = None,
) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    return {
        "metric_name": metric_name,
        "statistic": statistic,
        "k": k,
        "method_id": method_id,
        "value": value.get("value"),
        "unit": value.get("unit"),
        "value_status": value.get("value_status"),
    }


def _measured_metrics(aggregate_row: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not aggregate_row:
        return []
    aggregate = aggregate_row.get("aggregate")
    if not isinstance(aggregate, Mapping):
        return []
    entries: list[dict[str, Any]] = []
    for name in sorted(aggregate):
        value = aggregate[name]
        if name in ("retrieval_metrics", "answer_metrics"):
            if isinstance(value, list):
                for item in value:
                    if not isinstance(item, Mapping):
                        continue
                    entry = _metric_entry(
                        str(item.get("metric_name")),
                        item.get("value"),
                        k=item.get("k"),
                        method_id=item.get("method_id"),
                    )
                    if entry is not None:
                        entries.append(entry)
            continue
        if not isinstance(value, Mapping):
            continue
        if "value_status" in value:
            entry = _metric_entry(name, value)
            if entry is not None:
                entries.append(entry)
            continue
        if "sample_count" in value or "p95" in value:
            for statistic in _LATENCY_STATS:
                if statistic in value:
                    entry = _metric_entry(name, value.get(statistic), statistic=statistic)
                    if entry is not None:
                        entries.append(entry)
    return entries


def calibration_links(summary: Mapping[str, Any]) -> dict[str, Any]:
    """Relative API links for a calibration-version summary."""
    version_id = summary.get("version_id")
    links: dict[str, Any] = {
        "self": f"/api/v1/benchmarks/calibrations/{version_id}",
        "calibration": f"/api/v1/benchmarks/calibrations/{version_id}",
        "calibrations": "/api/v1/benchmarks/calibrations",
    }
    run_id = summary.get("run_id")
    if run_id:
        links["run"] = f"/api/v1/benchmarks/runs/{run_id}"
        links["metric_sources"] = f"/api/v1/benchmarks/runs/{run_id}/metric-sources"
        links["calibrations"] = f"/api/v1/benchmarks/calibrations?run_id={run_id}"
    report_id = summary.get("new_report_id")
    if report_id:
        links["report"] = f"/api/v1/reports/{report_id}"
        links["report_download_json"] = (
            f"/api/v1/reports/{report_id}/download?format=json"
        )
        links["report_download_html"] = (
            f"/api/v1/reports/{report_id}/download?format=html"
        )
        links["report_provenance"] = (
            f"/api/v1/benchmarks/reports/{report_id}/provenance"
        )
        links["report_recompute"] = (
            f"/api/v1/benchmarks/reports/{report_id}/recompute"
        )
    recommendation_id = summary.get("new_recommendation_id")
    if recommendation_id:
        links["recommendation"] = f"/api/v1/recommendations/{recommendation_id}"
    return links


def _calibration_version_summary(outcome: CalibrationOutcome) -> dict[str, Any]:
    version = outcome.version
    summary: dict[str, Any] = {
        "version_id": version.version_id if version is not None else None,
        "status": outcome.status,
        "created_at": _jsonable(outcome.created_at),
        "run_id": outcome.run_id,
        "trace_id": outcome.trace_id,
        "mapping_id": outcome.mapping_id,
        "mapping_version": outcome.mapping_version,
        "baseline_report_id": version.baseline_report_id if version else None,
        "new_report_id": version.new_report_id if version else None,
        "new_recommendation_id": version.new_recommendation_id if version else None,
    }
    summary["links"] = calibration_links(summary)
    return summary


def _estimate_json(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return _jsonable(value)


def build_metric_sources(
    db_path: str | Path, run_id: str
) -> dict[str, Any] | None:
    """Candidate estimate/measured sources linked to one benchmark run."""
    run = get_run(db_path, run_id)
    if run is None:
        return None
    aggregate_row = get_aggregate(db_path, run_id)
    version_summaries = list_calibration_versions(db_path, run_id=run_id, limit=1000)
    outcomes: list[CalibrationOutcome] = []
    for summary in version_summaries:
        version_id = summary.get("version_id")
        if not isinstance(version_id, str):
            continue
        outcome = get_calibration_version(db_path, version_id)
        if outcome is not None:
            outcomes.append(outcome)
    outcomes.reverse()  # oldest first so the latest record wins per field

    fields: dict[str, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    for outcome in outcomes:
        version_id = outcome.version.version_id if outcome.version is not None else None
        for record in outcome.records:
            source_before = classify_estimate_source(record.estimate_field).value
            entry = fields.get(record.estimate_field)
            if entry is None:
                entry = {
                    "estimate_field": record.estimate_field,
                    "source_before": source_before,
                    "source_after": source_before,
                    "applied": False,
                    "calibration_id": None,
                    "calibration_ids": [],
                    "calibration_version_id": version_id,
                    "previous_estimate": None,
                    "measured": None,
                    "new_estimate": None,
                    "rejection_reason": None,
                    "run_id": record.run_id,
                    "trace_id": record.trace_id,
                }
                fields[record.estimate_field] = entry
            entry["previous_estimate"] = _estimate_json(record.previous_estimate)
            entry["measured"] = _estimate_json(record.measured)
            entry["rejection_reason"] = record.rejection_reason
            if record.applied:
                entry["applied"] = True
                entry["source_after"] = "poc_measured"
                entry["new_estimate"] = _estimate_json(record.new_estimate)
                entry["calibration_id"] = record.calibration_id
                entry["calibration_version_id"] = version_id
                entry["calibration_ids"].append(record.calibration_id)
            else:
                entry["applied"] = False
                entry["new_estimate"] = None
            records.append(
                {
                    "version_id": version_id,
                    "estimate_field": record.estimate_field,
                    "calibration_id": record.calibration_id,
                    "entry_id": record.entry_id,
                    "source_before": source_before,
                    "source_after": "poc_measured" if record.applied else source_before,
                    "applied": record.applied,
                    "rejection_reason": record.rejection_reason,
                    "previous_estimate": _estimate_json(record.previous_estimate),
                    "measured": _estimate_json(record.measured),
                    "new_estimate": _estimate_json(record.new_estimate),
                    "run_id": record.run_id,
                    "trace_id": record.trace_id,
                }
            )

    simulated = bool(run.get("simulated"))
    notes: list[str] = [
        "只有通过判定并经显式映射应用的合格真实实测才标记为 poc_measured；"
        "未应用字段保留原 estimate 或 document_sample 来源。"
    ]
    if simulated:
        notes.append(
            "该运行是 simulated 本地模拟结果，不参与正式校准（校准服务会拒绝 simulated 来源）。"
        )
    else:
        notes.append(
            "该运行是外部真实实测结果；能否用于校准取决于通过判定、complete 状态、"
            "条件可比性与显式映射，以校准确认接口返回的结构化判定为准。"
        )

    return {
        "run_id": run_id,
        "trace_id": run.get("trace_id"),
        "origin": run.get("origin"),
        "simulated": simulated,
        "verdict": aggregate_row.get("verdict") if aggregate_row else None,
        "measured_metrics": _measured_metrics(aggregate_row),
        "estimate_fields": sorted(
            fields.values(), key=lambda item: str(item["estimate_field"])
        ),
        "calibration_records": records,
        "calibrations": [
            {**summary, "links": calibration_links(summary)}
            for summary in version_summaries
        ],
        "notes": notes,
        "links": {
            "self": f"/api/v1/benchmarks/runs/{run_id}/metric-sources",
            "run": f"/api/v1/benchmarks/runs/{run_id}",
            "calibrations": f"/api/v1/benchmarks/calibrations?run_id={run_id}",
        },
    }


def compare_runs(
    db_path: str | Path,
    left_run: Mapping[str, Any],
    right_run: Mapping[str, Any],
) -> dict[str, Any]:
    """Comparability warnings for two runs (never raises on mismatch)."""
    reasons: list[dict[str, Any]] = []

    def add(code: str, message: str, field: str = "") -> None:
        reasons.append(
            {
                "code": code,
                "message": _safe_text(message, 400) or code,
                "field": field,
            }
        )

    left_id = str(left_run["run_id"])
    right_id = str(right_run["run_id"])
    left_protocol, left_error = protocol_from_run(left_run)
    right_protocol, right_error = protocol_from_run(right_run)
    if left_error is not None:
        add(
            left_error,
            f"left run protocol snapshot is not usable ({left_error})",
            "left.protocol_snapshot",
        )
    if right_error is not None:
        add(
            right_error,
            f"right run protocol snapshot is not usable ({right_error})",
            "right.protocol_snapshot",
        )
    if left_protocol is not None and right_protocol is not None:
        result = check_comparability(left_protocol, right_protocol)
        for reason in result.reasons:
            add(reason.code, reason.message, reason.field)

    digest_matches = (
        left_run.get("eval_set_content_digest")
        == right_run.get("eval_set_content_digest")
    )
    if not digest_matches:
        add(
            "eval_set_content_mismatch",
            "eval set content digest differs between the two runs",
            "eval_set_content_digest",
        )
    eval_identity_matches = (
        left_run.get("eval_set_id") == right_run.get("eval_set_id")
        and left_run.get("eval_set_version") == right_run.get("eval_set_version")
    )
    if not eval_identity_matches:
        add(
            "eval_set_identity_mismatch",
            "eval set id/version differs between the two runs",
            "eval_set",
        )
    origin_matches = left_run.get("origin") == right_run.get("origin")
    if not origin_matches:
        add(
            "origin_mismatch",
            f"origins differ ({left_run.get('origin')!r} vs {right_run.get('origin')!r}); "
            "simulated and external real results must not be mixed",
            "origin",
        )
    simulated_matches = bool(left_run.get("simulated")) == bool(right_run.get("simulated"))
    if not simulated_matches:
        add(
            "simulated_flag_mismatch",
            "the simulated flag differs between the two runs",
            "simulated",
        )
    for label, run in (("left", left_run), ("right", right_run)):
        if run.get("status") != "complete":
            add(
                "run_not_complete",
                f"{label} run status is {run.get('status')!r}, not 'complete'",
                f"{label}.status",
            )

    left_aggregate = get_aggregate(db_path, left_id)
    right_aggregate = get_aggregate(db_path, right_id)
    if left_aggregate is None:
        add("aggregate_missing", "left run has no stored aggregate", "left.aggregate")
    if right_aggregate is None:
        add("aggregate_missing", "right run has no stored aggregate", "right.aggregate")

    left_questions = {
        str(getattr(stored.observation, "question_id", ""))
        for stored in get_observations(db_path, left_id)
    }
    right_questions = {
        str(getattr(stored.observation, "question_id", ""))
        for stored in get_observations(db_path, right_id)
    }
    same_questions = left_questions == right_questions
    if not same_questions:
        add(
            "run_question_subset",
            "the runs cover different question sets "
            f"(left={len(left_questions)} distinct, right={len(right_questions)} distinct)",
            "questions",
        )

    protocol_matches = (
        left_protocol is not None
        and right_protocol is not None
        and left_protocol.model_dump(mode="json")
        == right_protocol.model_dump(mode="json")
    )
    notes = [
        "可比较性仅说明两个运行在协议、评测集、来源与完整度上是否可直接横向比较；"
        "即使可比较，simulated 结果也不得用于正式校准。"
    ]
    return {
        "comparable": not reasons,
        "reasons": reasons,
        "identity": {
            "protocol_matches": protocol_matches,
            "eval_set_digest_matches": digest_matches,
            "eval_set_identity_matches": eval_identity_matches,
            "origin_matches": origin_matches,
            "simulated_matches": simulated_matches,
            "same_question_set": same_questions,
            "left_status": left_run.get("status"),
            "right_status": right_run.get("status"),
        },
        "left": run_summary(db_path, left_run),
        "right": run_summary(db_path, right_run),
        "notes": notes,
    }


def build_report_provenance(
    db_path: str | Path, report_id: str
) -> dict[str, Any] | None:
    """Report provenance view with metric sources, run/calibration links."""
    record = get_report_record(db_path, report_id)
    if record is None:
        return None
    report = record.get("report") or {}
    provenance = report.get("provenance")
    report_links: dict[str, Any] = {
        "report": f"/api/v1/reports/{record['report_id']}",
        "download_json": f"/api/v1/reports/{record['report_id']}/download?format=json",
        "download_html": f"/api/v1/reports/{record['report_id']}/download?format=html",
        "recommendation": f"/api/v1/recommendations/{record['recommendation_id']}",
        "recompute": f"/api/v1/benchmarks/reports/{record['report_id']}/recompute",
    }
    common: dict[str, Any] = {
        "report_id": record["report_id"],
        "recommendation_id": record["recommendation_id"],
        "trace_id": record["trace_id"],
        "report_digest": record["report_digest"],
        "report_status": record["status"],
        "recommendation_status": (
            (provenance or {}).get("ranking_impact", {}).get("calibrated_status")
            if isinstance(provenance, Mapping)
            else None
        ),
        "has_provenance": provenance is not None,
        "provenance": provenance,
        "links": report_links,
    }
    if not isinstance(provenance, Mapping):
        common.update(
            {
                "metric_source_summary": {
                    "estimate": [],
                    "document_sample": [],
                    "poc_measured": [],
                },
                "metric_changes": [],
                "ranking_impact": None,
                "benchmark_runs": [],
                "calibrations": [],
                "note": (
                    "该报告生成于阶段 7 校准前，没有逐指标 provenance：报告内容全部为"
                    "估算/未知（estimate），不含阶段 7 PoC 实测（poc_measured）；旧报告不改写。"
                ),
            }
        )
        return _jsonable(common)

    calibrated_sources = provenance.get("calibrated_metric_sources")
    source_summary: dict[str, list[str]] = {
        "estimate": [],
        "document_sample": [],
        "poc_measured": [],
    }
    if isinstance(calibrated_sources, Mapping):
        for field_name in sorted(calibrated_sources):
            source = calibrated_sources[field_name]
            bucket = source_summary.get(str(source))
            if bucket is not None:
                bucket.append(str(field_name))
    run_summaries: list[dict[str, Any]] = []
    for rid in provenance.get("run_ids") or []:
        if not isinstance(rid, str):
            continue
        run = get_run(db_path, rid)
        if run is None:
            run_summaries.append({"run_id": rid, "found": False})
        else:
            run_summaries.append({"found": True, **run_summary(db_path, run)})
    calibration_summaries: list[dict[str, Any]] = []
    version_id = provenance.get("calibration_version_id")
    if isinstance(version_id, str):
        outcome = get_calibration_version(db_path, version_id)
        if outcome is None:
            calibration_summaries.append({"version_id": version_id, "found": False})
        else:
            summary = _calibration_version_summary(outcome)
            summary["found"] = True
            summary["applied_fields"] = (
                list(outcome.version.applied_fields) if outcome.version is not None else []
            )
            summary["rejected_fields"] = (
                list(outcome.version.rejected_fields) if outcome.version is not None else []
            )
            summary["estimate_sources"] = (
                _jsonable(outcome.version.estimate_sources)
                if outcome.version is not None
                else {}
            )
            calibration_summaries.append(summary)
    common.update(
        {
            "metric_source_summary": source_summary,
            "metric_changes": list(provenance.get("metric_changes") or []),
            "ranking_impact": provenance.get("ranking_impact"),
            "benchmark_runs": run_summaries,
            "calibrations": calibration_summaries,
            "note": (
                "该报告由合格真实实测（poc_measured）经显式映射校准后生成；只有已应用字段"
                "标记为 poc_measured，其余保留 estimate / 阶段 5 文档样本（document_sample）；"
                "旧报告与旧推荐未被改写。"
            ),
        }
    )
    return _jsonable(common)
