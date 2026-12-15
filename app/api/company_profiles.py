"""CompanyProfile save/read endpoints backed by SQLite snapshots.

POST /api/v1/company-profiles
    Body: a CompanyProfile JSON document (not wrapped).
    Response 201: ``{"profile": ..., "assessment": ..., "saved_at": ...}``.
    Structural errors are handled by the shared validation handler (422) and
    never reach the database. Hard semantic conflicts still save as a
    ``blocked`` draft (201) with the assessment included.

GET /api/v1/company-profiles/{trace_id}
    Response 200: the same payload returned when the snapshot was saved.
    Missing snapshot: 404 unified error.

Duplicate ``trace_id`` on POST: 409 ``company_profile_conflict``; the existing
snapshot is never modified. Responses are always ``application/json``; user
text is returned as JSON data and never as HTML.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse

from app.schemas.company_profile import CompanyProfile
from app.services.profile_store import (
    DuplicateProfileError,
    get_company_profile,
    save_company_profile,
)

__all__ = ["CONFLICT_ERROR_CODE", "NOT_FOUND_ERROR_CODE", "router"]

CONFLICT_ERROR_CODE = "company_profile_conflict"
NOT_FOUND_ERROR_CODE = "company_profile_not_found"

PROFILES_COLLECTION_PATH = "/api/v1/company-profiles"
PROFILE_ITEM_PATH = "/api/v1/company-profiles/{trace_id}"

router = APIRouter(tags=["company-profiles"])


def _db_path(request: Request) -> Path:
    return Path(request.app.state.db_path)


@router.post(
    PROFILES_COLLECTION_PATH,
    status_code=status.HTTP_201_CREATED,
    response_class=JSONResponse,
    summary="Save a CompanyProfile snapshot",
    response_description="Normalized profile, input assessment and save time",
)
def create_company_profile(
    request: Request,
    profile: CompanyProfile,
) -> JSONResponse:
    """Validate, assess, and save an immutable CompanyProfile snapshot."""
    try:
        payload = save_company_profile(_db_path(request), profile)
    except DuplicateProfileError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": CONFLICT_ERROR_CODE,
                "message": (
                    "A company profile snapshot with this trace_id already "
                    "exists and cannot be overwritten."
                ),
                "details": {"profile_trace_id": exc.trace_id},
            },
        ) from None
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=payload)


@router.get(
    PROFILE_ITEM_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Read a saved CompanyProfile snapshot",
    response_description="Normalized profile, input assessment and save time",
)
def read_company_profile(trace_id: str, request: Request) -> JSONResponse:
    """Return the saved snapshot for ``trace_id`` or a unified 404 error."""
    payload = get_company_profile(_db_path(request), trace_id)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": NOT_FOUND_ERROR_CODE,
                "message": "Company profile snapshot not found.",
                "details": {"profile_trace_id": trace_id},
            },
        )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)
