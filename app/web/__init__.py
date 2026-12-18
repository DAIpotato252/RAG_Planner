"""Server-rendered web workspace for the eight-step enterprise wizard.

The package contains the page router, the schema-driven form metadata
builder and the Chinese display labels used by the templates. It deliberately
reuses the public wizard API contract and the Pydantic profile models as the
single source of truth for controls, enums and conditional visibility.
"""

from app.web.forms import build_wizard_meta, get_form_meta
from app.web.pages import router as pages_router

__all__ = ["build_wizard_meta", "get_form_meta", "pages_router"]
