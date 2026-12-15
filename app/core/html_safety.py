"""HTML escaping helper.

The MVP API returns JSON only and never renders HTML. Any future HTML output
(server-side templates, exported reports) MUST pass every dynamic text value
through :func:`escape_html_text` before inserting it into markup.
"""

from __future__ import annotations

import html

__all__ = ["escape_html_text"]


def escape_html_text(value: str) -> str:
    """Escape ``value`` for safe insertion into HTML text or attributes.

    Uses :func:`html.escape` with ``quote=True`` so ``&``, ``<``, ``>``, ``"``
    and ``'`` are all escaped. Non-``str`` values are rejected rather than
    coerced, so callers must serialize structured data explicitly.
    """
    if not isinstance(value, str):
        raise TypeError("escape_html_text expects a str value")
    return html.escape(value, quote=True)
