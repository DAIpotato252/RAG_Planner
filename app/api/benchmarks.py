"""Stage-7 benchmark API: protocols, runs, metric sources, calibrations.

Routes are read-only except ``POST /calibrations`` (an explicit, confirmed
calibration that appends a new calibration version plus a new recommendation
and report and never rewrites the baseline report) and
``POST /reports/{report_id}/recompute`` (a pure recomputation that persists
nothing).  The local benchmark document library is read-only and lives below
the project root; no endpoint contacts an external network.

Every failure uses the unified error shape
``{"error": {"code", "message", "details", "trace_id"}}``.  Error details carry
identifiers, stable reason codes and field-level issues only — never an answer
body, raw observation metadata or credential-like values.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import Field

from app.core.errors import (
    BENCHMARK_CALIBRATION_CONFLICT_ERROR_CODE,
    BENCHMARK_CALIBRATION_FAILED_ERROR_CODE,
    BENCHMARK_CALIBRATION_INVALID_ERROR_CODE,
    BENCHMARK_CALIBRATION_NOT_CONFIRMED_ERROR_CODE,
    BENCHMARK_CALIBRATION_NOT_FOUND_ERROR_CODE,
    BENCHMARK_DOCUMENT_INVALID_ERROR_CODE,
    BENCHMARK_EVAL_SET_NOT_FOUND_ERROR_CODE,
    BENCHMARK_MAPPING_NOT_FOUND_ERROR_CODE,
    BENCHMARK_OPERATION_FAILED_ERROR_CODE,
    BENCHMARK_PROTOCOL_NOT_FOUND_ERROR_CODE,
    BENCHMARK_RECOMPUTE_FAILED_ERROR_CODE,
    BENCHMARK_RUN_NOT_FOUND_ERROR_CODE,
    BENCHMARK_RUN_SNAPSHOT_INVALID_ERROR_CODE,
    BENCHMARK_TRACE_NOT_FOUND_ERROR_CODE,
    REPORT_NOT_FOUND_ERROR_CODE,
)
from app.schemas.benchmark import EstimateValue
from app.schemas.common import StrictModel, TraceId
from app.services.benchmark_calibration import (
    CalibrationError,
    apply_calibration,
    get_calibration_version,
    list_calibration_versions,
)
from app.services.benchmark_library import (
    BenchmarkLibraryError,
    list_documents,
    load_document,
)
from app.services.benchmark_store import get_run, list_runs, list_runs_by_trace
from app.services.benchmark_views import (
    build_metric_sources,
    build_report_provenance,
    build_run_detail,
    calibration_links,
    compare_runs,
    list_observations_view,
    protocol_from_run,
    run_summary,
)
from app.services.recompute import RecomputeError, recompute_report
from app.services.report_store import (
    ReportNotFoundError,
    ReportSnapshotMissingError,
    ReportStoreError,
)

__all__ = [
    "BENCHMARKS_COLLECTION_PATH",
    "CalibrationConfirmRequest",
    "router",
]

BENCHMARKS_COLLECTION_PATH = "/api/v1/benchmarks"

router = APIRouter(prefix=BENCHMARKS_COLLECTION_PATH, tags=["benchmarks"])

_MAX_ESTIMATE_FIELDS = 500


class CalibrationConfirmRequest(StrictModel):
    """Explicit, confirmed calibration request.

    ``mapping_id``, ``protocol_id`` and ``eval_set_id`` are read-only document
    ids (file stems without ``.json``) in the local benchmark library.  When
    ``protocol_id`` is omitted the run's stored protocol snapshot is used.
    """

    run_id: TraceId
    baseline_report_id: TraceId
    mapping_id: TraceId
    baseline_estimates: dict[str, EstimateValue]
    protocol_id: TraceId | None = None
    eval_set_id: TraceId | None = None
    target_template_id: TraceId | None = None
    score_targets: dict[str, Any] | None = None
    version_id: TraceId | None = None
    require_finished_after: str | None = Field(default=None, max_length=64)
    created_at: str | None = Field(default=None, max_length=64)
    confirm: bool = False


def _db_path(request: Request) -> Path:
    return Path(request.app.state.db_path)


def _project_root(request: Request) -> Path:
    return Path(request.app.state.settings.project_root)


def _http(
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, "details": details},
    )


def _run_not_found(run_id: str, *, role: str | None = None) -> HTTPException:
    details: dict[str, Any] = {"run_id": run_id}
    if role is not None:
        details["role"] = role
    return _http(
        status.HTTP_404_NOT_FOUND,
        BENCHMARK_RUN_NOT_FOUND_ERROR_CODE,
        "Benchmark run not found.",
        details,
    )


def _report_not_found(report_id: str) -> HTTPException:
    return _http(
        status.HTTP_404_NOT_FOUND,
        REPORT_NOT_FOUND_ERROR_CODE,
        "Report not found.",
        {"report_id": report_id},
    )


def _library_http(exc: BenchmarkLibraryError) -> HTTPException:
    details = dict(exc.details)
    if exc.code == "protocol_not_found":
        return _http(
            status.HTTP_404_NOT_FOUND,
            BENCHMARK_PROTOCOL_NOT_FOUND_ERROR_CODE,
            "Benchmark protocol not found.",
            details,
        )
    if exc.code == "eval_set_not_found":
        return _http(
            status.HTTP_404_NOT_FOUND,
            BENCHMARK_EVAL_SET_NOT_FOUND_ERROR_CODE,
            "Benchmark eval set not found.",
            details,
        )
    if exc.code == "mapping_not_found":
        return _http(
            status.HTTP_404_NOT_FOUND,
            BENCHMARK_MAPPING_NOT_FOUND_ERROR_CODE,
            "Benchmark mapping not found.",
            details,
        )
    return _http(
        status.HTTP_400_BAD_REQUEST,
        BENCHMARK_DOCUMENT_INVALID_ERROR_CODE,
        "Benchmark document id is invalid or the document failed contract validation.",
        details,
    )


def _calibration_http(
    exc: CalibrationError, *, run_id: str, baseline_report_id: str
) -> HTTPException:
    code = exc.code
    if code == "run_not_found":
        return _run_not_found(run_id)
    if code == "baseline_report_not_found":
        return _report_not_found(baseline_report_id)
    if code in {"calibration_version_exists", "calibrated_report_exists"}:
        return _http(
            status.HTTP_409_CONFLICT,
            BENCHMARK_CALIBRATION_CONFLICT_ERROR_CODE,
            "A calibration version or calibrated report with this id already exists.",
            {"reason_code": code},
        )
    if code in {
        "recalibration_build_failed",
        "recalibration_provenance_failed",
        "recalibration_recompute_mismatch",
        "calibration_payload_corrupt",
        "calibration_contract_violation",
        "baseline_context_invalid",
    }:
        return _http(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            BENCHMARK_CALIBRATION_FAILED_ERROR_CODE,
            "Calibration failed closed; no estimate was modified.",
            {"reason_code": code},
        )
    return _http(
        status.HTTP_422_UNPROCESSABLE_ENTITY,
        BENCHMARK_CALIBRATION_INVALID_ERROR_CODE,
        "Calibration request is invalid.",
        {"reason_code": code},
    )


def _read_library_document(request: Request, kind: str, document_id: str) -> Any:
    try:
        return load_document(_project_root(request), kind, document_id)
    except BenchmarkLibraryError as exc:
        raise _library_http(exc) from None


# --------------------------------------------------------------------------- #
# Read-only document library
# --------------------------------------------------------------------------- #


@router.get("/protocols")
def read_protocols(request: Request) -> JSONResponse:
    payload = list_documents(_project_root(request), "protocols")
    payload["links"] = {
        "self": f"{BENCHMARKS_COLLECTION_PATH}/protocols",
        "eval_sets": f"{BENCHMARKS_COLLECTION_PATH}/eval-sets",
        "mappings": f"{BENCHMARKS_COLLECTION_PATH}/mappings",
    }
    return JSONResponse(payload)


@router.get("/protocols/{document_id}")
def read_protocol(document_id: str, request: Request) -> JSONResponse:
    protocol = _read_library_document(request, "protocols", document_id)
    return JSONResponse(protocol.model_dump(mode="json"))


@router.get("/eval-sets")
def read_eval_sets(request: Request) -> JSONResponse:
    payload = list_documents(_project_root(request), "eval_sets")
    payload["links"] = {
        "self": f"{BENCHMARKS_COLLECTION_PATH}/eval-sets",
        "protocols": f"{BENCHMARKS_COLLECTION_PATH}/protocols",
        "mappings": f"{BENCHMARKS_COLLECTION_PATH}/mappings",
    }
    return JSONResponse(payload)


@router.get("/eval-sets/{document_id}")
def read_eval_set(document_id: str, request: Request) -> JSONResponse:
    eval_set = _read_library_document(request, "eval_sets", document_id)
    return JSONResponse(eval_set.model_dump(mode="json"))


@router.get("/mappings")
def read_mappings(request: Request) -> JSONResponse:
    payload = list_documents(_project_root(request), "mappings")
    payload["links"] = {
        "self": f"{BENCHMARKS_COLLECTION_PATH}/mappings",
        "protocols": f"{BENCHMARKS_COLLECTION_PATH}/protocols",
        "eval_sets": f"{BENCHMARKS_COLLECTION_PATH}/eval-sets",
    }
    return JSONResponse(payload)


@router.get("/mappings/{document_id}")
def read_mapping(document_id: str, request: Request) -> JSONResponse:
    mapping = _read_library_document(request, "mappings", document_id)
    return JSONResponse(mapping.model_dump(mode="json"))


# --------------------------------------------------------------------------- #
# Runs and trace queries
# --------------------------------------------------------------------------- #


@router.get("/runs")
def read_runs(
    request: Request,
    run_id: str | None = Query(default=None, min_length=1, max_length=128),
    trace_id: str | None = Query(default=None, min_length=1, max_length=128),
    run_status: str | None = Query(default=None, alias="status", max_length=32),
    limit: int = Query(default=50, ge=1, le=500),
) -> JSONResponse:
    db_path = _db_path(request)
    if run_id is not None:
        run = get_run(db_path, run_id)
        if run is None:
            raise _run_not_found(run_id)
        runs = [run]
    elif trace_id is not None:
        runs = list_runs_by_trace(db_path, trace_id)
    else:
        runs = list_runs(db_path, limit=1000)
    if run_status is not None:
        runs = [run for run in runs if run.get("status") == run_status]
    selected = runs[:limit]
    summaries = [run_summary(db_path, run) for run in selected]
    return JSONResponse(
        {
            "runs": summaries,
            "count": len(summaries),
            "filters": {
                "run_id": run_id,
                "trace_id": trace_id,
                "status": run_status,
                "limit": limit,
            },
            "links": {"self": f"{BENCHMARKS_COLLECTION_PATH}/runs"},
        }
    )


@router.get("/traces/{trace_id}")
def read_trace(trace_id: TraceId, request: Request) -> JSONResponse:
    db_path = _db_path(request)
    runs = list_runs_by_trace(db_path, trace_id)
    calibration_items: list[dict[str, Any]] = []
    for summary in list_calibration_versions(db_path, limit=1000):
        if summary.get("trace_id") != trace_id:
            continue
        calibration_items.append({**summary, "links": calibration_links(summary)})
    if not runs and not calibration_items:
        raise _http(
            status.HTTP_404_NOT_FOUND,
            BENCHMARK_TRACE_NOT_FOUND_ERROR_CODE,
            "No benchmark run or calibration references this trace id.",
            {"trace_id": trace_id},
        )
    return JSONResponse(
        {
            "trace_id": trace_id,
            "runs": [run_summary(db_path, run) for run in runs],
            "calibrations": calibration_items,
            "counts": {
                "runs": len(runs),
                "calibrations": len(calibration_items),
            },
            "links": {"self": f"{BENCHMARKS_COLLECTION_PATH}/traces/{trace_id}"},
        }
    )


@router.get("/runs/{run_id}")
def read_run(
    run_id: str,
    request: Request,
    observation_limit: int = Query(default=20, ge=0, le=500),
) -> JSONResponse:
    detail = build_run_detail(
        _db_path(request), run_id, observation_limit=observation_limit
    )
    if detail is None:
        raise _run_not_found(run_id)
    return JSONResponse(detail)


@router.get("/runs/{run_id}/observations")
def read_run_observations(
    run_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    payload = list_observations_view(
        _db_path(request), run_id, limit=limit, offset=offset
    )
    if payload is None:
        raise _run_not_found(run_id)
    return JSONResponse(payload)


@router.get("/runs/{run_id}/protocol")
def read_run_protocol(run_id: str, request: Request) -> JSONResponse:
    run = get_run(_db_path(request), run_id)
    if run is None:
        raise _run_not_found(run_id)
    protocol, error_code = protocol_from_run(run)
    if protocol is None:
        raise _http(
            status.HTTP_409_CONFLICT,
            BENCHMARK_RUN_SNAPSHOT_INVALID_ERROR_CODE,
            "The run has no valid stored protocol snapshot.",
            {"run_id": run_id, "error_code": error_code},
        )
    return JSONResponse(protocol.model_dump(mode="json"))


@router.get("/runs/{run_id}/metric-sources")
def read_run_metric_sources(run_id: str, request: Request) -> JSONResponse:
    payload = build_metric_sources(_db_path(request), run_id)
    if payload is None:
        raise _run_not_found(run_id)
    return JSONResponse(payload)


@router.get("/runs/{run_id}/comparability")
def read_run_comparability(
    run_id: str,
    request: Request,
    other_run_id: str = Query(..., min_length=1, max_length=128),
) -> JSONResponse:
    db_path = _db_path(request)
    left = get_run(db_path, run_id)
    if left is None:
        raise _run_not_found(run_id, role="left")
    right = get_run(db_path, other_run_id)
    if right is None:
        raise _run_not_found(other_run_id, role="right")
    payload = compare_runs(db_path, left, right)
    payload["links"] = {
        "self": f"{BENCHMARKS_COLLECTION_PATH}/runs/{run_id}/comparability",
        "left": f"{BENCHMARKS_COLLECTION_PATH}/runs/{run_id}",
        "right": f"{BENCHMARKS_COLLECTION_PATH}/runs/{other_run_id}",
    }
    return JSONResponse(payload)


# --------------------------------------------------------------------------- #
# Calibration versions and confirmation
# --------------------------------------------------------------------------- #


@router.post("/calibrations", status_code=status.HTTP_201_CREATED)
def confirm_calibration(
    request: Request, body: CalibrationConfirmRequest
) -> JSONResponse:
    db_path = _db_path(request)
    project_root = _project_root(request)
    if not body.confirm:
        raise _http(
            status.HTTP_400_BAD_REQUEST,
            BENCHMARK_CALIBRATION_NOT_CONFIRMED_ERROR_CODE,
            "Explicit confirmation (confirm=true) is required to append a "
            "calibration version and create a new recommendation/report.",
            {"confirm": False},
        )
    if len(body.baseline_estimates) > _MAX_ESTIMATE_FIELDS:
        raise _http(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            BENCHMARK_CALIBRATION_INVALID_ERROR_CODE,
            "Calibration request is invalid.",
            {"reason_code": "too_many_estimate_fields"},
        )
    mapping = _read_library_document(request, "mappings", body.mapping_id)
    run = get_run(db_path, body.run_id)
    if run is None:
        raise _run_not_found(body.run_id)
    if body.protocol_id is not None:
        protocol = _read_library_document(request, "protocols", body.protocol_id)
    else:
        protocol, error_code = protocol_from_run(run)
        if protocol is None:
            raise _http(
                status.HTTP_409_CONFLICT,
                BENCHMARK_RUN_SNAPSHOT_INVALID_ERROR_CODE,
                "The run has no valid stored protocol snapshot.",
                {"run_id": body.run_id, "error_code": error_code},
            )
    eval_set = None
    if body.eval_set_id is not None:
        eval_set = _read_library_document(request, "eval_sets", body.eval_set_id)
    try:
        outcome = apply_calibration(
            db_path,
            mapping=mapping,
            protocol=protocol,
            run_id=body.run_id,
            baseline_report_id=body.baseline_report_id,
            baseline_estimates=body.baseline_estimates,
            eval_set=eval_set,
            target_template_id=body.target_template_id,
            score_targets=body.score_targets,
            created_at=body.created_at,
            require_finished_after=body.require_finished_after,
            version_id=body.version_id,
        )
    except CalibrationError as exc:
        raise _calibration_http(
            exc,
            run_id=body.run_id,
            baseline_report_id=body.baseline_report_id,
        ) from None
    payload = outcome.model_dump(mode="json")
    version = outcome.version
    summary: dict[str, Any] = {
        "version_id": version.version_id if version is not None else None,
        "run_id": outcome.run_id,
        "new_report_id": version.new_report_id if version is not None else None,
        "new_recommendation_id": (
            version.new_recommendation_id if version is not None else None
        ),
    }
    links = calibration_links(summary)
    if version is not None:
        links["baseline_report"] = f"/api/v1/reports/{version.baseline_report_id}"
        links["baseline_report_provenance"] = (
            f"/api/v1/benchmarks/reports/{version.baseline_report_id}/provenance"
        )
    payload["links"] = links
    return JSONResponse(payload, status_code=status.HTTP_201_CREATED)


@router.get("/calibrations")
def read_calibrations(
    request: Request,
    run_id: str | None = Query(default=None, min_length=1, max_length=128),
    trace_id: str | None = Query(default=None, min_length=1, max_length=128),
    baseline_report_id: str | None = Query(
        default=None, min_length=1, max_length=128
    ),
    limit: int = Query(default=50, ge=1, le=200),
) -> JSONResponse:
    db_path = _db_path(request)
    summaries = list_calibration_versions(
        db_path,
        run_id=run_id,
        baseline_report_id=baseline_report_id,
        limit=1000 if trace_id is not None else limit,
    )
    if trace_id is not None:
        summaries = [
            summary for summary in summaries if summary.get("trace_id") == trace_id
        ][:limit]
    items = [{**summary, "links": calibration_links(summary)} for summary in summaries]
    return JSONResponse(
        {
            "calibrations": items,
            "count": len(items),
            "filters": {
                "run_id": run_id,
                "trace_id": trace_id,
                "baseline_report_id": baseline_report_id,
                "limit": limit,
            },
            "links": {"self": f"{BENCHMARKS_COLLECTION_PATH}/calibrations"},
        }
    )


@router.get("/calibrations/{version_id}")
def read_calibration(version_id: str, request: Request) -> JSONResponse:
    outcome = get_calibration_version(_db_path(request), version_id)
    if outcome is None:
        raise _http(
            status.HTTP_404_NOT_FOUND,
            BENCHMARK_CALIBRATION_NOT_FOUND_ERROR_CODE,
            "Calibration version not found.",
            {"version_id": version_id},
        )
    payload = outcome.model_dump(mode="json")
    version = outcome.version
    summary: dict[str, Any] = {
        "version_id": version_id,
        "run_id": outcome.run_id,
        "new_report_id": version.new_report_id if version is not None else None,
        "new_recommendation_id": (
            version.new_recommendation_id if version is not None else None
        ),
    }
    payload["links"] = calibration_links(summary)
    return JSONResponse(payload)


# --------------------------------------------------------------------------- #
# Report provenance and recomputation
# --------------------------------------------------------------------------- #


@router.get("/reports/{report_id}/provenance")
def read_report_provenance(report_id: str, request: Request) -> JSONResponse:
    try:
        payload = build_report_provenance(_db_path(request), report_id)
    except ReportStoreError:
        raise _http(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            BENCHMARK_OPERATION_FAILED_ERROR_CODE,
            "The stored report could not be read.",
            {"report_id": report_id},
        ) from None
    if payload is None:
        raise _report_not_found(report_id)
    return JSONResponse(payload)


@router.post("/reports/{report_id}/recompute")
def recompute_report_view(report_id: str, request: Request) -> JSONResponse:
    try:
        comparison = recompute_report(_db_path(request), report_id)
    except ReportNotFoundError:
        raise _report_not_found(report_id) from None
    except (ReportStoreError, ReportSnapshotMissingError, RecomputeError):
        raise _http(
            status.HTTP_409_CONFLICT,
            BENCHMARK_RECOMPUTE_FAILED_ERROR_CODE,
            "The report could not be recomputed from its persisted snapshots.",
            {"report_id": report_id},
        ) from None
    payload = comparison.model_dump(mode="json")
    payload["links"] = {
        "report": f"/api/v1/reports/{report_id}",
        "report_provenance": (
            f"{BENCHMARKS_COLLECTION_PATH}/reports/{report_id}/provenance"
        ),
        "self": f"{BENCHMARKS_COLLECTION_PATH}/reports/{report_id}/recompute",
    }
    return JSONResponse(payload)
