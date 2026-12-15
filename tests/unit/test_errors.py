"""Unified error response tests (422 / HTTPException / 404 / 405 / 500)."""

from __future__ import annotations

import io
import json

from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from app.core.config import Settings
from app.core.errors import error_response
from app.core.logging import TRACE_ID_PATTERN, configure_logging
from app.main import create_app


class EchoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    count: int = 0


def _build_app(settings: Settings):
    app = create_app(settings)

    @app.post("/api/v1/_test/echo")
    async def echo(body: EchoBody) -> dict[str, object]:
        return {"name": body.name, "count": body.count}

    @app.get("/api/v1/_test/conflict")
    async def conflict() -> dict[str, object]:
        raise HTTPException(status_code=409, detail="Duplicate trace_id.")

    @app.get("/api/v1/_test/structured")
    async def structured() -> dict[str, object]:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "forbidden_action",
                "message": "Action is not allowed.",
                "details": {"reason": "policy"},
            },
        )

    @app.get("/api/v1/_test/teapot")
    async def teapot() -> dict[str, object]:
        raise HTTPException(status_code=418, detail="I am a teapot.")

    @app.get("/api/v1/_test/boom")
    async def boom() -> dict[str, object]:
        raise RuntimeError("SECRET-SERVER-DETAIL boom")

    return app


def _assert_error_shape(payload: dict[str, object]) -> dict[str, object]:
    assert set(payload.keys()) == {"error"}
    error = payload["error"]
    assert isinstance(error, dict)
    assert set(error.keys()) == {"code", "message", "details", "trace_id"}
    assert isinstance(error["code"], str) and error["code"]
    assert isinstance(error["message"], str) and error["message"]
    assert TRACE_ID_PATTERN.fullmatch(str(error["trace_id"])) is not None
    return error


def test_validation_error_returns_422_unified_shape_without_input_echo(
    tmp_settings: Settings,
) -> None:
    app = _build_app(tmp_settings)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/_test/echo",
            json={
                "name": 123,
                "count": "not-an-int",
                "secret_extra": "TOPSECRET-INPUT",
            },
        )

    assert response.status_code == 422
    error = _assert_error_shape(response.json())
    assert error["code"] == "validation_error"
    assert error["details"] is not None
    details = error["details"]
    assert isinstance(details, list) and len(details) >= 2
    for item in details:
        assert set(item.keys()) == {"field", "message", "type"}
        assert isinstance(item["field"], str)
        assert isinstance(item["message"], str)
        assert isinstance(item["type"], str)
    fields = {item["field"] for item in details}
    assert "body.name" in fields
    assert "body.count" in fields
    assert "body.secret_extra" in fields
    assert "TOPSECRET-INPUT" not in response.text
    assert error["trace_id"] == response.headers["x-request-id"]


def test_missing_required_field_returns_validation_error(tmp_settings: Settings) -> None:
    app = _build_app(tmp_settings)
    with TestClient(app) as client:
        response = client.post("/api/v1/_test/echo", json={"count": 1})
    assert response.status_code == 422
    error = _assert_error_shape(response.json())
    assert error["code"] == "validation_error"
    assert any(item["field"] == "body.name" for item in error["details"])


def test_malformed_json_returns_validation_error(tmp_settings: Settings) -> None:
    app = _build_app(tmp_settings)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/_test/echo",
            content=b'{"name": "broken"',
            headers={"content-type": "application/json"},
        )
    assert response.status_code == 422
    error = _assert_error_shape(response.json())
    assert error["code"] == "validation_error"


def test_unknown_route_returns_404_unified_shape(tmp_settings: Settings) -> None:
    app = _build_app(tmp_settings)
    with TestClient(app) as client:
        response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    error = _assert_error_shape(response.json())
    assert error["code"] == "not_found"
    assert error["details"] is None
    assert error["trace_id"] == response.headers["x-request-id"]


def test_http_exception_string_detail(tmp_settings: Settings) -> None:
    app = _build_app(tmp_settings)
    with TestClient(app) as client:
        response = client.get("/api/v1/_test/conflict")
    assert response.status_code == 409
    error = _assert_error_shape(response.json())
    assert error["code"] == "conflict"
    assert error["message"] == "Duplicate trace_id."
    assert error["details"] is None


def test_http_exception_structured_detail(tmp_settings: Settings) -> None:
    app = _build_app(tmp_settings)
    with TestClient(app) as client:
        response = client.get("/api/v1/_test/structured")
    assert response.status_code == 403
    error = _assert_error_shape(response.json())
    assert error["code"] == "forbidden_action"
    assert error["message"] == "Action is not allowed."
    assert error["details"] == {"reason": "policy"}


def test_http_exception_unknown_status_uses_generic_code(tmp_settings: Settings) -> None:
    app = _build_app(tmp_settings)
    with TestClient(app) as client:
        response = client.get("/api/v1/_test/teapot")
    assert response.status_code == 418
    error = _assert_error_shape(response.json())
    assert error["code"] == "http_error"
    assert error["message"] == "I am a teapot."


def test_method_not_allowed_keeps_allow_header(tmp_settings: Settings) -> None:
    app = _build_app(tmp_settings)
    with TestClient(app) as client:
        response = client.post("/healthz")
    assert response.status_code == 405
    error = _assert_error_shape(response.json())
    assert error["code"] == "method_not_allowed"
    assert "GET" in response.headers.get("allow", "")


def test_unhandled_exception_returns_500_without_leaking_details(
    tmp_settings: Settings,
) -> None:
    log_stream = io.StringIO()
    configure_logging("INFO", stream=log_stream, force=True)
    app = _build_app(tmp_settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/api/v1/_test/boom", headers={"X-Request-ID": "trace-500-test"}
        )

    assert response.status_code == 500
    error = _assert_error_shape(response.json())
    assert error["code"] == "internal_error"
    assert error["message"] == "Internal server error."
    assert error["details"] is None
    assert error["trace_id"] == "trace-500-test"
    assert response.headers["x-request-id"] == "trace-500-test"
    for leaked in ("SECRET-SERVER-DETAIL", "RuntimeError", "Traceback"):
        assert leaked not in response.text
    # Detailed exception text is written to the server log only.
    server_logs = log_stream.getvalue()
    assert "unhandled_exception" in server_logs
    assert "SECRET-SERVER-DETAIL" in server_logs
    assert "trace_id=trace-500-test" in server_logs


def test_error_response_preserves_extra_headers_and_trace_id() -> None:
    response = error_response(
        405,
        "method_not_allowed",
        "Method not allowed.",
        details=None,
        trace_id="trace-direct-1",
        headers={"Allow": "GET"},
    )
    assert response.status_code == 405
    assert response.headers["allow"] == "GET"
    assert response.headers["x-request-id"] == "trace-direct-1"
    payload = json.loads(response.body.decode("utf-8"))
    assert payload["error"]["trace_id"] == "trace-direct-1"


def test_error_response_generates_trace_id_when_missing() -> None:
    response = error_response(500, "internal_error", "Internal server error.")
    payload = json.loads(response.body.decode("utf-8"))
    error = _assert_error_shape(payload)
    assert error["trace_id"] == response.headers["x-request-id"]
