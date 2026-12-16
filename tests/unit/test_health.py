"""Health-check endpoint and app-factory tests (temporary database only)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

TRACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def test_healthz_returns_exact_payload_and_initializes_db(tmp_settings: Settings) -> None:
    app = create_app(tmp_settings)
    with TestClient(app) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "app_version": "0.1.0",
        "schema_version": "1.0.0",
    }
    assert response.headers["content-type"].startswith("application/json")
    # The lifespan initialized the temporary database (never data/).
    assert tmp_settings.db_path.is_file()
    assert TRACE_ID_RE.fullmatch(response.headers["x-request-id"]) is not None


def test_healthz_uses_configured_database_path(tmp_path: Path, tmp_settings: Settings) -> None:
    app = create_app(tmp_settings)
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
    assert tmp_settings.db_path.is_file()
    # Unrelated default location is not created.
    assert not (tmp_path / "data" / "rag_planner.sqlite3").exists()


def test_safe_request_id_is_echoed(tmp_settings: Settings) -> None:
    app = create_app(tmp_settings)
    with TestClient(app) as client:
        response = client.get("/healthz", headers={"X-Request-ID": "trace-abc_123"})
    assert response.status_code == 200
    assert response.headers["x-request-id"] == "trace-abc_123"


def test_unsafe_request_id_is_replaced(tmp_settings: Settings) -> None:
    app = create_app(tmp_settings)
    with TestClient(app) as client:
        for unsafe in ("bad id", "x" * 200, "bad/id", "-leading-dash"):
            response = client.get("/healthz", headers={"X-Request-ID": unsafe})
            generated = response.headers["x-request-id"]
            assert generated != unsafe
            assert TRACE_ID_RE.fullmatch(generated) is not None


def test_create_app_does_not_initialize_db_until_startup(tmp_settings: Settings) -> None:
    settings = Settings(
        db_path=tmp_settings.db_path,
        log_level="INFO",
        env="test",
        project_root=tmp_settings.project_root,
    )
    create_app(settings)
    assert not settings.db_path.exists()


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_framework_documentation_endpoints_are_disabled(
    tmp_settings: Settings, path: str
) -> None:
    app = create_app(tmp_settings)
    with TestClient(app) as client:
        response = client.get(path)

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details", "trace_id"}
    assert body["error"]["code"] == "not_found"
    assert TRACE_ID_RE.fullmatch(response.headers["x-request-id"]) is not None
