"""Unified JSON error responses and exception handlers.

Every error returned by the API has this shape::

    {"error": {"code": "...", "message": "...", "details": ..., "trace_id": "..."}}

* ``code`` is a stable, machine-readable string (e.g. ``validation_error``).
* ``message`` is a short human-readable summary; never a stack trace.
* ``details`` carries structured, non-sensitive extra information (for
  request validation: field path, message and type only — never the rejected
  input value).
* ``trace_id`` matches the ``X-Request-ID`` response header and the server
  request log so support can correlate a response with a server log line.

Internal exceptions are logged with a full stack trace on the server side
only; the HTTP response for an unhandled exception is always a generic
``internal_error``.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import APP_VERSION
from app.core.logging import (
    ERROR_LOGGER_NAME,
    TRACE_ID_HEADER,
    new_trace_id,
    sanitize_trace_id,
)

__all__ = [
    "BENCHMARK_CALIBRATION_CONFLICT_ERROR_CODE",
    "BENCHMARK_CALIBRATION_FAILED_ERROR_CODE",
    "BENCHMARK_CALIBRATION_INVALID_ERROR_CODE",
    "BENCHMARK_CALIBRATION_NOT_CONFIRMED_ERROR_CODE",
    "BENCHMARK_CALIBRATION_NOT_FOUND_ERROR_CODE",
    "BENCHMARK_DOCUMENT_INVALID_ERROR_CODE",
    "BENCHMARK_EVAL_SET_NOT_FOUND_ERROR_CODE",
    "BENCHMARK_MAPPING_NOT_FOUND_ERROR_CODE",
    "BENCHMARK_OPERATION_FAILED_ERROR_CODE",
    "BENCHMARK_PROTOCOL_NOT_FOUND_ERROR_CODE",
    "BENCHMARK_RECOMPUTE_FAILED_ERROR_CODE",
    "BENCHMARK_RUN_NOT_FOUND_ERROR_CODE",
    "BENCHMARK_RUN_SNAPSHOT_INVALID_ERROR_CODE",
    "BENCHMARK_TRACE_NOT_FOUND_ERROR_CODE",
    "COMPANY_PROFILE_BLOCKED_ERROR_CODE",
    "COMPANY_PROFILE_CONFLICT_ERROR_CODE",
    "COMPANY_PROFILE_NOT_FOUND_ERROR_CODE",
    "DOCUMENT_ANALYSIS_CONFLICT_ERROR_CODE",
    "DOCUMENT_ANALYSIS_FAILED_ERROR_CODE",
    "DOCUMENT_ANALYSIS_NOT_FOUND_ERROR_CODE",
    "DOCUMENT_ANALYSIS_TIMEOUT_ERROR_CODE",
    "DOCUMENT_PROFILE_INVALID_ERROR_CODE",
    "DOCUMENT_UPLOAD_BUSY_ERROR_CODE",
    "DOCUMENT_UPLOAD_INVALID_ERROR_CODE",
    "ERROR_CODE_BY_STATUS",
    "RECOMMENDATION_GENERATION_FAILED_ERROR_CODE",
    "RECOMMENDATION_NOT_FOUND_ERROR_CODE",
    "REPORT_EXPORT_FAILED_ERROR_CODE",
    "REPORT_GENERATION_FAILED_ERROR_CODE",
    "REPORT_NOT_FOUND_ERROR_CODE",
    "REPORT_STALE_ERROR_CODE",
    "WIZARD_ALREADY_SUBMITTED_ERROR_CODE",
    "WIZARD_DRAFT_BLOCKED_ERROR_CODE",
    "WIZARD_DRAFT_INCOMPLETE_ERROR_CODE",
    "WIZARD_DRAFT_INVALID_ERROR_CODE",
    "WIZARD_DRAFT_NOT_FOUND_ERROR_CODE",
    "WIZARD_NOT_SUBMITTED_ERROR_CODE",
    "WIZARD_OPERATION_FAILED_ERROR_CODE",
    "WIZARD_RECOMMENDATION_NOT_FOUND_ERROR_CODE",
    "WIZARD_RECOMMENDATION_STALE_ERROR_CODE",
    "WIZARD_REVISION_CONFLICT_ERROR_CODE",
    "WIZARD_SNAPSHOT_MISMATCH_ERROR_CODE",
    "WIZARD_SNAPSHOT_NOT_FOUND_ERROR_CODE",
    "WIZARD_STATE_CONFLICT_ERROR_CODE",
    "code_for_status",
    "error_response",
    "get_trace_id",
    "register_exception_handlers",
]

# Business error codes shared across the API. They are centralized here so
# every router uses the same stable machine-readable strings.
COMPANY_PROFILE_CONFLICT_ERROR_CODE = "company_profile_conflict"
COMPANY_PROFILE_NOT_FOUND_ERROR_CODE = "company_profile_not_found"
COMPANY_PROFILE_BLOCKED_ERROR_CODE = "company_profile_blocked"
RECOMMENDATION_NOT_FOUND_ERROR_CODE = "recommendation_not_found"
RECOMMENDATION_GENERATION_FAILED_ERROR_CODE = "recommendation_generation_failed"
REPORT_NOT_FOUND_ERROR_CODE = "report_not_found"
REPORT_GENERATION_FAILED_ERROR_CODE = "report_generation_failed"
REPORT_EXPORT_FAILED_ERROR_CODE = "report_export_failed"
REPORT_STALE_ERROR_CODE = "report_stale"
WIZARD_DRAFT_NOT_FOUND_ERROR_CODE = "wizard_draft_not_found"
WIZARD_DRAFT_INVALID_ERROR_CODE = "wizard_draft_invalid"
WIZARD_REVISION_CONFLICT_ERROR_CODE = "wizard_revision_conflict"
WIZARD_STATE_CONFLICT_ERROR_CODE = "wizard_state_conflict"
WIZARD_ALREADY_SUBMITTED_ERROR_CODE = "wizard_already_submitted"
WIZARD_DRAFT_INCOMPLETE_ERROR_CODE = "wizard_draft_incomplete"
WIZARD_DRAFT_BLOCKED_ERROR_CODE = "wizard_draft_blocked"
WIZARD_NOT_SUBMITTED_ERROR_CODE = "wizard_not_submitted"
WIZARD_RECOMMENDATION_NOT_FOUND_ERROR_CODE = "wizard_recommendation_not_found"
WIZARD_RECOMMENDATION_STALE_ERROR_CODE = "wizard_recommendation_stale"
WIZARD_SNAPSHOT_NOT_FOUND_ERROR_CODE = "wizard_snapshot_not_found"
WIZARD_SNAPSHOT_MISMATCH_ERROR_CODE = "wizard_snapshot_mismatch"
WIZARD_OPERATION_FAILED_ERROR_CODE = "wizard_operation_failed"
DOCUMENT_PROFILE_INVALID_ERROR_CODE = "document_profile_invalid"
DOCUMENT_ANALYSIS_NOT_FOUND_ERROR_CODE = "document_analysis_not_found"
DOCUMENT_ANALYSIS_CONFLICT_ERROR_CODE = "document_analysis_conflict"
DOCUMENT_ANALYSIS_FAILED_ERROR_CODE = "document_analysis_failed"
DOCUMENT_ANALYSIS_TIMEOUT_ERROR_CODE = "document_analysis_timeout"
DOCUMENT_UPLOAD_INVALID_ERROR_CODE = "document_upload_invalid"
DOCUMENT_UPLOAD_BUSY_ERROR_CODE = "document_upload_busy"
BENCHMARK_DOCUMENT_INVALID_ERROR_CODE = "benchmark_document_invalid"
BENCHMARK_PROTOCOL_NOT_FOUND_ERROR_CODE = "benchmark_protocol_not_found"
BENCHMARK_EVAL_SET_NOT_FOUND_ERROR_CODE = "benchmark_eval_set_not_found"
BENCHMARK_MAPPING_NOT_FOUND_ERROR_CODE = "benchmark_mapping_not_found"
BENCHMARK_RUN_NOT_FOUND_ERROR_CODE = "benchmark_run_not_found"
BENCHMARK_TRACE_NOT_FOUND_ERROR_CODE = "benchmark_trace_not_found"
BENCHMARK_RUN_SNAPSHOT_INVALID_ERROR_CODE = "benchmark_run_snapshot_invalid"
BENCHMARK_CALIBRATION_NOT_FOUND_ERROR_CODE = "benchmark_calibration_not_found"
BENCHMARK_CALIBRATION_NOT_CONFIRMED_ERROR_CODE = (
    "benchmark_calibration_not_confirmed"
)
BENCHMARK_CALIBRATION_INVALID_ERROR_CODE = "benchmark_calibration_invalid"
BENCHMARK_CALIBRATION_CONFLICT_ERROR_CODE = "benchmark_calibration_conflict"
BENCHMARK_CALIBRATION_FAILED_ERROR_CODE = "benchmark_calibration_failed"
BENCHMARK_RECOMPUTE_FAILED_ERROR_CODE = "benchmark_recompute_failed"
BENCHMARK_OPERATION_FAILED_ERROR_CODE = "benchmark_operation_failed"

ERROR_CODE_BY_STATUS: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "too_many_requests",
    500: "internal_error",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}

DEFAULT_MESSAGE_BY_STATUS: dict[int, str] = {
    400: "Bad request.",
    401: "Authentication required.",
    403: "Forbidden.",
    404: "Resource not found.",
    405: "Method not allowed.",
    409: "Conflict.",
    413: "Request payload too large.",
    415: "Unsupported media type.",
    422: "Request validation failed.",
    429: "Too many requests.",
    500: "Internal server error.",
    502: "Bad gateway.",
    503: "Service unavailable.",
    504: "Gateway timeout.",
}

_INTERNAL_ERROR_MESSAGE = "Internal server error."
_MAX_FIELD_LENGTH = 200
_MAX_MESSAGE_LENGTH = 500

_error_logger = logging.getLogger(ERROR_LOGGER_NAME)


def code_for_status(status_code: int) -> str:
    """Return the stable error code for an HTTP status code."""
    return ERROR_CODE_BY_STATUS.get(status_code, "http_error")


def get_trace_id(request: Request) -> str:
    """Return the trace id assigned by the request-logging middleware."""
    raw = getattr(request.state, "trace_id", None)
    return sanitize_trace_id(raw) or new_trace_id()


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
    trace_id: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Build a unified error :class:`JSONResponse`."""
    resolved_trace_id = sanitize_trace_id(trace_id) or new_trace_id()
    payload = {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "trace_id": resolved_trace_id,
        }
    }
    response_headers = dict(headers or {})
    response_headers[TRACE_ID_HEADER] = resolved_trace_id
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers=response_headers,
    )


def _format_validation_details(exc: RequestValidationError) -> list[dict[str, Any]]:
    """Extract field, message and type from validation errors, never input."""
    details: list[dict[str, Any]] = []
    for item in exc.errors():
        if not isinstance(item, Mapping):
            continue
        location = item.get("loc") or ()
        parts = []
        for part in location:
            text = str(part)
            if text.startswith("body") and not parts:
                text = "body"
            parts.append(text)
        field = ".".join(parts)[: _MAX_FIELD_LENGTH]
        message = str(item.get("msg", "Invalid value."))[: _MAX_MESSAGE_LENGTH]
        detail_type = str(item.get("type", "value_error"))[: _MAX_FIELD_LENGTH]
        details.append({"field": field, "message": message, "type": detail_type})
    return details


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    trace_id = get_trace_id(request)
    return error_response(
        422,
        "validation_error",
        DEFAULT_MESSAGE_BY_STATUS[422],
        details=_format_validation_details(exc),
        trace_id=trace_id,
    )


async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    trace_id = get_trace_id(request)
    status_code = int(exc.status_code)
    code = code_for_status(status_code)
    details: Any = None
    message = DEFAULT_MESSAGE_BY_STATUS.get(status_code, "HTTP error.")
    detail = exc.detail

    if isinstance(detail, str) and detail:
        message = detail[: _MAX_MESSAGE_LENGTH]
    elif isinstance(detail, Mapping):
        supplied_code = detail.get("code")
        if isinstance(supplied_code, str) and supplied_code.strip():
            code = supplied_code.strip()
        supplied_message = detail.get("message")
        if isinstance(supplied_message, str) and supplied_message.strip():
            message = supplied_message[: _MAX_MESSAGE_LENGTH]
        if "details" in detail:
            details = detail.get("details")
        elif supplied_code is None and supplied_message is None:
            details = dict(detail)
    elif detail is not None and not isinstance(detail, str):
        details = detail

    if status_code >= 500:
        _error_logger.error(
            "http_error trace_id=%s status=%s method=%s path=%s detail=%s",
            trace_id,
            status_code,
            request.method,
            request.url.path,
            message,
        )

    return error_response(
        status_code,
        code,
        message,
        details=details,
        trace_id=trace_id,
        headers=exc.headers,
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    trace_id = get_trace_id(request)
    # Full stack trace goes to the server log only, never to the response.
    _error_logger.exception(
        "unhandled_exception trace_id=%s method=%s path=%s app_version=%s",
        trace_id,
        request.method,
        request.url.path,
        APP_VERSION,
    )
    return error_response(
        500,
        "internal_error",
        _INTERNAL_ERROR_MESSAGE,
        details=None,
        trace_id=trace_id,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register the unified error handlers on ``app``."""
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
