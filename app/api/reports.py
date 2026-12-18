"""Report generation, persistence and HTML/JSON export endpoints.

POST /api/v1/reports
    Body: ``{"trace_id": "<saved profile trace_id>"}`` (strict, no unknown
    fields).  Generates the deterministic recommendation + report for that
    saved input snapshot from the pinned snapshots, persists the report and
    its input/rule/catalog/calculation snapshots, and returns the report view
    (Report JSON + freshness + download links).  Response 201.

    Re-posting for the same input returns the same stored report (idempotent).
    A newer input snapshot for the same wizard draft marks the older report
    stale (``freshness.stale = true``).

GET /api/v1/reports
    List report summaries, optionally filtered by ``trace_id``; stale reports
    are excluded unless ``include_stale=true``.

GET /api/v1/reports/{report_id}
    The report view: the full Report JSON document, freshness metadata
    (``stale``, ``stale_reason``, ``stale_at``, ``is_latest_for_input``) and
    download links.  Stale reports stay readable for traceability.

GET /api/v1/reports/{report_id}/download?format=json|html
    Downloads the export artifact.  Refuses stale reports with 409
    ``report_stale`` unless ``allow_stale=true`` is passed explicitly; an
    explicitly allowed stale download still carries ``X-Report-Stale: true``
    and can never be mistaken for the latest report.  The JSON export is the
    plain Report document and validates against the Report schema; HTML
    escapes every dynamic value.

GET /api/v1/reports/{report_id}/manifest?format=json|html
    Returns the sidecar ``ReportExportManifest`` (never embedded in the
    export bytes) with the report/artifact digests for traceability.  Like the
    download endpoint, a stale report is refused with 409 ``report_stale``
    unless ``allow_stale=true`` is passed explicitly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse

from app.core.errors import (
    COMPANY_PROFILE_BLOCKED_ERROR_CODE,
    COMPANY_PROFILE_NOT_FOUND_ERROR_CODE,
    REPORT_EXPORT_FAILED_ERROR_CODE,
    REPORT_GENERATION_FAILED_ERROR_CODE,
    REPORT_NOT_FOUND_ERROR_CODE,
    REPORT_STALE_ERROR_CODE,
)
from app.schemas.common import StrictModel, TraceId
from app.schemas.report import Report
from app.services.catalog_loader import CatalogLoadError
from app.services.recommendation_engine import RecommendationEngineError
from app.services.recommendation_store import ProfileBlockedError, ProfileNotFoundError
from app.services.report_engine import ReportBuildError
from app.services.report_export import build_export_artifact
from app.services.report_store import (
    ReportNotFoundError,
    ReportStoreError,
    generate_and_save_report,
    get_report_record,
    list_reports,
)

__all__ = [
    "ReportRequest",
    "router",
]

REPORTS_COLLECTION_PATH = "/api/v1/reports"
REPORT_ITEM_PATH = "/api/v1/reports/{report_id}"
REPORT_DOWNLOAD_PATH = "/api/v1/reports/{report_id}/download"
REPORT_MANIFEST_PATH = "/api/v1/reports/{report_id}/manifest"

router = APIRouter(tags=["reports"])


class ReportRequest(StrictModel):
    """Strict request body: exactly one saved profile ``trace_id``."""

    trace_id: TraceId


def _db_path(request: Request) -> Path:
    return Path(request.app.state.db_path)


def _not_found(report_id: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={
            "code": REPORT_NOT_FOUND_ERROR_CODE,
            "message": "Report not found.",
            "details": {"report_id": report_id},
        },
    )


def _generation_failed() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail={
            "code": REPORT_GENERATION_FAILED_ERROR_CODE,
            "message": "Report generation failed.",
            "details": None,
        },
    )


def _load_record_or_404(db_path: Path, report_id: str) -> dict:
    try:
        record = get_report_record(db_path, report_id)
    except ReportStoreError:
        raise _generation_failed() from None
    if record is None:
        raise _not_found(report_id)
    return record


def _stale_conflict(report_id: str, freshness: dict) -> HTTPException:
    """The unified 409 ``report_stale`` error shared by export endpoints."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": REPORT_STALE_ERROR_CODE,
            "message": (
                "Report is stale and does not match the current input "
                "version. Pass allow_stale=true to access it for traceability."
            ),
            "details": {
                "report_id": report_id,
                "stale_reason": freshness["stale_reason"],
                "current_input_trace_id": freshness["current_input_trace_id"],
                "allow_stale": True,
            },
        },
    )


@router.post(
    REPORTS_COLLECTION_PATH,
    status_code=status.HTTP_201_CREATED,
    response_class=JSONResponse,
    summary="Generate and persist a report from a saved profile snapshot",
    response_description="Report view with Report JSON, freshness and downloads",
)
def create_report(request: Request, body: ReportRequest) -> JSONResponse:
    """Generate, persist and return the report for a saved profile."""
    try:
        payload = generate_and_save_report(_db_path(request), body.trace_id)
    except ProfileNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": COMPANY_PROFILE_NOT_FOUND_ERROR_CODE,
                "message": "Company profile snapshot not found.",
                "details": {"profile_trace_id": body.trace_id},
            },
        ) from None
    except ProfileBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": COMPANY_PROFILE_BLOCKED_ERROR_CODE,
                "message": (
                    "Company profile snapshot is blocked by hard conflicts and "
                    "cannot be used to generate a report."
                ),
                "details": {
                    "profile_trace_id": exc.trace_id,
                    "hard_conflict_codes": list(exc.blocking_conflict_codes),
                },
            },
        ) from None
    except (
        ReportBuildError,
        RecommendationEngineError,
        ReportStoreError,
        CatalogLoadError,
        OSError,
    ):
        # Fail closed: diagnostics stay in server logs, never in the response.
        raise _generation_failed() from None
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=payload)


@router.get(
    REPORTS_COLLECTION_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="List persisted report summaries",
    response_description="{reports: [...]} newest first",
)
def read_reports(
    request: Request,
    trace_id: str | None = Query(default=None),
    include_stale: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
) -> JSONResponse:
    """List report summaries; stale reports are hidden unless requested."""
    try:
        items = list_reports(
            _db_path(request),
            trace_id=trace_id,
            include_stale=include_stale,
            limit=limit,
        )
    except ReportStoreError:
        raise _generation_failed() from None
    return JSONResponse(status_code=status.HTTP_200_OK, content={"reports": items})


@router.get(
    REPORT_ITEM_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Read a persisted report view",
    response_description="Report JSON + freshness metadata + download links",
)
def read_report(report_id: str, request: Request) -> JSONResponse:
    """Return the report view (report + freshness) or a unified 404."""
    record = _load_record_or_404(_db_path(request), report_id)
    return JSONResponse(status_code=status.HTTP_200_OK, content=record)


def _report_and_freshness(
    db_path: Path, report_id: str
) -> tuple[dict, Report]:
    record = _load_record_or_404(db_path, report_id)
    try:
        report = Report.model_validate(record["report"])
    except Exception:  # noqa: BLE001 - stored rows are validated by the store
        raise _generation_failed() from None
    return record, report


@router.get(
    REPORT_DOWNLOAD_PATH,
    status_code=status.HTTP_200_OK,
    summary="Download the JSON or HTML export of a report",
    response_description="Export artifact bytes (Report JSON or standalone HTML)",
)
def download_report(
    report_id: str,
    request: Request,
    format: Literal["json", "html"] = Query(default="json"),
    allow_stale: bool = Query(default=False),
) -> Response:
    """Download an export artifact.

    A stale report is refused with 409 ``report_stale`` unless the caller
    explicitly passes ``allow_stale=true``; the response of an explicitly
    allowed stale report still declares ``X-Report-Stale: true``.
    """
    record, report = _report_and_freshness(_db_path(request), report_id)
    freshness = record["freshness"]
    if freshness["stale"] and not allow_stale:
        raise _stale_conflict(report_id, freshness)
    try:
        artifact = build_export_artifact(report, format)
    except Exception:  # noqa: BLE001 - fail closed on export errors
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": REPORT_EXPORT_FAILED_ERROR_CODE,
                "message": "Report export failed.",
                "details": None,
            },
        ) from None
    manifest = artifact.manifest
    headers = {
        "Content-Disposition": f'attachment; filename="{artifact.filename}"',
        "Cache-Control": "no-store",
        "X-Report-Id": report.id,
        "X-Report-Digest": manifest.report_digest,
        "X-Report-Stale": "true" if freshness["stale"] else "false",
        "X-Report-Freshness": "stale" if freshness["stale"] else "fresh",
        "X-Report-Stale-Reason": freshness["stale_reason"] or "",
        "X-Export-Id": manifest.export_id,
        "X-Export-Format": artifact.format,
        "X-Artifact-Digest": manifest.artifact_digest,
        "X-Report-Test-Only": "true" if manifest.test_only else "false",
    }
    media_type = artifact.media_type
    if ";" not in media_type:
        media_type = f"{media_type}; charset=utf-8"
    return Response(
        content=artifact.content,
        media_type=media_type,
        headers=headers,
        status_code=status.HTTP_200_OK,
    )


@router.get(
    REPORT_MANIFEST_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Read the sidecar export manifest of a report",
    response_description="ReportExportManifest JSON",
)
def read_report_manifest(
    report_id: str,
    request: Request,
    format: Literal["json", "html"] = Query(default="json"),
    allow_stale: bool = Query(default=False),
) -> JSONResponse:
    """Return the sidecar manifest for one export format.

    A stale report is refused with 409 ``report_stale`` unless the caller
    explicitly passes ``allow_stale=true``; the allowed response still
    declares ``X-Report-Stale: true``.
    """
    record, report = _report_and_freshness(_db_path(request), report_id)
    freshness = record["freshness"]
    if freshness["stale"] and not allow_stale:
        raise _stale_conflict(report_id, freshness)
    try:
        artifact = build_export_artifact(report, format)
    except Exception:  # noqa: BLE001 - fail closed on export errors
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": REPORT_EXPORT_FAILED_ERROR_CODE,
                "message": "Report export failed.",
                "details": None,
            },
        ) from None
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=artifact.manifest.model_dump(mode="json"),
        headers={
            "Cache-Control": "no-store",
            "X-Report-Stale": "true" if freshness["stale"] else "false",
            "X-Report-Freshness": "stale" if freshness["stale"] else "fresh",
            "X-Report-Stale-Reason": freshness["stale_reason"] or "",
        },
    )
