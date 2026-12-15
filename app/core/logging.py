"""Standard-library logging setup and privacy-preserving request logging.

Rules enforced here:

* Request logs contain only non-sensitive metadata: HTTP method, URL *path*
  (no query string), status code, duration and ``trace_id``.
* Request bodies, headers, enterprise aliases and free-text input are never
  logged.
* Detailed exceptions (including stack traces) are written to the server log
  only; HTTP responses never include them (see :mod:`app.core.errors`).
"""

from __future__ import annotations

import logging
import re
import sys
import time
import uuid
from typing import Any, TextIO

from app.core.config import normalize_log_level

LOGGER_NAME = "rag_planner"
REQUEST_LOGGER_NAME = "rag_planner.request"
ERROR_LOGGER_NAME = "rag_planner.errors"

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"

# Same safe shape as the contract-level trace_id: URL-safe, bounded length.
TRACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

TRACE_ID_HEADER = "x-request-id"


def _resolve_level(level: object) -> int:
    name = normalize_log_level(level)
    return getattr(logging, name, logging.INFO)


def new_trace_id() -> str:
    """Return a fresh URL-safe trace id."""
    return uuid.uuid4().hex


def sanitize_trace_id(value: object) -> str | None:
    """Return ``value`` when it is a safe trace id, otherwise ``None``."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or TRACE_ID_PATTERN.fullmatch(value) is None:
        return None
    return value


def get_header(scope: dict[str, Any], name: str) -> str | None:
    """Read a single ASGI request header (case-insensitive), decoded as latin-1."""
    wanted = name.lower().encode("latin-1")
    for key, raw_value in scope.get("headers") or ():
        if bytes(key).lower() == wanted:
            try:
                return bytes(raw_value).decode("latin-1")
            except Exception:  # pragma: no cover - defensive
                return None
    return None


def configure_logging(
    level: object = "INFO",
    *,
    stream: TextIO | None = None,
    force: bool = False,
) -> logging.Logger:
    """Configure the ``rag_planner`` logger (idempotent).

    The logger does not propagate to the root logger so that messages are not
    duplicated by server/test logging setups. ``stream`` and ``force`` exist
    for tests and embedding: pass an ``io.StringIO`` and ``force=True`` to
    capture the exact emitted log text.
    """
    logger = logging.getLogger(LOGGER_NAME)
    numeric_level = _resolve_level(level)
    logger.setLevel(numeric_level)
    logger.propagate = False

    if force or not logger.handlers:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # pragma: no cover - defensive
                pass
        handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
        handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT))
        handler.setLevel(logging.NOTSET)
        logger.addHandler(handler)
    else:
        for handler in logger.handlers:
            # The logger level is authoritative; handler levels stay open.
            handler.setLevel(logging.NOTSET)
    return logger


class RequestLoggingMiddleware:
    """Pure-ASGI middleware that assigns a trace id and logs request metadata.

    * Accepts a safe ``X-Request-ID`` request header, otherwise generates one.
    * Exposes it as ``request.state.trace_id`` for error handlers.
    * Echoes it in the ``X-Request-ID`` response header.
    * Logs one line per HTTP request: method, path, status, duration_ms,
      trace_id. Never logs bodies, query strings or other headers.
    """

    def __init__(self, app: Any) -> None:
        self.app = app
        self._logger = logging.getLogger(REQUEST_LOGGER_NAME)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        state = scope.get("state")
        if not isinstance(state, dict):
            state = {}
            scope["state"] = state
        trace_id = (
            sanitize_trace_id(get_header(scope, TRACE_ID_HEADER)) or new_trace_id()
        )
        state["trace_id"] = trace_id

        method = str(scope.get("method", ""))
        path = str(scope.get("path", ""))
        status_code = 500
        started_at = time.perf_counter()

        async def send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                raw_status = message.get("status", 500)
                try:
                    status_code = int(raw_status)
                except (TypeError, ValueError):  # pragma: no cover - defensive
                    status_code = 500
                headers = [
                    (key, value)
                    for key, value in (message.get("headers") or [])
                    if bytes(key).lower() != TRACE_ID_HEADER.encode("latin-1")
                ]
                headers.append(
                    (TRACE_ID_HEADER.encode("latin-1"), trace_id.encode("latin-1"))
                )
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = (time.perf_counter() - started_at) * 1000.0
            self._logger.info(
                "request method=%s path=%s status=%s duration_ms=%.2f trace_id=%s",
                method,
                path,
                status_code,
                duration_ms,
                trace_id,
            )
