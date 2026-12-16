"""Offline security tests: HTML/report injection and structured JSON export.

These tests are additive to the stage-6 report tests.  They exercise a wider
payload matrix (script/event/remote-resource/iframe/javascript:) and verify,
at both the exporter level and the HTTP API level, that attacker controlled
text is always treated as data:

* HTML export escapes dynamic text and keeps a deny-all CSP;
* JSON export stays a plain structured Report document (no HTML, no extra
  executable envelope keys, payload text only inside string fields);
* hostile values in company-profile fields, custom devices, sample paths and
  report strings never appear as raw markup in the generated report.
"""

from __future__ import annotations

import html
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.main import create_app
from app.schemas.report import Report
from app.services.report_export import export_report_html, export_report_json
from tests.unit.test_report_export import _make_report, _tampered

ROOT = Path(__file__).resolve().parents[2]
REPORTS_PATH = "/api/v1/reports"
PROFILES_PATH = "/api/v1/company-profiles"

PAYLOADS = [
    "<script>alert('xss')</script>",
    "<img src=x onerror=alert(1)>",
    "<svg onload=alert(2)>",
    '<iframe src="https://evil.invalid/frame"></iframe>',
    '<link rel="stylesheet" href="https://evil.invalid/x.css">',
    '</style><script>alert(3)</script>',
    "javascript:alert(4)",
    "</script><script>alert(5)</script>",
]


def _reports_client(tmp_settings):
    return TestClient(create_app(tmp_settings))


def _unified_error(response, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    payload = response.json()
    assert set(payload) == {"error"}
    error = payload["error"]
    assert set(error) == {"code", "message", "details", "trace_id"}
    assert error["code"] == code
    return error


def _answer_with_payload(payload: str) -> Report:
    """Build a Report where every textual answer field carries ``payload``."""

    report = _tampered(_make_report())
    doc = report.model_dump(mode="json")
    doc["title"] = payload
    doc["sections"][0]["content_markdown"] = f"文件名：{payload} 目录：{payload}"
    doc["sections"][0]["key_points"] = [payload]
    doc["excluded_options"][0]["message"] = payload
    for item in doc["confirmations"]:
        if isinstance(item, dict) and "message" in item:
            item["message"] = payload
            break
    for item in doc["missing_information"]:
        if isinstance(item, dict) and "message" in item:
            item["message"] = payload
            break
    return Report.model_validate(doc)


def test_html_escapes_all_injection_payloads_and_keeps_deny_all_csp() -> None:
    for payload in PAYLOADS:
        report = _answer_with_payload(payload)
        rendered = export_report_html(report).decode("utf-8")
        escaped = html.escape(payload, quote=True)

        if any(ch in payload for ch in "<>&\"'"):
            assert payload not in rendered, payload
        else:
            # A bare scheme string has no markup to escape; it may remain as
            # inert text (e.g. <title>), but must never become an attribute.
            assert payload in rendered, payload
        # Markup payloads must survive as escaped display text; javascript: is
        # inert plain text and must never land in an attribute.
        assert escaped in rendered, payload
        assert "<script" not in rendered.lower()
        assert "<img" not in rendered.lower()
        assert "<svg" not in rendered.lower()
        assert "<iframe" not in rendered.lower()
        assert 'href="javascript:' not in rendered.lower()
        assert 'src="javascript:' not in rendered.lower()
        # Event attributes may remain as escaped text, but never as a live
        # attribute on an element: the opening angle bracket is escaped.
        assert "&lt;img" in rendered.lower() if payload.startswith("<img") else True
        assert (
            "default-src 'none'; style-src 'unsafe-inline'"
            in rendered
        ), "CSP must block scripts and remote resources"


def test_html_report_never_loads_remote_resources_from_fields() -> None:
    report = _answer_with_payload(
        '<img src="https://evil.invalid/tracker.png" onerror="alert(1)">'
    )
    rendered = export_report_html(report).decode("utf-8")
    assert 'src="https://evil.invalid' not in rendered
    assert "https://evil.invalid/tracker.png" in rendered  # escaped display text
    assert 'http-equiv="Content-Security-Policy"' in rendered
    assert "default-src 'none'" in rendered
    # A script tag can only appear as the page's static CSP meta container;
    # no dynamic <script> tag is produced at all.
    assert "<script" not in rendered.lower()


def test_json_export_remains_structured_with_hostile_text_only_in_strings() -> None:
    for payload in PAYLOADS:
        report = _answer_with_payload(payload)
        exported = export_report_json(report)
        parsed = json.loads(exported.decode("utf-8"))
        assert set(parsed) == set(Report.model_fields)
        assert "manifest" not in parsed and "export" not in parsed
        assert parsed == report.model_dump(mode="json")
        assert Report.model_validate_json(exported).model_dump(
            mode="json"
        ) == report.model_dump(mode="json")

        # Payload stays inside a JSON string value; it is never promoted to a
        # top-level executable field or wrapped in an HTML envelope.
        assert not exported.lstrip().startswith(b"<!DOCTYPE")
        strings: list[str] = []

        def _walk(node: Any) -> None:
            if isinstance(node, dict):
                for value in node.values():
                    _walk(value)
            elif isinstance(node, list):
                for value in node:
                    _walk(value)
            elif isinstance(node, str):
                strings.append(node)

        _walk(parsed)
        assert any(payload in item for item in strings)
        assert parsed["title"] == payload


def test_api_report_html_escapes_profile_and_device_fields(tmp_settings) -> None:
    payload = {
        "project": '<script>alert("project")</script>',
        "alias": '<img src=x onerror=alert(2)>',
        "other": '<svg onload=alert(3)>',
        "scenario": '<a href="javascript:alert(4)">x</a>',
        "format": '<iframe src="https://evil.invalid/f"></iframe>',
        "path": '<script>alert("path")</script>',
        "server": '<img src=x onerror=alert(6)>',
        "cpu": '<script>alert("cpu")</script>',
    }
    profile = json.loads(
        (ROOT / "tests" / "fixtures" / "profiles" / "full.json").read_text(
            encoding="utf-8"
        )
    )
    profile["trace_id"] = f"sec-html-{uuid.uuid4().hex[:12]}"
    profile["project"]["project_name"] = payload["project"]
    profile["project"]["organization_alias"] = payload["alias"]
    profile["project"]["industry_other"] = payload["other"]
    profile["project"]["main_scenarios_other"] = payload["scenario"]
    profile["documents"]["file_formats_other"] = payload["format"]
    profile["sample"]["sample_source"]["path"] = payload["path"]
    server = profile["deployment"]["servers"][0]
    server["server_alias"] = payload["server"]
    server["cpu"]["brand"] = payload["cpu"]

    with _reports_client(tmp_settings) as client:
        created = client.post(PROFILES_PATH, json=profile)
        assert created.status_code == 201, created.text
        report_response = client.post(
            REPORTS_PATH, json={"trace_id": profile["trace_id"]}
        )
        assert report_response.status_code == 201, report_response.text
        report_id = report_response.json()["report_id"]

        html_response = client.get(
            f"{REPORTS_PATH}/{report_id}/download", params={"format": "html"}
        )
        assert html_response.status_code == 200
        assert html_response.headers["content-type"].startswith("text/html")
        html_text = html_response.text
        for value in payload.values():
            assert value not in html_text, value
        for raw_tag in ("<script", "<img", "<svg", "<iframe", 'href="javascript:'):
            assert raw_tag not in html_text.lower(), raw_tag
        assert "default-src 'none'" in html_text
        assert "&lt;script&gt;" in html_text or "\\u003cscript" in html_text

        json_response = client.get(
            f"{REPORTS_PATH}/{report_id}/download", params={"format": "json"}
        )
        assert json_response.status_code == 200
        assert json_response.headers["content-type"].startswith("application/json")
        document = json.loads(json_response.content)
        assert set(document) == set(Report.model_fields)
        assert "manifest" not in document
        assert "<!DOCTYPE html" not in json_response.text
        view = client.get(f"{REPORTS_PATH}/{report_id}")
        assert view.status_code == 200
        assert document == view.json()["report"]
