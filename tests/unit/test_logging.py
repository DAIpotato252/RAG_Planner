"""Logging configuration and request-log privacy tests."""

from __future__ import annotations

import asyncio
import io
import logging
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from app.core.config import Settings
from app.core.logging import (
    LOGGER_NAME,
    RequestLoggingMiddleware,
    configure_logging,
    new_trace_id,
    sanitize_trace_id,
)
from app.main import create_app


class ProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_alias: str
    input_text: str


@pytest.fixture(autouse=True)
def _restore_logger_state():
    logger = logging.getLogger(LOGGER_NAME)
    old_handlers = list(logger.handlers)
    old_level = logger.level
    old_propagate = logger.propagate
    yield
    for handler in list(logger.handlers):
        if handler not in old_handlers:
            logger.removeHandler(handler)
            handler.close()
    for handler in old_handlers:
        if handler not in logger.handlers:
            logger.addHandler(handler)
    logger.setLevel(old_level)
    logger.propagate = old_propagate


def test_configure_logging_is_idempotent_and_respects_level() -> None:
    stream = io.StringIO()
    logger = configure_logging("debug", stream=stream, force=True)
    assert logger.name == LOGGER_NAME
    assert logger.level == logging.DEBUG
    assert logger.propagate is False
    assert len(logger.handlers) == 1
    handler = logger.handlers[0]

    configure_logging("warning")
    assert len(logger.handlers) == 1
    assert logger.handlers[0] is handler
    assert logger.level == logging.WARNING
    # The handler level stays open; the logger level is authoritative.
    assert handler.level == logging.NOTSET

    logger.info("filtered-info-message")
    logger.warning("visible-warning-message")
    text = stream.getvalue()
    assert "filtered-info-message" not in text
    assert "visible-warning-message" in text


def test_configure_logging_invalid_level_falls_back_to_info() -> None:
    logger = configure_logging("not-a-level", stream=io.StringIO(), force=True)
    assert logger.level == logging.INFO


def test_trace_id_helpers() -> None:
    generated = new_trace_id()
    assert sanitize_trace_id(generated) == generated
    assert sanitize_trace_id("trace-abc_123.4") == "trace-abc_123.4"
    assert sanitize_trace_id("bad id") is None
    assert sanitize_trace_id("") is None
    assert sanitize_trace_id(None) is None
    assert sanitize_trace_id("x" * 129) is None
    assert sanitize_trace_id("-leading") is None


def test_request_log_contains_metadata_only_and_no_sensitive_values(
    tmp_settings: Settings,
) -> None:
    stream = io.StringIO()
    configure_logging("INFO", stream=stream, force=True)
    app = create_app(tmp_settings)

    @app.post("/api/v1/_test/profile")
    async def profile(body: ProfileBody) -> dict[str, object]:
        return {"ok": True}

    company_alias = "华为技术有限公司"
    input_text = "内部机密：核心业务系统 RAG 检索需求"
    query_secret = "QUERY-SECRET-TOKEN"
    header_secret = "HEADER-SECRET-VALUE"

    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/_test/profile?token={query_secret}&company={quote('秘密公司')}",
            json={"company_alias": company_alias, "input_text": input_text},
            headers={
                "X-Request-ID": "trace-log-1",
                "X-Secret-Header": header_secret,
            },
        )

    assert response.status_code == 200
    logs = stream.getvalue()
    assert "request method=POST" in logs
    assert "path=/api/v1/_test/profile" in logs
    assert "status=200" in logs
    assert "duration_ms=" in logs
    assert "trace_id=trace-log-1" in logs

    for forbidden in (
        company_alias,
        "内部机密",
        input_text,
        query_secret,
        "token=",
        "秘密公司",
        header_secret,
        "X-Secret-Header",
    ):
        assert forbidden not in logs


def test_request_log_for_error_status_uses_unified_trace_id(
    tmp_settings: Settings,
) -> None:
    stream = io.StringIO()
    configure_logging("INFO", stream=stream, force=True)
    app = create_app(tmp_settings)
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/not-here", headers={"X-Request-ID": "trace-log-404"}
        )

    assert response.status_code == 404
    assert response.json()["error"]["trace_id"] == "trace-log-404"
    logs = stream.getvalue()
    assert "path=/api/v1/not-here" in logs
    assert "status=404" in logs
    assert "trace_id=trace-log-404" in logs


def test_unhandled_exception_details_are_server_side_only(
    tmp_settings: Settings,
) -> None:
    stream = io.StringIO()
    configure_logging("INFO", stream=stream, force=True)
    app = create_app(tmp_settings)

    @app.get("/api/v1/_test/boom")
    async def boom() -> dict[str, object]:
        raise RuntimeError("BOOM-SERVER-SECRET")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/api/v1/_test/boom", headers={"X-Request-ID": "trace-log-500"}
        )

    assert response.status_code == 500
    assert "BOOM-SERVER-SECRET" not in response.text
    assert "Traceback" not in response.text
    assert "RuntimeError" not in response.text

    logs = stream.getvalue()
    assert "unhandled_exception" in logs
    assert "BOOM-SERVER-SECRET" in logs
    assert "Traceback" in logs
    assert "trace_id=trace-log-500" in logs
    assert "request method=GET" in logs
    assert "status=500" in logs


def test_non_http_scope_passes_through_unchanged() -> None:
    seen: list[dict[str, object]] = []

    async def downstream(scope, receive, send):
        seen.append(scope)

    middleware = RequestLoggingMiddleware(downstream)
    scope = {"type": "lifespan"}
    asyncio.run(middleware(scope, None, None))
    assert seen == [scope]
    assert "state" not in seen[0]
