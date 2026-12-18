"""Unit tests for the wizard request-body guard.

The guard is pure ASGI middleware (size limit, JSON nesting-depth limit, and
scope rules).  These tests exercise it directly with a tiny downstream app so
no database or FastAPI routing is involved; the end-to-end counterpart lives
in ``tests/e2e/test_wizard_integration.py``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from app.core.request_limits import (
    WIZARD_JSON_DEPTH_ERROR_MESSAGE,
    WIZARD_MAX_BODY_BYTES,
    WIZARD_MAX_JSON_DEPTH,
    WIZARD_PAYLOAD_TOO_LARGE_MESSAGE,
    WizardPayloadLimitMiddleware,
    json_nesting_depth,
)

JSON_HEADERS = {
    "content-type": "application/json",
}
TRACE_ID = "0123456789abcdef0123456789abcdef"


def _scope(
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    *,
    trace_id: str | None = None,
) -> dict[str, Any]:
    scope: dict[str, Any] = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": [
            (str(key).lower().encode("latin-1"), str(value).encode("latin-1"))
            for key, value in (headers or {}).items()
        ],
        "query_string": b"",
    }
    if trace_id is not None:
        scope["state"] = {"trace_id": trace_id}
    return scope


def _invoke(
    scope: dict[str, Any],
    chunks: list[bytes] | None = None,
):
    """Run the middleware once; return (status, headers, body, downstream)."""
    if chunks is None:
        chunks = [b""]
    downstream: list[bytes] = []
    sent: list[dict[str, Any]] = []

    async def downstream_app(inner_scope, receive, send):
        body = b""
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                break
            body += message.get("body") or b""
            if not message.get("more_body"):
                break
        downstream.append(body)
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send(
            {"type": "http.response.body", "body": b'{"ok":true}', "more_body": False}
        )

    messages = [
        {
            "type": "http.request",
            "body": chunk,
            "more_body": index < len(chunks) - 1,
        }
        for index, chunk in enumerate(chunks)
    ]
    iterator = iter(messages)

    async def receive():
        try:
            return next(iterator)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    middleware = WizardPayloadLimitMiddleware(downstream_app)
    asyncio.run(middleware(scope, receive, send))

    start = next(message for message in sent if message["type"] == "http.response.start")
    response_headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in start["headers"]
    }
    body = b"".join(
        message.get("body", b"")
        for message in sent
        if message["type"] == "http.response.body"
    )
    return start["status"], response_headers, body, downstream


def _error(body: bytes) -> dict[str, Any]:
    payload = json.loads(body)
    assert set(payload) == {"error"}
    return payload["error"]


def _nested(depth: int, marker: str = "m") -> Any:
    value: Any = marker
    for _ in range(depth):
        value = [value]
    return value


def test_json_nesting_depth_counts_containers() -> None:
    assert json_nesting_depth("scalar") == 0
    assert json_nesting_depth(None) == 0
    assert json_nesting_depth(12) == 0
    assert json_nesting_depth({}) == 1
    assert json_nesting_depth([]) == 1
    assert json_nesting_depth({"a": 1}) == 1
    assert json_nesting_depth({"a": {"b": 1}}) == 2
    assert json_nesting_depth([[[1]]]) == 3
    assert json_nesting_depth({"a": [{"b": [1]}]}) == 4


@pytest.mark.parametrize(
    "method, path, limited",
    [
        ("POST", "/api/v1/wizard/drafts", True),
        ("PATCH", "/api/v1/wizard/drafts/wizd_1", True),
        ("PUT", "/api/v1/wizard", True),
        ("post", "/api/v1/wizard/drafts", True),
        ("GET", "/api/v1/wizard/drafts", False),
        ("DELETE", "/api/v1/wizard/drafts/wizd_1", False),
        ("OPTIONS", "/api/v1/wizard/drafts", False),
        ("POST", "/api/v1/wizardx", False),
        ("POST", "/api/v1/wizard-extra/drafts", False),
        ("POST", "/api/v1/company-profiles", False),
        ("POST", "/wizard", False),
    ],
)
def test_only_wizard_write_paths_are_limited(method: str, path: str, limited: bool) -> None:
    scope = _scope(method, path)
    assert WizardPayloadLimitMiddleware._is_limited(scope) is limited


def test_small_wizard_request_reaches_downstream_intact() -> None:
    body = json.dumps({"title": "草稿", "draft_data": {"project": {}}}).encode("utf-8")
    status, _headers, response_body, downstream = _invoke(
        _scope("POST", "/api/v1/wizard/drafts", JSON_HEADERS),
        [body[:10], body[10:]],
    )
    assert status == 200
    assert response_body == b'{"ok":true}'
    assert downstream == [body]


def test_oversized_content_length_is_rejected_before_reading_body() -> None:
    headers = {
        **JSON_HEADERS,
        "content-length": str(WIZARD_MAX_BODY_BYTES + 1),
    }
    status, headers_out, body, downstream = _invoke(
        _scope("POST", "/api/v1/wizard/drafts", headers, trace_id=TRACE_ID),
        [b"{}"],
    )
    assert status == 413
    assert downstream == []
    assert headers_out["content-type"].startswith("application/json")
    error = _error(body)
    assert error["code"] == "payload_too_large"
    assert error["message"] == WIZARD_PAYLOAD_TOO_LARGE_MESSAGE
    assert error["details"] == {"max_bytes": WIZARD_MAX_BODY_BYTES}
    assert error["trace_id"] == TRACE_ID
    assert headers_out["x-request-id"] == TRACE_ID


def test_oversized_chunked_body_without_content_length_is_rejected() -> None:
    chunk = b"x" * (WIZARD_MAX_BODY_BYTES // 2 + 1)
    status, _headers, body, downstream = _invoke(
        _scope("PATCH", "/api/v1/wizard/drafts/wizd_1", JSON_HEADERS),
        [chunk, chunk],
    )
    assert status == 413
    assert downstream == []
    error = _error(body)
    assert error["code"] == "payload_too_large"
    assert error["trace_id"]
    assert error["message"] == WIZARD_PAYLOAD_TOO_LARGE_MESSAGE


def test_body_at_exact_size_limit_is_accepted() -> None:
    payload = {"title": "x", "pad": "y" * (WIZARD_MAX_BODY_BYTES - 30)}
    body = json.dumps(payload).encode("utf-8")
    assert len(body) <= WIZARD_MAX_BODY_BYTES
    status, _headers, _response_body, downstream = _invoke(
        _scope("POST", "/api/v1/wizard/drafts", JSON_HEADERS), [body]
    )
    assert status == 200
    assert downstream == [body]


def test_deep_json_body_is_rejected_without_echoing_input() -> None:
    marker = "SECRET-NESTED-MARKER"
    body = json.dumps({"draft_data": _nested(WIZARD_MAX_JSON_DEPTH + 1, marker)}).encode(
        "utf-8"
    )
    status, headers, response_body, downstream = _invoke(
        _scope("PUT", "/api/v1/wizard/drafts/wizd_1", JSON_HEADERS, trace_id=TRACE_ID),
        [body],
    )
    assert status == 422
    assert downstream == []
    assert headers["content-type"].startswith("application/json")
    error = _error(response_body)
    assert error["code"] == "wizard_draft_invalid"
    assert error["trace_id"] == TRACE_ID
    assert headers["x-request-id"] == TRACE_ID
    assert error["details"] == {
        "errors": [
            {
                "field": "body",
                "message": WIZARD_JSON_DEPTH_ERROR_MESSAGE,
                "type": "value_error",
            }
        ]
    }
    assert marker.encode() not in response_body
    assert b"SECRET" not in response_body


def test_depth_limit_boundary_accepts_limit_and_rejects_one_more() -> None:
    # The root object adds one level, so the nested arrays get depth N - 1.
    accepted = json.dumps(
        {"draft_data": _nested(WIZARD_MAX_JSON_DEPTH - 1)}
    ).encode("utf-8")
    status, _headers, _body, downstream = _invoke(
        _scope("POST", "/api/v1/wizard/drafts", JSON_HEADERS), [accepted]
    )
    assert status == 200
    assert downstream == [accepted]

    rejected = json.dumps(
        {"draft_data": _nested(WIZARD_MAX_JSON_DEPTH)}
    ).encode("utf-8")
    status, _headers, body, downstream = _invoke(
        _scope("POST", "/api/v1/wizard/drafts", JSON_HEADERS), [rejected]
    )
    assert status == 422
    assert downstream == []
    assert _error(body)["details"]["errors"][0]["field"] == "body"


def test_malformed_json_and_non_json_content_are_passed_through() -> None:
    malformed = b"{not-json"
    status, _headers, _body, downstream = _invoke(
        _scope("POST", "/api/v1/wizard/drafts", JSON_HEADERS), [malformed]
    )
    assert status == 200
    assert downstream == [malformed]

    text_headers = {"content-type": "text/plain; charset=utf-8"}
    deep = json.dumps(_nested(WIZARD_MAX_JSON_DEPTH + 5)).encode("utf-8")
    status, _headers, _body, downstream = _invoke(
        _scope("POST", "/api/v1/wizard/drafts", text_headers), [deep]
    )
    assert status == 200
    assert downstream == [deep]

    # A vendor "+json" content type is still checked.
    vendor_headers = {"content-type": "application/vnd.api+json"}
    status, _headers, body, downstream = _invoke(
        _scope("POST", "/api/v1/wizard/drafts", vendor_headers), [deep]
    )
    assert status == 422
    assert downstream == []
    assert _error(body)["code"] == "wizard_draft_invalid"


def test_non_wizard_or_read_requests_bypass_limits() -> None:
    huge = b"z" * (WIZARD_MAX_BODY_BYTES + 1000)
    for method, path in (
        ("POST", "/api/v1/company-profiles"),
        ("POST", "/api/v1/wizardx"),
        ("GET", "/api/v1/wizard/drafts"),
        ("DELETE", "/api/v1/wizard/drafts/wizd_1"),
    ):
        status, _headers, _body, downstream = _invoke(
            _scope(method, path, JSON_HEADERS), [huge]
        )
        assert status == 200, (method, path)
        assert downstream == [huge], (method, path)


def test_generated_trace_id_is_used_when_scope_has_none() -> None:
    body = json.dumps({"draft_data": _nested(WIZARD_MAX_JSON_DEPTH + 2)}).encode("utf-8")
    status, headers, response_body, _downstream = _invoke(
        _scope("POST", "/api/v1/wizard/drafts", JSON_HEADERS), [body]
    )
    assert status == 422
    error = _error(response_body)
    assert error["trace_id"]
    assert headers["x-request-id"] == error["trace_id"]
