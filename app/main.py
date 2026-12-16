"""FastAPI application factory and module-level ``app``.

Mounted endpoints: the health check, the CompanyProfile snapshot API, the
deterministic recommendation API, the Stage-7 benchmark API, the eight-step
wizard JSON API and the server-rendered wizard and benchmark pages
(``/wizard``, ``/wizard/{draft_id}`` and ``/benchmarks``) with their static
assets under ``/static``.
The database initializes automatically in the lifespan so a fresh
``RAG_PLANNER_DB_PATH`` works after startup. The framework's interactive
documentation and OpenAPI endpoints are disabled in this MVP so unknown
API paths (including ``/docs``, ``/redoc`` and ``/openapi.json``) return the
unified JSON 404 response; the only HTML responses are the wizard pages.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.benchmarks import router as benchmarks_router
from app.api.company_profiles import router as company_profiles_router
from app.api.health import router as health_router
from app.api.recommendations import router as recommendations_router
from app.api.reports import router as reports_router
from app.api.wizard import router as wizard_router
from app.core.config import APP_VERSION, Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import RequestLoggingMiddleware, configure_logging
from app.core.request_limits import WizardPayloadLimitMiddleware
from app.db.init_db import init_db
from app.web import pages_router

__all__ = ["app", "create_app"]

STATIC_DIR = Path(__file__).resolve().parent / "static"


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

    # Middleware added later runs outermost: request logging wraps the
    # wizard payload guard so 413/422 rejections still carry a trace id.
    app.add_middleware(WizardPayloadLimitMiddleware)
    app.add_middleware(RequestLoggingMiddleware)
    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(company_profiles_router)
    app.include_router(recommendations_router)
    app.include_router(reports_router)
    app.include_router(benchmarks_router)
    app.include_router(wizard_router)
    app.include_router(pages_router)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return app


app = create_app()
