"""FastAPI application factory and module-level ``app``.

Mounted endpoints: the health check and the CompanyProfile snapshot API.
The database initializes automatically in the lifespan so a fresh
``RAG_PLANNER_DB_PATH`` works after startup. The framework's interactive
documentation and OpenAPI endpoints are disabled in this MVP so unknown
paths (including ``/docs``, ``/redoc`` and ``/openapi.json``) return the
unified JSON 404 response and the service never serves HTML.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from app.api.company_profiles import router as company_profiles_router
from app.api.health import router as health_router
from app.core.config import APP_VERSION, Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import RequestLoggingMiddleware, configure_logging
from app.db.init_db import init_db

__all__ = ["app", "create_app"]


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build an isolated application instance for the given settings."""
    resolved = settings if settings is not None else get_settings()
    configure_logging(resolved.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        init_db(app.state.db_path)
        yield

    app = FastAPI(
        title="RAG Planner API",
        version=APP_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = resolved
    app.state.db_path = resolved.db_path

    app.add_middleware(RequestLoggingMiddleware)
    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(company_profiles_router)
    return app


app = create_app()
