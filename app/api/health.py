"""Health-check endpoint (no sensitive data, no business logic)."""

from __future__ import annotations

from fastapi import APIRouter

from app.core.config import APP_VERSION, SCHEMA_VERSION

router = APIRouter(tags=["system"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {
        "status": "ok",
        "app_version": APP_VERSION,
        "schema_version": SCHEMA_VERSION,
    }
