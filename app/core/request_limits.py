"""Bounded request-body guard for the eight-step wizard JSON API.

The wizard accepts structured draft data (including pasted analysis-result
JSON) and stores it in SQLite. To keep a single draft from exhausting memory
or disk, write requests under ``/api/v1/wizard`` are bounded:

* body size: at most :data:`WIZARD_MAX_BODY_BYTES` (1,000,000 bytes). Larger
  bodies are rejected with HTTP 413 ``payload_too_large`` before reaching the
  route;
* JSON nesting depth: at most :data:`WIZARD_MAX_JSON_DEPTH` (32 container
  levels). Deeper bodies are rejected with HTTP 422 ``wizard_draft_invalid``
  (same code as other draft validation errors, details only contain the
  field ``body`` and a fixed message — never the rejected input).

Only ``POST`` / ``PUT`` / ``PATCH`` requests whose path is
``/api/v1/wizard`` or starts with ``/api/v1/wizard/`` are limited. Other API
routes and the HTML pages are untouched. Malformed JSON is passed through so
FastAPI's shared validation handler returns the usual unified ``422`` error.

The middleware is installed *inside* ``RequestLoggingMiddleware`` (added
before it in :func:`app.main.create_app`) so every rejection still carries
the same ``trace_id`` in the JSON error and the ``X-Request-ID`` header.
"""

from __future__ import annotations

import json
from typing import Any

from app.core.errors import error_response
from app.core.logging import (
    TRACE_ID_HEADER,
    get_header,
    new_trace_id,
    sanitize_trace_id,
)

__all__ = [
    "WIZARD_JSON_DEPTH_ERROR_MESSAGE",
    "WIZARD_MAX_BODY_BYTES",
    "WIZARD_MAX_JSON_DEPTH",
    "WIZARD_PAYLOAD_TOO_LARGE_MESSAGE",
    "WIZARD_PATH_PREFIX",
    "WizardPayloadLimitMiddleware",
    "json_nesting_depth",
]

WIZARD_PATH_PREFIX = "/api/v1/wizard"
WIZARD_MAX_BODY_BYTES = 1_000_000
WIZARD_MAX_JSON_DEPTH = 32
_LIMITED_METHODS = frozenset({"POST", "PUT", "PATCH"})
WIZARD_PAYLOAD_TOO_LARGE_MESSAGE = "Request payload exceeds the wizard size limit."
WIZARD_JSON_DEPTH_ERROR_MESSAGE = "Request body nesting exceeds the supported depth."


def json_nesting_depth(value: Any) -> int:
    """Return the container nesting depth of a decoded JSON value.

    Scalars count as 0; each enclosing object or array adds 1. Empty
    containers count as 1. Iterative traversal keeps the check itself safe
    for deeply nested input (``json.loads`` already guards recursion).
    """
    max_depth = 0
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        if isinstance(current, dict):
            next_depth = depth + 1
            if next_depth > max_depth:
                max_depth = next_depth
            if current:
                stack.extend((item, next_depth) for item in current.values())
        elif isinstance(current, list):
            next_depth = depth + 1
            if next_depth > max_depth:
                max_depth = next_depth
            if current:
                stack.extend((item, next_depth) for item in current)
    return max_depth


class WizardPayloadLimitMiddleware:
    """Pure-ASGI middleware limiting wizard write bodies by size and depth."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not self._is_limited(scope):
            await self.app(scope, receive, send)
            return

        trace_id = self._trace_id(scope)
        declared = get_header(scope, "content-length")
        if declared is not None:
            try:
                declared_bytes = int(declared.strip())
            except (TypeError, ValueError):
                declared_bytes = None
            if declared_bytes is not None and declared_bytes > WIZARD_MAX_BODY_BYTES:
                await self._send_json(
                    scope,
                    receive,
                    send,
                    error_response(
                        413,
                        "payload_too_large",
                        WIZARD_PAYLOAD_TOO_LARGE_MESSAGE,
                        details={"max_bytes": WIZARD_MAX_BODY_BYTES},
                        trace_id=trace_id,
                    ),
                )
                return

        body, complete = await self._read_body(receive)
        if not complete:
            await self._send_json(
                scope,
                receive,
                send,
                error_response(
                    413,
                    "payload_too_large",
                    WIZARD_PAYLOAD_TOO_LARGE_MESSAGE,
                    details={"max_bytes": WIZARD_MAX_BODY_BYTES},
                    trace_id=trace_id,
                ),
            )
            return

        if not self._depth_ok(scope, body):
            await self._send_json(
                scope,
                receive,
                send,
                error_response(
                    422,
                    "wizard_draft_invalid",
                    "Wizard draft input failed validation.",
                    details={
                        "errors": [
                            {
                                "field": "body",
                                "message": WIZARD_JSON_DEPTH_ERROR_MESSAGE,
                                "type": "value_error",
                            }
                        ]
                    },
                    trace_id=trace_id,
                ),
            )
            return

        replayed = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            # Preserve the transport's disconnect semantics after the body has
            # been handed to the application.
            return await receive()

        await self.app(scope, replay_receive, send)

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _is_limited(scope: dict[str, Any]) -> bool:
        method = str(scope.get("method", "")).upper()
        if method not in _LIMITED_METHODS:
            return False
        path = str(scope.get("path", ""))
        return path == WIZARD_PATH_PREFIX or path.startswith(WIZARD_PATH_PREFIX + "/")

    @staticmethod
    def _trace_id(scope: dict[str, Any]) -> str:
        state = scope.get("state")
        raw = state.get("trace_id") if isinstance(state, dict) else None
        return sanitize_trace_id(raw) or new_trace_id()

    @staticmethod
    async def _read_body(receive: Any) -> tuple[bytes, bool]:
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            message_type = message.get("type")
            if message_type == "http.disconnect":
                return b"", True
            if message_type != "http.request":
                continue
            chunk = message.get("body") or b""
            total += len(chunk)
            if total > WIZARD_MAX_BODY_BYTES:
                return b"", False
            chunks.append(bytes(chunk))
            if not message.get("more_body", False):
                return b"".join(chunks), True

    @staticmethod
    def _depth_ok(scope: dict[str, Any], body: bytes) -> bool:
        content_type = (get_header(scope, "content-type") or "").split(";", 1)[0]
        content_type = content_type.strip().lower()
        if content_type and content_type != "application/json" and not content_type.endswith(
            "+json"
        ):
            return True
        if not body.strip():
            return True
        try:
            decoded = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            # Malformed JSON is rejected later by the shared 422 handler.
            return True
        except RecursionError:
            return False
        return json_nesting_depth(decoded) <= WIZARD_MAX_JSON_DEPTH

    @staticmethod
    async def _send_json(
        scope: dict[str, Any], receive: Any, send: Any, response: Any
    ) -> None:
        await response(scope, receive, send)
