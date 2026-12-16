"""Server-rendered shell pages for the eight-step enterprise wizard and the
Stage-7 benchmark workspace.

The pages are deliberately thin: Jinja2 only renders the static shell, the
form metadata (derived from the Pydantic profile models) and the list of
recent drafts. All editing, validation and submission is performed by the
browser against the JSON wizard/benchmark APIs, so the server-side validation
remains the single authority. The benchmark page is a thin shell too: it
embeds only relative API bases and never performs external requests.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.db.connection import open_connection
from app.web.forms import get_form_meta

router = APIRouter(include_in_schema=False)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

_RECENT_DRAFTS_SQL = """
SELECT draft_id, title, status, revision, current_step, updated_at
FROM wizard_drafts
ORDER BY updated_at DESC, draft_id DESC
LIMIT 50
"""


def _recent_drafts(request: Request) -> list[dict[str, Any]]:
    """Best-effort list of drafts for the landing page.

    A missing database or table must not break the page: the wizard creates
    the draft through the API anyway.
    """
    try:
        with open_connection(request.app.state.db_path) as connection:
            rows = connection.execute(_RECENT_DRAFTS_SQL).fetchall()
    except Exception:  # pragma: no cover - defensive, DB may be uninitialised
        return []
    return [dict(row) for row in rows]


def _render_wizard(
    request: Request, draft_id: str | None = None, *, status_code: int = 200
) -> HTMLResponse:
    context = {
        "meta": get_form_meta(),
        "draft_id": draft_id or "",
        "drafts": _recent_drafts(request),
    }
    return templates.TemplateResponse(
        request, "wizard.html", context, status_code=status_code
    )


@router.get("/", include_in_schema=False)
def root_redirect() -> RedirectResponse:
    """Convenience entry: ``/`` leads to the wizard landing page."""
    return RedirectResponse(url="/wizard", status_code=307)


@router.get("/wizard", response_class=HTMLResponse)
def wizard_landing(request: Request) -> HTMLResponse:
    """Landing page with recent drafts and a "new draft" action."""
    return _render_wizard(request)


@router.get("/wizard/{draft_id}", response_class=HTMLResponse)
def wizard_draft_page(request: Request, draft_id: str) -> HTMLResponse:
    """Draft editor page.

    No existence check happens here: the page's JavaScript reads the draft
    through ``GET /api/v1/wizard/drafts/{id}`` and shows the unified API
    error message (with a link back to the landing page) when it is unknown.
    """
    return _render_wizard(request, draft_id=draft_id)


_BENCHMARK_META: dict[str, str] = {
    "api_base": "/api/v1/benchmarks",
    "reports_base": "/api/v1/reports",
}


@router.get("/benchmarks", response_class=HTMLResponse)
def benchmarks_page(request: Request) -> HTMLResponse:
    """Stage-7 benchmark workspace shell (protocols, runs, calibration).

    The page is read-only until the user explicitly confirms a calibration in
    the form; it only talks to this application's relative API paths.
    """
    return templates.TemplateResponse(
        request, "benchmarks.html", {"meta": dict(_BENCHMARK_META)}
    )
