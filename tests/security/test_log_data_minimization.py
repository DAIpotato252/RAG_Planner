"""Stage-8 log / data-minimisation tests.

Application logs, error responses, the SQLite database and report exports must
not leak document bodies, chunk text, credentials, cookies, tokens, connection
strings or unnecessary absolute paths.  Error responses never echo the full
sensitive request body.  The error-logging path stays server-side and the
response stays generic.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.case_loader import load_case_bundle
from tools.document_analyzer.config import UsageError, validate_source_label

ROOT = Path(__file__).resolve().parents[2]
PROFILES_PATH = "/api/v1/company-profiles"
RECOMMENDATIONS_PATH = "/api/v1/recommendations"
REPORTS_PATH = "/api/v1/reports"

REQUEST_LOG_RE = re.compile(
    r"request method=\S+ path=\S+ status=\d{3} duration_ms=\d+\.\d{2} trace_id=\S+"
)
# Distinctive marker values planted in requests: none of them may appear in
# application logs, error bodies, the database or exported reports.
PROJECT_MARKER = "SENSITIVE-PROJECT-ALIAS-7f3a"
ORG_MARKER = "SENSITIVE-ORG-ALIAS-9c1b"
QUERY_MARKER = "QUERYSECRET-4d2e"
COOKIE_MARKER = "COOKIESECRET-88aa"
BEARER_MARKER = "BEARERSECRET-77bb"
APIKEY_MARKER = "APIKEYSECRET-99cc"
REQUEST_SECRET_MARKERS = (
    QUERY_MARKER,
    COOKIE_MARKER,
    BEARER_MARKER,
    APIKEY_MARKER,
)
VALIDATION_BODY_MARKER = "SENSITIVE-EGRESS-VALUE-abc123"
CREDENTIAL_BODY_MARKER = "sk-SECRETCREDENTIAL-123456"


def _case_payload(case_id: str = "case_05_department_acl") -> dict[str, Any]:
    return copy.deepcopy(
        load_case_bundle(case_id).variants[0].input.model_dump(mode="json")
    )


def _request_headers(trace: str = "trace-priv-log-001") -> dict[str, str]:
    return {
        "X-Request-ID": trace,
        "Cookie": f"session={COOKIE_MARKER}",
        "Authorization": f"Bearer {BEARER_MARKER}",
        "X-Api-Key": APIKEY_MARKER,
    }


def _assert_unified_error(response, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    payload = response.json()
    assert set(payload) == {"error"}
    error = payload["error"]
    assert set(error) == {"code", "message", "details", "trace_id"}
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    return error


# ---------------------------------------------------------------------------
# Application request log: metadata only
# ---------------------------------------------------------------------------
def test_request_log_contains_only_metadata_never_bodies_query_or_headers(
    captured_logs, tmp_settings
) -> None:
    payload = _case_payload()
    payload["project"]["project_name"] = PROJECT_MARKER
    payload["project"]["organization_alias"] = ORG_MARKER
    with TestClient(create_app(tmp_settings)) as client:
        created = client.post(
            PROFILES_PATH,
            json=payload,
            headers=_request_headers(),
            params={"debug_token": QUERY_MARKER},
        )
        assert created.status_code == 201, created.text
        assert created.headers["x-request-id"] == "trace-priv-log-001"
        assert client.get(
            "/healthz", params={"access_token": QUERY_MARKER}, headers=_request_headers()
        ).status_code == 200

    log_text = captured_logs.getvalue()
    request_lines = [
        line for line in log_text.splitlines() if "request method=" in line
    ]
    assert len(request_lines) == 2
    assert any("path=/api/v1/company-profiles" in line for line in request_lines)
    assert any("path=/healthz" in line for line in request_lines)
    assert all(REQUEST_LOG_RE.search(line) for line in request_lines)
    assert "trace_id=trace-priv-log-001" in request_lines[0]
    for marker in (
        PROJECT_MARKER,
        ORG_MARKER,
        QUERY_MARKER,
        COOKIE_MARKER,
        BEARER_MARKER,
        APIKEY_MARKER,
    ):
        assert marker not in log_text, f"request log leaked {marker!r}"


def test_unsafe_trace_header_is_replaced_and_never_echoed(captured_logs, tmp_settings) -> None:
    unsafe = "bad trace SECRET-XRID-5e6f C:\\secret\\path"
    with TestClient(create_app(tmp_settings)) as client:
        response = client.get("/healthz", headers={"X-Request-ID": unsafe})
    assert response.status_code == 200
    echoed = response.headers["x-request-id"]
    assert echoed != unsafe
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", echoed)
    log_text = captured_logs.getvalue()
    assert "SECRET-XRID-5e6f" not in log_text
    assert "C:\\secret" not in log_text
    assert log_text.strip(), "expected a request log line"


# ---------------------------------------------------------------------------
# Error responses: generic, no full request body echo
# ---------------------------------------------------------------------------
def test_validation_error_lists_fields_only_and_never_echoes_sensitive_values(
    captured_logs, tmp_settings
) -> None:
    payload = _case_payload()
    payload["security"]["raw_documents_egress_allowed"] = VALIDATION_BODY_MARKER
    payload["sample"] = {
        "sample_provided": "import_now",
        "sample_representativeness": "covers_main_types",
        "sample_source": {"selection_mode": "directory", "path": "shared-drive"},
        "sample_selection_method": "enterprise_selected",
        "local_processing_acknowledged": True,
        "external_analysis_authorized": True,
        "external_analysis_authorization_details": f"provider uses {CREDENTIAL_BODY_MARKER}",
    }
    with TestClient(create_app(tmp_settings)) as client:
        response = client.post(
            PROFILES_PATH, json=payload, headers=_request_headers("trace-priv-422")
        )
    error = _assert_unified_error(response, 422, "validation_error")
    assert error["trace_id"] == "trace-priv-422"
    assert isinstance(error["details"], list) and error["details"]
    for entry in error["details"]:
        assert set(entry) == {"field", "message", "type"}
        assert VALIDATION_BODY_MARKER not in entry["message"]
        assert CREDENTIAL_BODY_MARKER not in entry["message"]
        assert len(entry["field"]) <= 200
        assert len(entry["message"]) <= 500
    assert VALIDATION_BODY_MARKER not in response.text
    assert CREDENTIAL_BODY_MARKER not in response.text
    # The raw request body must never be reflected in the error response.
    assert "raw_documents_egress_allowed" not in response.text or (
        "security.raw_documents_egress_allowed" in response.text
    )
    log_text = captured_logs.getvalue()
    assert VALIDATION_BODY_MARKER not in log_text
    assert CREDENTIAL_BODY_MARKER not in log_text
    assert COOKIE_MARKER not in log_text


def test_not_found_error_does_not_echo_arbitrary_path_secrets(
    captured_logs, tmp_settings
) -> None:
    with TestClient(create_app(tmp_settings)) as client:
        response = client.get(
            f"{PROFILES_PATH}/NO-SUCH-TRACE-SECRET-9z8y",
            headers=_request_headers("trace-priv-404"),
        )
    error = _assert_unified_error(response, 404, "company_profile_not_found")
    assert error["trace_id"] == "trace-priv-404"
    for marker in REQUEST_SECRET_MARKERS:
        assert marker not in response.text
    # The 404 details only echo the resource identifier the caller supplied
    # in the URL path (never request headers, cookies or bodies).
    assert error["details"] == {"profile_trace_id": "NO-SUCH-TRACE-SECRET-9z8y"}
    log_text = captured_logs.getvalue()
    for marker in REQUEST_SECRET_MARKERS:
        assert marker not in log_text
    # The request log records the request path as metadata (that is the URL
    # the client chose to call) and nothing else about the identifier.
    request_lines = [line for line in log_text.splitlines() if "request method=" in line]
    assert len(request_lines) == 1
    assert REQUEST_LOG_RE.search(request_lines[0])
    assert "path=/api/v1/company-profiles/NO-SUCH-TRACE-SECRET-9z8y" in request_lines[0]
    assert "NO-SUCH-TRACE-SECRET-9z8y" not in log_text.replace(request_lines[0], "")


def test_unhandled_error_returns_generic_body_without_traceback_or_paths(
    captured_logs, tmp_settings
) -> None:
    app: FastAPI = create_app(tmp_settings)
    boom_body = "SECRET-BODY-Z-do-not-echo"
    boom_query = "SECRET-QUERY-Z-do-not-echo"

    @app.get("/api/v1/_test/boom")
    async def _boom() -> dict[str, str]:  # pragma: no cover - always raises
        raise RuntimeError("internal failure detail should stay server-side")

    @app.post("/api/v1/_test/boom")
    async def _boom_post() -> dict[str, str]:  # pragma: no cover - always raises
        raise RuntimeError("internal failure detail should stay server-side")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/api/v1/_test/boom",
            params={"token": boom_query},
            headers=_request_headers("trace-priv-500"),
        )
        # The body of a POST is not even read by the failing route; still
        # confirm a failing POST does not echo it either.
        response2 = client.post(
            "/api/v1/_test/boom",
            content=json.dumps({"secret_body": boom_body}),
            headers={
                "Content-Type": "application/json",
                "X-Request-ID": "trace-priv-500",
            },
        )
    for resp in (response, response2):
        error = _assert_unified_error(resp, 500, "internal_error")
        assert error["message"] == "Internal server error."
        assert error["details"] is None
        assert error["trace_id"] == "trace-priv-500"
        lowered = resp.text.lower()
        for forbidden in ("traceback", "runtimeerror", "do-not-echo", "secret_body"):
            assert forbidden not in lowered
        assert "C:\\" not in resp.text
    log_text = captured_logs.getvalue()
    assert "unhandled_exception" in log_text
    assert "trace_id=trace-priv-500" in log_text
    assert boom_query not in log_text
    assert boom_body not in log_text
    for marker in REQUEST_SECRET_MARKERS:
        assert marker not in log_text
    # The request log lines remain metadata only even for the failing calls.
    for line in log_text.splitlines():
        if "request method=" in line:
            assert REQUEST_LOG_RE.search(line)
            assert "boom" not in line.lower() or "path=/api/v1/_test/boom" in line


# ---------------------------------------------------------------------------
# Database and report exports: no credentials, tokens, paths from requests
# ---------------------------------------------------------------------------
def test_database_and_report_exports_do_not_store_request_secrets_or_paths(
    tmp_settings,
) -> None:
    payload = _case_payload()
    payload["project"]["project_name"] = PROJECT_MARKER
    payload["project"]["organization_alias"] = ORG_MARKER
    trace_id = payload["trace_id"]
    with TestClient(create_app(tmp_settings)) as client:
        created = client.post(
            PROFILES_PATH,
            json=payload,
            headers=_request_headers("trace-priv-store"),
            params={"debug_token": QUERY_MARKER},
        )
        assert created.status_code == 201, created.text
        assert created.json()["assessment"]["status"] == "ready"
        recommendation = client.post(
            RECOMMENDATIONS_PATH, json={"trace_id": trace_id}
        )
        assert recommendation.status_code == 201, recommendation.text
        report = client.post(REPORTS_PATH, json={"trace_id": trace_id})
        assert report.status_code == 201, report.text
        report_id = report.json()["report_id"]
        json_download = client.get(
            f"{REPORTS_PATH}/{report_id}/download?format=json",
            params={"access_token": QUERY_MARKER},
            headers=_request_headers("trace-priv-export"),
        )
        html_download = client.get(
            f"{REPORTS_PATH}/{report_id}/download?format=html",
            headers=_request_headers("trace-priv-export"),
        )
        manifest_download = client.get(
            f"{REPORTS_PATH}/{report_id}/manifest?format=json",
            headers=_request_headers("trace-priv-export"),
        )
    assert json_download.status_code == 200
    assert html_download.status_code == 200
    assert manifest_download.status_code == 200

    # 1. Export filename is derived from the report id only.
    for download, suffix in ((json_download, ".json"), (html_download, ".html")):
        disposition = download.headers["content-disposition"]
        assert f'filename="{report_id}{suffix}"' in disposition
        assert PROJECT_MARKER not in disposition
        assert ORG_MARKER not in disposition
        assert "C:\\" not in disposition
        assert "/" not in disposition.split("filename=")[1]

    # 2. SQLite database bytes: no credentials, query tokens or host paths.
    db_dir = Path(tmp_settings.db_path).parent
    db_blobs = b"".join(
        path.read_bytes()
        for path in sorted(db_dir.glob(Path(tmp_settings.db_path).name + "*"))
    )
    assert db_blobs, "expected the SQLite database file(s)"
    host_path_markers = (
        str(db_dir).encode("utf-8"),
        str(ROOT).encode("utf-8"),
        str(tmp_settings.project_root).encode("utf-8"),
        b"AppData\\Local",
    )
    for marker in REQUEST_SECRET_MARKERS:
        assert marker.encode() not in db_blobs, f"database leaked {marker!r}"
    for marker in host_path_markers:
        assert marker not in db_blobs, "database leaked a host path"

    # 3. Exported artifacts: request-only secrets and host paths never appear.
    for download in (json_download, html_download, manifest_download):
        body = download.content
        for marker in REQUEST_SECRET_MARKERS:
            assert marker.encode() not in body, f"export leaked {marker!r}"
        for marker in host_path_markers:
            assert marker not in body, "export leaked a host path"
        assert b"Bearer " not in body
    html_text = html_download.content.decode("utf-8")
    assert COOKIE_MARKER not in html_text
    assert "<script" not in html_text.lower()
    # The report is a structured document that includes the submitted profile
    # fields as data, but never as an unstructured request dump.
    report_json = json.loads(json_download.content)
    assert report_json["trace_id"] == trace_id


# ---------------------------------------------------------------------------
# File-name / enterprise-alias minimisation on analysis labels
# ---------------------------------------------------------------------------
def test_source_label_rejects_paths_and_secrets_without_echoing_the_value() -> None:
    assert validate_source_label("客户别名-样本-01") == "客户别名-样本-01"
    bad_labels = (
        r"C:\Users\secret\企业别名\docs",
        "企业别名/子目录",
        "api_key=sk-1234567890abcdef",
        "token-SECRET-LABEL-123",
        "..\\escape",
    )
    for bad in bad_labels:
        with pytest.raises(UsageError) as excinfo:
            validate_source_label(bad)
        assert excinfo.value.code == "invalid_source_label"
        assert bad not in excinfo.value.message
        assert "secret" not in excinfo.value.message.lower().replace("non-secret", "")
        assert excinfo.value.details == {"setting": "source_label"}
