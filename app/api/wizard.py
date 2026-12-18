"""Eight-step enterprise intake wizard JSON API (wizard drafts -> immutable
snapshot -> workload estimate -> traceable recommendation).

Endpoints under ``/api/v1/wizard``:

* ``GET  /steps`` — static step metadata (title + input group per step).
* ``POST /drafts`` — create an editable draft (201).
* ``GET  /drafts/{draft_id}`` — restore a draft after refresh.
* ``PUT  /drafts/{draft_id}`` — replace draft data / advance the current step.
* ``PATCH /drafts/{draft_id}`` — group-level merge update.
* ``POST /drafts/{draft_id}/save`` — explicit save (whole-draft replace).
* ``POST /drafts/{draft_id}/validate/step/{step}`` — per-step validation
  (steps 1..7 validate one input group; step 8 runs the complete validation).
* ``POST /drafts/{draft_id}/validate`` — complete structural + semantic
  validation with derived workload/document-size estimates (not persisted).
* ``POST /drafts/{draft_id}/submit`` — final validation, immutable
  ``CompanyProfile`` snapshot, stored workload estimates and a deterministic
  recommendation bound to snapshot + rule/catalog/architecture versions
  (201). ``blocked`` drafts are rejected with their hard conflicts and never
  generate a snapshot or a formal recommendation; repeated submission of an
  unchanged draft is rejected.
* ``GET  /drafts/{draft_id}/snapshot`` — read the bound snapshot, workload
  estimates, binding versions and recommendation (optionally by
  ``?snapshot_trace_id=...``; snapshots of other drafts are rejected).
* ``GET  /drafts/{draft_id}/recommendation`` — read the current binding;
  after the draft input changed the old result is returned marked
  ``state=stale`` / ``stale=true`` and is never presented as current.
* ``POST /drafts/{draft_id}/recommendation`` — request the current
  recommendation (idempotent); stale or not-submitted drafts are rejected.
* ``POST /drafts/{draft_id}/document-profiles/import`` — import a validated
  stage-5 ``DocumentProfile`` statistics JSON (the request body itself; the
  server never reads local directories or file paths), persist an immutable
  analysis record and bump the draft input revision.
* ``GET  /drafts/{draft_id}/document-profiles`` — list immutable analysis
  records bound to the draft (newest first, summary only).
* ``GET  /drafts/{draft_id}/document-profiles/{analysis_id}`` — read one
  analysis record including its original sanitized profile JSON.
* ``POST /drafts/{draft_id}/document-profiles/analyze`` — upload one or more
  local documents as multipart/form-data, analyze them in an isolated
  temporary directory with the offline analyzer CLI, import the resulting
  sanitized profile and discard the uploaded originals immediately.

Drafts are mutable and may be incomplete; snapshots are immutable. Errors use
the shared ``{"error": {"code", "message", "details", "trace_id"}}`` shape;
details contain only field paths, validation messages, identifiers and
assessment issues — never submitted values, secret text or filesystem paths.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Callable, NoReturn, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import (
    DOCUMENT_ANALYSIS_CONFLICT_ERROR_CODE,
    DOCUMENT_ANALYSIS_NOT_FOUND_ERROR_CODE,
    DOCUMENT_PROFILE_INVALID_ERROR_CODE,
    DOCUMENT_UPLOAD_INVALID_ERROR_CODE,
    WIZARD_ALREADY_SUBMITTED_ERROR_CODE,
    WIZARD_DRAFT_BLOCKED_ERROR_CODE,
    WIZARD_DRAFT_INCOMPLETE_ERROR_CODE,
    WIZARD_DRAFT_INVALID_ERROR_CODE,
    WIZARD_DRAFT_NOT_FOUND_ERROR_CODE,
    WIZARD_NOT_SUBMITTED_ERROR_CODE,
    WIZARD_OPERATION_FAILED_ERROR_CODE,
    WIZARD_RECOMMENDATION_NOT_FOUND_ERROR_CODE,
    WIZARD_RECOMMENDATION_STALE_ERROR_CODE,
    WIZARD_REVISION_CONFLICT_ERROR_CODE,
    WIZARD_SNAPSHOT_MISMATCH_ERROR_CODE,
    WIZARD_SNAPSHOT_NOT_FOUND_ERROR_CODE,
    WIZARD_STATE_CONFLICT_ERROR_CODE,
)
from app.core.upload_limits import DOCUMENT_UPLOAD_MAX_FILES
from app.core.document_profile_validation import (
    DOCUMENT_PROFILE_MAX_BYTES,
    DocumentProfileValidationError,
    parse_document_profile_json,
)
from app.schemas.common import (
    StrictModel,
    TraceId,
    non_blank_text,
)
from app.services.recommendation_engine import RecommendationEngineError
from app.services.recommendation_store import (
    ProfileBlockedError,
    ProfileNotFoundError,
    RecommendationStoreError,
)
from app.services.workload_profiling import WorkloadProfilingError
from app.services import document_analysis, document_upload, wizard_store
from app.services.document_analysis import (
    DocumentAnalysisConflictError,
    DocumentAnalysisInvalidError,
    DocumentAnalysisNotFoundError,
)
from app.services.document_upload import (
    DocumentUploadError,
    UploadedDocument,
)
from app.services.wizard_store import (
    WizardAlreadySubmittedError,
    WizardDraftBlockedError,
    WizardDraftIncompleteError,
    WizardDraftInvalidError,
    WizardDraftNotFoundError,
    WizardNotSubmittedError,
    WizardRecommendationNotFoundError,
    WizardRecommendationStaleError,
    WizardRevisionConflictError,
    WizardSnapshotMismatchError,
    WizardSnapshotNotFoundError,
    WizardStateConflictError,
    WizardStoreError,
)

__all__ = [
    "DraftCreateRequest",
    "DraftSaveRequest",
    "DraftUpdateRequest",
    "FinalValidateRequest",
    "RecommendationRequestBody",
    "StepValidateRequest",
    "SubmitRequest",
    "router",
]

WIZARD_BASE_PATH = "/api/v1/wizard"
WIZARD_STEPS_PATH = f"{WIZARD_BASE_PATH}/steps"
WIZARD_DRAFTS_PATH = f"{WIZARD_BASE_PATH}/drafts"
WIZARD_DRAFT_PATH = f"{WIZARD_BASE_PATH}/drafts/{{draft_id}}"
WIZARD_DRAFT_SAVE_PATH = f"{WIZARD_DRAFT_PATH}/save"
WIZARD_DRAFT_VALIDATE_STEP_PATH = f"{WIZARD_DRAFT_PATH}/validate/step/{{step}}"
WIZARD_DRAFT_VALIDATE_PATH = f"{WIZARD_DRAFT_PATH}/validate"
WIZARD_DRAFT_SUBMIT_PATH = f"{WIZARD_DRAFT_PATH}/submit"
WIZARD_DRAFT_SNAPSHOT_PATH = f"{WIZARD_DRAFT_PATH}/snapshot"
WIZARD_DRAFT_RECOMMENDATION_PATH = f"{WIZARD_DRAFT_PATH}/recommendation"
WIZARD_DRAFT_DOCUMENT_PROFILES_PATH = f"{WIZARD_DRAFT_PATH}/document-profiles"
WIZARD_DRAFT_DOCUMENT_PROFILE_IMPORT_PATH = (
    f"{WIZARD_DRAFT_PATH}/document-profiles/import"
)
WIZARD_DRAFT_DOCUMENT_PROFILE_PATH = (
    f"{WIZARD_DRAFT_PATH}/document-profiles/{{analysis_id}}"
)
WIZARD_DRAFT_DOCUMENT_PROFILE_ANALYZE_PATH = (
    f"{WIZARD_DRAFT_PATH}/document-profiles/analyze"
)

router = APIRouter(tags=["wizard"])

_T = TypeVar("_T")


class DraftCreateRequest(StrictModel):
    """Create a draft; ``draft_data`` may be empty or partial."""

    title: non_blank_text(200) | None = None
    draft_data: dict[str, Any] = Field(default_factory=dict)
    current_step: int = Field(default=1, ge=1, le=8, strict=True)


class DraftUpdateRequest(StrictModel):
    """Update a draft: at least one of ``draft_data`` / ``current_step``."""

    draft_data: dict[str, Any] | None = None
    current_step: int | None = Field(default=None, ge=1, le=8, strict=True)
    expected_revision: int | None = Field(default=None, ge=1, strict=True)


class DraftSaveRequest(StrictModel):
    """Explicit save of the whole draft data (and optionally the current step)."""

    draft_data: dict[str, Any]
    current_step: int | None = Field(default=None, ge=1, le=8, strict=True)
    expected_revision: int | None = Field(default=None, ge=1, strict=True)


class StepValidateRequest(StrictModel):
    """Validate either the stored draft or a not-yet-saved draft override."""

    draft_data: dict[str, Any] | None = None


class FinalValidateRequest(StrictModel):
    """Complete validation, optionally over an unsaved draft override."""

    draft_data: dict[str, Any] | None = None


class SubmitRequest(StrictModel):
    """Submit the stored draft as an immutable snapshot."""

    expected_revision: int | None = Field(default=None, ge=1, strict=True)


class RecommendationRequestBody(StrictModel):
    """Optionally pin the snapshot the caller believes is current."""

    snapshot_trace_id: TraceId | None = None


def _db_path(request: Request) -> Path:
    return Path(request.app.state.db_path)


def _fail(
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
) -> NoReturn:
    raise HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, "details": details},
    )


def _execute(operation: Callable[[], _T]) -> _T:
    """Run a store operation and translate domain errors into unified HTTP errors."""
    try:
        return operation()
    except WizardDraftNotFoundError as exc:
        _fail(
            status.HTTP_404_NOT_FOUND,
            WIZARD_DRAFT_NOT_FOUND_ERROR_CODE,
            "Wizard draft not found.",
            {"draft_id": exc.draft_id},
        )
    except WizardDraftInvalidError as exc:
        _fail(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            WIZARD_DRAFT_INVALID_ERROR_CODE,
            "Wizard draft input failed validation.",
            {"errors": list(exc.errors)},
        )
    except WizardRevisionConflictError as exc:
        _fail(
            status.HTTP_409_CONFLICT,
            WIZARD_REVISION_CONFLICT_ERROR_CODE,
            "Wizard draft was changed by another request; reload and retry.",
            {
                "draft_id": exc.draft_id,
                "current_revision": exc.current_revision,
            },
        )
    except WizardStateConflictError as exc:
        _fail(
            status.HTTP_409_CONFLICT,
            WIZARD_STATE_CONFLICT_ERROR_CODE,
            "Wizard draft is busy and cannot accept this operation right now.",
            {"draft_id": exc.draft_id, "status": exc.status},
        )
    except WizardAlreadySubmittedError as exc:
        _fail(
            status.HTTP_409_CONFLICT,
            WIZARD_ALREADY_SUBMITTED_ERROR_CODE,
            "This draft revision has already been submitted; edit the draft to create a new revision.",
            {
                "draft_id": exc.draft_id,
                "revision": exc.revision,
                "snapshot_trace_id": exc.snapshot_trace_id,
                "recommendation_id": exc.recommendation_id,
            },
        )
    except WizardDraftIncompleteError as exc:
        result = exc.result
        _fail(
            status.HTTP_409_CONFLICT,
            WIZARD_DRAFT_INCOMPLETE_ERROR_CODE,
            "Wizard draft is incomplete or structurally invalid and cannot be submitted.",
            {
                "draft_id": result.get("draft_id"),
                "revision": result.get("revision"),
                "status": result.get("status"),
                "missing_fields": result.get("missing_fields", []),
                "errors": result.get("errors", []),
                "step_results": result.get("step_results", []),
            },
        )
    except WizardDraftBlockedError as exc:
        _fail(
            status.HTTP_409_CONFLICT,
            WIZARD_DRAFT_BLOCKED_ERROR_CODE,
            "Wizard draft is blocked by hard conflicts and cannot generate a formal recommendation.",
            {
                "draft_id": exc.draft_id,
                "revision": exc.revision,
                "snapshot_trace_id": exc.snapshot_trace_id,
                "assessment": exc.assessment,
            },
        )
    except WizardNotSubmittedError as exc:
        _fail(
            status.HTTP_409_CONFLICT,
            WIZARD_NOT_SUBMITTED_ERROR_CODE,
            "Wizard draft has not been submitted yet.",
            {"draft_id": exc.draft_id},
        )
    except WizardRecommendationNotFoundError as exc:
        _fail(
            status.HTTP_404_NOT_FOUND,
            WIZARD_RECOMMENDATION_NOT_FOUND_ERROR_CODE,
            "No recommendation exists for this wizard draft yet.",
            {"draft_id": exc.draft_id},
        )
    except WizardRecommendationStaleError as exc:
        _fail(
            status.HTTP_409_CONFLICT,
            WIZARD_RECOMMENDATION_STALE_ERROR_CODE,
            "The draft input changed after submission; the previous recommendation is stale and is not current.",
            {
                "draft_id": exc.draft_id,
                "snapshot_trace_id": exc.snapshot_trace_id,
                "recommendation_id": exc.recommendation_id,
                "stale": True,
            },
        )
    except WizardSnapshotNotFoundError as exc:
        _fail(
            status.HTTP_404_NOT_FOUND,
            WIZARD_SNAPSHOT_NOT_FOUND_ERROR_CODE,
            "Wizard snapshot not found.",
            {"draft_id": exc.draft_id},
        )
    except WizardSnapshotMismatchError as exc:
        _fail(
            status.HTTP_403_FORBIDDEN,
            WIZARD_SNAPSHOT_MISMATCH_ERROR_CODE,
            "The referenced snapshot is not bound to this wizard draft.",
            {"draft_id": exc.draft_id},
        )
    except DocumentProfileValidationError as exc:
        _fail(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            DOCUMENT_PROFILE_INVALID_ERROR_CODE,
            "DocumentProfile failed contract validation.",
            exc.to_dict(),
        )
    except DocumentAnalysisInvalidError:
        _fail(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            DOCUMENT_PROFILE_INVALID_ERROR_CODE,
            "DocumentProfile failed contract validation.",
            {
                "errors": [
                    {
                        "field": "$",
                        "message": "DocumentProfile statistics could not be processed.",
                    }
                ],
                "error_count": 1,
            },
        )
    except DocumentAnalysisNotFoundError as exc:
        _fail(
            status.HTTP_404_NOT_FOUND,
            DOCUMENT_ANALYSIS_NOT_FOUND_ERROR_CODE,
            "Document analysis record not found.",
            {"draft_id": exc.draft_id, "analysis_id": exc.analysis_id},
        )
    except DocumentAnalysisConflictError as exc:
        _fail(
            status.HTTP_409_CONFLICT,
            DOCUMENT_ANALYSIS_CONFLICT_ERROR_CODE,
            "Document analysis import conflicts with the current draft state.",
            {"message": exc.message},
        )
    except DocumentUploadError as exc:
        _fail(
            exc.status_code,
            exc.code,
            exc.message,
            exc.details,
        )
    except (
        WizardStoreError,
        WorkloadProfilingError,
        RecommendationEngineError,
        RecommendationStoreError,
        ProfileBlockedError,
        ProfileNotFoundError,
        sqlite3.Error,
        ValidationError,
    ):
        # Fail closed: diagnostics stay in server logs, never in responses.
        _fail(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            WIZARD_OPERATION_FAILED_ERROR_CODE,
            "Wizard operation failed.",
            None,
        )


@router.get(
    WIZARD_STEPS_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="List wizard step metadata",
)
def list_wizard_steps() -> JSONResponse:
    """Return the static step -> input-group mapping (no user data)."""
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"steps": wizard_store.steps_metadata()},
    )


@router.post(
    WIZARD_DRAFTS_PATH,
    status_code=status.HTTP_201_CREATED,
    response_class=JSONResponse,
    summary="Create a wizard draft",
)
def create_wizard_draft(request: Request, body: DraftCreateRequest) -> JSONResponse:
    """Create an empty or partially filled editable draft."""
    payload = _execute(
        lambda: wizard_store.create_draft(
            _db_path(request),
            title=body.title,
            draft_data=body.draft_data,
            current_step=body.current_step,
        )
    )
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=payload)


@router.post(
    WIZARD_DRAFT_DOCUMENT_PROFILE_ANALYZE_PATH,
    status_code=status.HTTP_201_CREATED,
    response_class=JSONResponse,
    summary="Upload local documents, analyze them offline and import the profile",
)
async def analyze_wizard_document_profile(
    draft_id: str,
    request: Request,
    expected_revision: int | None = Query(default=None, ge=1),
) -> JSONResponse:
    """One-shot multipart upload analysis.

    Selected documents are uploaded to this local service, copied under
    generic temporary names (never the original filename), analyzed by the
    offline CLI in an isolated child process, imported through the immutable stage-5
    importer and deleted immediately. No document text, filename, raw path,
    analyzer stderr or server directory listing is read, persisted or
    returned.
    """
    content_type = (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
    )
    if content_type != "multipart/form-data":
        _fail(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            DOCUMENT_UPLOAD_INVALID_ERROR_CODE,
            "Document upload requires a multipart/form-data body.",
        )
    try:
        form = await request.form(
            max_files=DOCUMENT_UPLOAD_MAX_FILES + 1,
            max_fields=4,
        )
    except StarletteHTTPException:
        _fail(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            DOCUMENT_UPLOAD_INVALID_ERROR_CODE,
            "The uploaded form is invalid.",
            {"field": "form", "max_files": DOCUMENT_UPLOAD_MAX_FILES},
        )
    except Exception:
        _fail(
            status.HTTP_400_BAD_REQUEST,
            DOCUMENT_UPLOAD_INVALID_ERROR_CODE,
            "The uploaded form could not be read.",
        )

    try:
        allowed_fields = {"files", "source_label", "representativeness", "strategy", "seed"}
        for key in form.keys():
            if key not in allowed_fields:
                _fail(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    DOCUMENT_UPLOAD_INVALID_ERROR_CODE,
                    "Unknown upload form field.",
                    {"field": str(key)[:64]},
                )
        scalar_fields: dict[str, str] = {}
        for key in ("source_label", "representativeness", "strategy", "seed"):
            values = form.getlist(key)
            if len(values) > 1:
                _fail(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    DOCUMENT_UPLOAD_INVALID_ERROR_CODE,
                    "Upload form fields must not be repeated.",
                    {"field": key},
                )
            if values:
                value = values[0]
                if not isinstance(value, str):
                    _fail(
                        status.HTTP_422_UNPROCESSABLE_ENTITY,
                        DOCUMENT_UPLOAD_INVALID_ERROR_CODE,
                        "Upload form fields must be text values.",
                        {"field": key},
                    )
                scalar_fields[key] = value
        file_values = form.getlist("files")
        if not file_values or any(not isinstance(value, UploadFile) for value in file_values):
            _fail(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                DOCUMENT_UPLOAD_INVALID_ERROR_CODE,
                "At least one uploaded document is required.",
                {"field": "files"},
            )
        uploads = [
            UploadedDocument(
                filename=value.filename or "",
                stream=value.file,
                size=getattr(value, "size", None),
            )
            for value in file_values
        ]
        options = document_upload.parse_upload_options(scalar_fields)
        payload = await run_in_threadpool(
            lambda: _execute(
                lambda: document_upload.analyze_uploaded_documents(
                    _db_path(request),
                    draft_id,
                    uploads,
                    expected_revision=expected_revision,
                    options=options,
                )
            )
        )
    except DocumentUploadError as exc:
        _fail(exc.status_code, exc.code, exc.message, exc.details)
    finally:
        await form.close()
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=payload)


@router.get(
    WIZARD_DRAFT_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Read a wizard draft (refresh restore)",
)
def read_wizard_draft(draft_id: str, request: Request) -> JSONResponse:
    payload = _execute(lambda: wizard_store.get_draft(_db_path(request), draft_id))
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


def _update_draft(
    request: Request,
    draft_id: str,
    body: DraftUpdateRequest,
    *,
    merge: bool,
) -> JSONResponse:
    if body.draft_data is None and body.current_step is None:
        _fail(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            WIZARD_DRAFT_INVALID_ERROR_CODE,
            "Wizard draft update is empty.",
            {
                "errors": [
                    {
                        "field": "body",
                        "message": "Provide draft_data and/or current_step",
                        "type": "value_error",
                    }
                ]
            },
        )
    kwargs: dict[str, Any] = {
        "expected_revision": body.expected_revision,
        "merge": merge,
    }
    if body.draft_data is not None:
        kwargs["draft_data"] = body.draft_data
    if body.current_step is not None:
        kwargs["current_step"] = body.current_step
    payload = _execute(
        lambda: wizard_store.update_draft(_db_path(request), draft_id, **kwargs)
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


@router.put(
    WIZARD_DRAFT_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Update a wizard draft (whole-draft replace)",
)
def replace_wizard_draft(
    draft_id: str, request: Request, body: DraftUpdateRequest
) -> JSONResponse:
    """Replace ``draft_data`` as a whole (or only change ``current_step``)."""
    return _update_draft(request, draft_id, body, merge=False)


@router.patch(
    WIZARD_DRAFT_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Update a wizard draft (group-level merge)",
)
def patch_wizard_draft(
    draft_id: str, request: Request, body: DraftUpdateRequest
) -> JSONResponse:
    """Merge the provided top-level groups; omitted groups stay untouched."""
    return _update_draft(request, draft_id, body, merge=True)


@router.post(
    WIZARD_DRAFT_SAVE_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Save a wizard draft",
)
def save_wizard_draft(
    draft_id: str, request: Request, body: DraftSaveRequest
) -> JSONResponse:
    """Explicit save with whole-draft replace semantics."""
    kwargs: dict[str, Any] = {
        "draft_data": body.draft_data,
        "expected_revision": body.expected_revision,
    }
    if body.current_step is not None:
        kwargs["current_step"] = body.current_step
    payload = _execute(
        lambda: wizard_store.save_draft(_db_path(request), draft_id, **kwargs)
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


@router.post(
    WIZARD_DRAFT_VALIDATE_STEP_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Validate one wizard step",
)
def validate_wizard_step(
    draft_id: str,
    step: int,
    request: Request,
    body: StepValidateRequest | None = None,
) -> JSONResponse:
    override: Any = wizard_store.DRAFT_DATA_UNSET
    if body is not None and body.draft_data is not None:
        override = body.draft_data
    payload = _execute(
        lambda: wizard_store.validate_step(
            _db_path(request), draft_id, step, draft_data=override
        )
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


@router.post(
    WIZARD_DRAFT_VALIDATE_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Complete validation of the wizard draft",
)
def validate_wizard_final(
    draft_id: str,
    request: Request,
    body: FinalValidateRequest | None = None,
) -> JSONResponse:
    override: Any = wizard_store.DRAFT_DATA_UNSET
    if body is not None and body.draft_data is not None:
        override = body.draft_data
    payload = _execute(
        lambda: wizard_store.validate_final(
            _db_path(request), draft_id, draft_data=override
        )
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


@router.post(
    WIZARD_DRAFT_SUBMIT_PATH,
    status_code=status.HTTP_201_CREATED,
    response_class=JSONResponse,
    summary="Submit the wizard draft as an immutable snapshot",
)
def submit_wizard_draft(
    draft_id: str,
    request: Request,
    body: SubmitRequest | None = None,
) -> JSONResponse:
    """Validate, snapshot, profile workload and generate the recommendation."""
    expected_revision = body.expected_revision if body is not None else None
    payload = _execute(
        lambda: wizard_store.submit_draft(
            _db_path(request), draft_id, expected_revision=expected_revision
        )
    )
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=payload)


@router.get(
    WIZARD_DRAFT_SNAPSHOT_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Read the snapshot bound to a wizard draft",
)
def read_wizard_snapshot(
    draft_id: str,
    request: Request,
    snapshot_trace_id: TraceId | None = Query(default=None),
) -> JSONResponse:
    payload = _execute(
        lambda: wizard_store.get_snapshot(
            _db_path(request), draft_id, trace_id=snapshot_trace_id
        )
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


@router.get(
    WIZARD_DRAFT_RECOMMENDATION_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Read the current recommendation binding of a wizard draft",
)
def read_wizard_recommendation(
    draft_id: str,
    request: Request,
    snapshot_trace_id: TraceId | None = Query(default=None),
) -> JSONResponse:
    """Return the bound recommendation; stale results are explicitly marked."""
    payload = _execute(
        lambda: wizard_store.get_current_recommendation(
            _db_path(request), draft_id, snapshot_trace_id=snapshot_trace_id
        )
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


@router.post(
    WIZARD_DRAFT_RECOMMENDATION_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Request the current recommendation of a submitted wizard draft",
)
def request_wizard_recommendation(
    draft_id: str,
    request: Request,
    body: RecommendationRequestBody | None = None,
) -> JSONResponse:
    snapshot_trace_id = body.snapshot_trace_id if body is not None else None
    payload = _execute(
        lambda: wizard_store.request_current_recommendation(
            _db_path(request), draft_id, snapshot_trace_id=snapshot_trace_id
        )
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


def _parse_document_profile_body(body: bytes) -> Any:
    """Parse the raw request body as a DocumentProfile without ever crashing."""
    try:
        return parse_document_profile_json(body, max_bytes=DOCUMENT_PROFILE_MAX_BYTES)
    except DocumentProfileValidationError:
        raise
    except Exception:
        # Defensive: parser anomalies (encoding/depth/memory) must map to a
        # safe validation error and never terminate the worker process.
        _fail(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            DOCUMENT_PROFILE_INVALID_ERROR_CODE,
            "DocumentProfile failed contract validation.",
            {
                "errors": [
                    {"field": "$", "message": "payload is not a valid DocumentProfile"}
                ],
                "error_count": 1,
            },
        )


@router.post(
    WIZARD_DRAFT_DOCUMENT_PROFILE_IMPORT_PATH,
    status_code=status.HTTP_201_CREATED,
    response_class=JSONResponse,
    summary="Import a DocumentProfile statistics JSON into a wizard draft",
)
async def import_wizard_document_profile(
    draft_id: str,
    request: Request,
    expected_revision: int | None = Query(default=None, ge=1),
) -> JSONResponse:
    """Validate/import the statistics JSON and bump the draft input revision.

    Only the request body is read; no server-side directory or path is
    accepted, and only the sanitized sample label is persisted.
    """
    content_type = (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
    )
    if content_type and content_type != "application/json" and not content_type.endswith("+json"):
        _fail(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            DOCUMENT_PROFILE_INVALID_ERROR_CODE,
            "DocumentProfile import requires an application/json body.",
        )
    try:
        body = await request.body()
    except Exception:
        _fail(
            status.HTTP_400_BAD_REQUEST,
            DOCUMENT_PROFILE_INVALID_ERROR_CODE,
            "DocumentProfile payload could not be read.",
        )
    if len(body) > DOCUMENT_PROFILE_MAX_BYTES:
        _fail(
            413,
            "payload_too_large",
            "Request payload too large.",
            {"max_bytes": DOCUMENT_PROFILE_MAX_BYTES},
        )
    payload = _execute(
        lambda: document_analysis.import_document_profile(
            _db_path(request),
            draft_id,
            _parse_document_profile_body(body),
            expected_revision=expected_revision,
        )
    )
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=payload)


@router.get(
    WIZARD_DRAFT_DOCUMENT_PROFILES_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="List immutable document analysis records of a wizard draft",
)
def list_wizard_document_profiles(
    draft_id: str,
    request: Request,
) -> JSONResponse:
    payload = _execute(
        lambda: document_analysis.list_analyses(_db_path(request), draft_id)
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)


@router.get(
    WIZARD_DRAFT_DOCUMENT_PROFILE_PATH,
    status_code=status.HTTP_200_OK,
    response_class=JSONResponse,
    summary="Read one immutable document analysis record",
)
def read_wizard_document_profile(
    draft_id: str,
    analysis_id: str,
    request: Request,
) -> JSONResponse:
    payload = _execute(
        lambda: document_analysis.get_analysis(
            _db_path(request), draft_id, analysis_id
        )
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=payload)
