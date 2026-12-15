"""Tests for the HTML escaping helper."""

from __future__ import annotations

import pytest

from app.core.html_safety import escape_html_text


def test_escape_html_text_escapes_special_characters() -> None:
    raw = '<script>alert("x&y")</script>'
    escaped = escape_html_text(raw)
    assert escaped == "&lt;script&gt;alert(&quot;x&amp;y&quot;)&lt;/script&gt;"
    assert "<script>" not in escaped


def test_escape_html_text_escapes_single_quotes() -> None:
    assert escape_html_text("it's fine") == "it&#x27;s fine"


def test_escape_html_text_preserves_plain_text() -> None:
    assert escape_html_text("纯文本 123 abc") == "纯文本 123 abc"
    assert escape_html_text("") == ""


def test_escape_html_text_rejects_non_strings() -> None:
    for value in (None, 123, b"bytes", ["<b>"]):
        with pytest.raises(TypeError):
            escape_html_text(value)  # type: ignore[arg-type]
