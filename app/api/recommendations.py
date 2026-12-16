"""Deterministic recommendation endpoints backed by saved profile snapshots.

POST /api/v1/recommendations
    Body: ``{"trace_id": "<saved profile trace_id>"}`` (no unknown fields).
    Response 201: the normalized ``Recommendation`` JSON document itself.
    The profile snapshot must already be saved and must not be ``blocked``.

GET /api/v1/recommendations/{recommendation_id}
    Response 200: the persisted ``Recommendation`` JSON document.

GET /api/v1/recommendations/{recommendation_id}/trace
    Response 200: the persisted full deterministic trace (rule hits, candidate
    exclusions, component upgrades, capability requirements, tier selection).

The request body is strict: unknown fields, missing fields or malformed
``trace_id`` values fail with the shared unified 422 validation error, which
never echoes submitted values. All errors use the unified
``{"error": {"code", "message", "details", "trace_id"}}`` shape and never
include profile text or user content. Responses are always JSON.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse

from app.core.errors import (
    COMPANY_PROFILE_BLOCKED_ERROR_CODE,
    COMPANY_PROFILE_NOT_FOUND_ERROR_CODE,
    RECOMMENDATION_GENERATION_FAILED_ERROR_CODE,
    RECOMMENDATION_NOT_FOUND_ERROR_CODE,
)
from app.schemas.common import StrictModel, TraceId
from app.services.recommendation_engine import RecommendationEngineError
from app.services.recommendation_store import (
    ProfileBlockedError,
    ProfileNotFoundError,
    RecommendationStoreError,
    generate_and_save_recommendation,
    get_recommendation,
    get_recommendation_trace,
)

__all__ = [
    "RecommendationRequest",
    "router",
]

RECOMMENDATIONS_COLLECTION_PATH = "/api/v1/recommendations"
RECOMMENDATION_ITEM_PATH = "/api/v1/recommendations/{recommendation_id}"
RECOMMENDATION_TRACE_PATH = "/api/v1/recommendations/{recommendation_id}/trace"

router = APIRouter(tags=["recommendations"])


class RecommendationRequest(StrictModel):
    """Strict request body: exactly one saved profile ``trace_id``."""

    trace_id: TraceId


def _db_path(request: Request) -> Path:
    return Path(request.app.state.db_path)


def _not_found(recommendation_id: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={
            "code": RECOMMENDATION_NOT_FOUND_ERROR_CODE,
            "message": "Recommendation not found.",
            "details": {"recommendation_id": recommendation_id},
        },
    )


@router.post(
    RECOMMENDATIONS_COLLECTION_PATH,
    status_code=status.HTTP_201_CREATED,
    response_class=JSONResponse,
    summary="Generate a deterministic recommendation from a saved profile",
    response_description="Normalized Recommendation contract JSON",
)
def create_recommendation(
    request: Request,
    body: RecommendationRequest,
) -> JSONResponse:
    """Generate, persist and return a recommendation for a saved profile."""
    try:
        payload = generate_and_save_recommendation(_db_path(request), body.trace_id)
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
                    "cannot be used to generate a recommendation."
                ),
                "details": {
                    "profile_trace_id": exc.trace_id,
                    "hard_conflict_codes": list(exc.blocking_conflict_codes),
                },
            },
        ) from None
    except (RecommendationEngineError, RecommendationStoreError):
        # Fail closed: internal diagnostics stay in server logs, never in the
        # HTTP response, and no partial payload is returned.
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": RECOMMENDATION_GENERATION_FAILED_ERROR_CODE,
                "message": "Recommendation generation failed.",
                "details": None,
            },
        ) from None
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=payload)


@router.get(
    RECOMMENDATION_ITEM_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Read a persisted recommendation",
    response_description="Normalized Recommendation contract JSON",
)
def read_recommendation(recommendation_id: str, request: Request) -> JSONResponse:
    """Return the persisted recommendation or a unified 404 error."""
    try:
        payload = get_recommendation(_db_path(request), recommendation_id)
    except RecommendationStoreError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": RECOMMENDATION_GENERATION_FAILED_ERROR_CODE,
                "message": "Recommendation generation failed.",
                "details": None,
            },
        ) from None
    if payload is None:
        raise _not_found(recommendation_id)
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


@router.get(
    RECOMMENDATION_TRACE_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Read the full deterministic trace of a recommendation",
    response_description="Normalized RecommendationTrace contract JSON",
)
def read_recommendation_trace(
    recommendation_id: str, request: Request
) -> JSONResponse:
    """Return the persisted trace or a unified 404 error."""
    try:
        payload = get_recommendation_trace(_db_path(request), recommendation_id)
    except RecommendationStoreError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": RECOMMENDATION_GENERATION_FAILED_ERROR_CODE,
                "message": "Recommendation generation failed.",
                "details": None,
            },
        ) from None
    if payload is None:
        raise _not_found(recommendation_id)
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)
