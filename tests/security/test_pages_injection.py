"""Offline security tests for server-rendered result pages and static JS sinks.

The wizard and benchmark pages are Jinja2 templates.  Draft titles and draft
payloads (project name, alias, other options, custom devices, file names,
failure reasons, sample directory text) are embedded through ``tojson`` inside
``application/json`` script blocks and must never become live markup or break
out of the script element.  The static JS must not use HTML-string sinks for
those values.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.main import create_app

ROOT = Path(__file__).resolve().parents[2]
WIZARD = "/api/v1/wizard"

HOSTILE = {
    "title": '<script>alert("draft")</script>',
    "project_name": '<img src=x onerror=alert(1)>',
    "organization_alias": '<svg onload=alert(2)>',
    "industry_other": '<iframe src="https://evil.invalid/f"></iframe>',
    "main_scenarios_other": '<a href="javascript:alert(3)">x</a>',
    "file_formats_other": '</script><script>alert(4)</script>',
    "sample_path": '<script>alert("path")</script>',
    "server_alias": '<img src=x onerror=alert(5)>',
    "cpu_brand": '<script>alert("cpu")</script>',
    "file_name": '<script>alert("file")</script>.pdf',
    "failure_reason": '<img src=x onerror=alert(6)>',
    "directory_text": '"><svg onload=alert(7)>',
}


def _draft_data() -> dict[str, Any]:
    return {
        "project": {
            "project_name": HOSTILE["project_name"],
            "organization_alias": HOSTILE["organization_alias"],
            "industry_other": HOSTILE["industry_other"],
            "main_scenarios_other": HOSTILE["main_scenarios_other"],
        },
        "documents": {"file_formats_other": HOSTILE["file_formats_other"]},
        "sample": {
            "sample_source": {"selection_mode": "directory", "path": HOSTILE["sample_path"]}
        },
        "deployment": {
            "servers": [
                {
                    "server_alias": HOSTILE["server_alias"],
                    "cpu": {"brand": HOSTILE["cpu_brand"]},
                }
            ]
        },
    }


def _script_json(page: str, element_id: str) -> Any:
    pattern = re.compile(
        r'<script id="%s" type="application/json">(.*?)</script>' % re.escape(element_id),
        re.DOTALL,
    )
    match = pattern.search(page)
    assert match is not None, f"missing JSON script block {element_id!r}"
    return json.loads(match.group(1))


def test_wizard_pages_escape_draft_title_and_draft_data(tmp_settings) -> None:
    app = create_app(tmp_settings)
    with TestClient(app) as client:
        created = client.post(
            f"{WIZARD}/drafts",
            json={
                "title": HOSTILE["title"],
                "draft_data": _draft_data(),
                "current_step": 1,
            },
        )
        assert created.status_code == 201, created.text
        draft_id = created.json()["draft_id"]

        for path in ("/wizard", f"/wizard/{draft_id}"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/html")
            page = response.text

            # No raw payload survives anywhere in the rendered HTML.
            for value in HOSTILE.values():
                assert value not in page, (path, value)
            assert "<script>alert(" not in page
            assert "<img src=x" not in page
            assert "<svg onload=" not in page
            assert "<iframe src=" not in page
            assert 'href="javascript:' not in page
            assert "</script><script>alert" not in page

            # Jinja's tojson escapes '<' so the value cannot terminate the
            # application/json script block; the data still round-trips.
            assert "\\u003c" in page
            assert "\\u003c/script" in page or "\\u003cscript" in page
            drafts_block = _script_json(page, "wizard-drafts")
            assert isinstance(drafts_block, list)
            match = [item for item in drafts_block if item.get("draft_id") == draft_id]
            if match:
                assert match[0]["title"] == HOSTILE["title"]
            meta = _script_json(page, "wizard-meta")
            assert isinstance(meta, dict)

        detail = client.get(f"/wizard/{draft_id}")
        # The detail page is a shell carrying only the draft id; the draft
        # data (including any future document/filename fields) is fetched by
        # the script as JSON and rendered through text nodes, never inlined.
        assert f'data-draft-id="{draft_id}"' in detail.text
        for value in HOSTILE.values():
            assert value not in detail.text


def test_pages_do_not_reflect_query_strings_as_markup(tmp_settings) -> None:
    with TestClient(create_app(tmp_settings)) as client:
        query = '<script>alert("query")</script>'
        for path in ("/wizard", "/benchmarks"):
            response = client.get(path, params={"q": query})
            assert response.status_code == 200
            assert query not in response.text
            assert "<script>alert(" not in response.text


def test_static_javascript_avoids_html_sinks() -> None:
    files = [
        ROOT / "app" / "static" / "wizard" / "wizard.js",
        ROOT / "app" / "static" / "benchmarks" / "benchmarks.js",
    ]
    forbidden = [
        r"\.innerHTML\b",
        r"\.outerHTML\b",
        r"insertAdjacentHTML\s*\(",
        r"document\.write\s*\(",
        r"\beval\s*\(",
        r"new\s+Function\s*\(",
        r"\.srcdoc\b",
        r"dangerouslySetInnerHTML",
    ]
    for path in files:
        source = path.read_text(encoding="utf-8")
        for pattern in forbidden:
            assert re.search(pattern, source) is None, (path.name, pattern)
        # Wizard uses textContent for the 'text' key when creating elements.
        if path.name == "wizard.js":
            assert "textContent" in source
            assert re.search(r"innerHTML\s*=", source) is None


def test_templates_do_not_mark_user_data_safe() -> None:
    templates = sorted((ROOT / "app" / "templates").glob("*.html"))
    assert templates, "templates directory must contain the application pages"
    for template in templates:
        source = template.read_text(encoding="utf-8")
        assert re.search(r"\|\s*safe\b", source) is None, template.name
        assert "autoescape false" not in source.lower(), template.name
        # No inline event handlers in the static markup.
        assert re.search(r"<[^>]+\son[a-z]+\s*=", source, re.IGNORECASE) is None, template.name
