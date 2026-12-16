"""Stage-8 zero-external tests: default offline behaviour and external gates.

The main flows (profile save, recommendation, report generation and export,
local document analysis) must make no outbound DNS/socket/HTTP call when no
external service is configured.  The same rule is checked statically against
the Python sources and the static web assets: no network/telemetry/auto-update
imports, only same-origin relative ``fetch`` calls.  External adapters refuse
to run unless an explicit, complete authorisation is supplied.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.cli.benchmark import _CliError, _build_adapter
from app.main import create_app
from app.services.benchmark_adapters import (
    AdapterNotAuthorizedError,
    AdapterNotConfiguredError,
    ExternalAuthorization,
    ExternalRealAdapter,
)
from app.services.benchmark_runner import run_benchmark
from app.services.benchmark_store import list_runs
from app.services.case_loader import load_case_bundle
from tests.unit.test_stage7_runtime import make_eval_set, make_protocol
from tools.analyze_documents import main as analyze_main

ROOT = Path(__file__).resolve().parents[2]
PROFILES_PATH = "/api/v1/company-profiles"
RECOMMENDATIONS_PATH = "/api/v1/recommendations"
REPORTS_PATH = "/api/v1/reports"

# Native network / socket modules that must never be imported by app/tools.
NETWORK_MODULES = {
    "socket",
    "ssl",
    "urllib",
    "http",
    "requests",
    "httpx",
    "aiohttp",
    "ftplib",
    "smtplib",
    "telnetlib",
    "xmlrpc",
    "websockets",
    "paramiko",
}
PROCESS_MODULES = {"subprocess"}
TELEMETRY_TOKENS = (
    "telemetry",
    "sentry",
    "posthog",
    "mixpanel",
    "crashlytics",
    "datadog",
    "newrelic",
    "update_check",
    "auto_update",
    "version_check",
    "remote_config",
    "sendBeacon",
)


def _case_payload(case_id: str) -> dict[str, Any]:
    return load_case_bundle(case_id).variants[0].input.model_dump(mode="json")


def _imported_top_modules(tree: ast.AST) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def _python_files(*roots: Path) -> list[Path]:
    files: list[Path] = []
    for root in roots:
        files.extend(sorted(root.rglob("*.py")))
    return files


# ---------------------------------------------------------------------------
# Static boundary: no network / telemetry / implicit-update code paths
# ---------------------------------------------------------------------------
def test_app_and_tools_python_sources_have_no_network_or_subprocess_imports() -> None:
    files = _python_files(ROOT / "app", ROOT / "tools")
    assert files, "expected production Python files to audit"
    offending: list[str] = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        modules = _imported_top_modules(tree)
        bad = modules & (NETWORK_MODULES | PROCESS_MODULES)
        if bad:
            offending.append(f"{path.relative_to(ROOT)}: imports {sorted(bad)}")
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "os"
                and node.func.attr in {"system", "popen", "execv", "execve", "spawnv"}
            ):
                offending.append(f"{path.relative_to(ROOT)}: os.{node.func.attr} call")
    assert offending == []


def test_app_and_tools_sources_contain_no_telemetry_or_implicit_update_tokens() -> None:
    offending: list[str] = []
    for path in _python_files(ROOT / "app", ROOT / "tools"):
        lowered = path.read_text(encoding="utf-8").lower()
        for token in TELEMETRY_TOKENS:
            if token.lower() in lowered:
                offending.append(f"{path.relative_to(ROOT)}: contains {token!r}")
    assert offending == []


def test_static_assets_reference_only_same_origin_relative_resources() -> None:
    static_root = ROOT / "app" / "static"
    files = sorted(p for p in static_root.rglob("*") if p.is_file())
    assert files, "expected static assets to audit"
    allowed_fetch_files = {
        "app/static/wizard/wizard.js",
        "app/static/benchmarks/benchmarks.js",
    }
    fetch_files: set[str] = set()
    offending: list[str] = []
    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="ignore")
        lowered = text.lower()
        for scheme in ("http://", "https://", "ws://", "wss://"):
            if scheme in lowered:
                offending.append(f"{relative}: contains {scheme!r}")
        for token in ("websocket", "eventsource", "sendbeacon", "importscripts", "@import"):
            if token in lowered:
                offending.append(f"{relative}: contains {token!r}")
        if "fetch(" in text:
            fetch_files.add(relative)
    assert offending == []
    # Only the two same-origin API client wrappers issue fetch calls.
    assert fetch_files == allowed_fetch_files

    wizard = (static_root / "wizard" / "wizard.js").read_text(encoding="utf-8")
    assert "fetch(url, init)" in wizard
    # Every wizard API call uses a relative /api/v1 path literal.
    api_calls = re.findall(r"api\(\s*'(?:GET|POST|PUT|PATCH|DELETE)'\s*,\s*'([^']*)'", wizard)
    assert api_calls, "expected wizard API calls"
    assert all(url.startswith("/api/v1/") for url in api_calls)

    benchmarks = (static_root / "benchmarks" / "benchmarks.js").read_text(encoding="utf-8")
    assert 'var API = meta.api_base || "/api/v1/benchmarks";' in benchmarks
    assert 'credentials: "same-origin"' in benchmarks
    assert "fetch(path, init)" in benchmarks


# ---------------------------------------------------------------------------
# Runtime: the main flows never open a socket when nothing external is set up
# ---------------------------------------------------------------------------
def test_profile_recommendation_report_export_flow_never_reaches_network(
    offline_guard, tmp_settings
) -> None:
    payload = _case_payload("case_05_department_acl")
    with TestClient(create_app(tmp_settings)) as client:
        created = client.post(PROFILES_PATH, json=payload)
        assert created.status_code == 201, created.text
        assert created.json()["assessment"]["status"] == "ready"

        recommendation = client.post(
            RECOMMENDATIONS_PATH, json={"trace_id": payload["trace_id"]}
        )
        assert recommendation.status_code == 201, recommendation.text
        recommendation_id = recommendation.json()["id"]
        assert client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}").status_code == 200
        assert (
            client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}/trace").status_code
            == 200
        )

        report = client.post(REPORTS_PATH, json={"trace_id": payload["trace_id"]})
        assert report.status_code == 201, report.text
        report_id = report.json()["report_id"]
        assert client.get(f"{REPORTS_PATH}/{report_id}").status_code == 200
        assert (
            client.get(f"{REPORTS_PATH}/{report_id}/download?format=json").status_code
            == 200
        )
        assert (
            client.get(f"{REPORTS_PATH}/{report_id}/download?format=html").status_code
            == 200
        )
        assert (
            client.get(f"{REPORTS_PATH}/{report_id}/manifest?format=json").status_code
            == 200
        )
        assert client.get("/healthz").status_code == 200
    assert offline_guard == []


def test_local_document_analysis_never_reaches_network_even_with_remote_links(
    offline_guard, tmp_path, capsys
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    # Documents that *reference* remote resources: analysis must treat them
    # as plain bytes and never fetch them.
    (corpus / "notes.html").write_text(
        "<html><head>"
        '<link rel="stylesheet" href="https://cdn.example.invalid/theme.css">'
        '<script src="https://cdn.example.invalid/app.js"></script>'
        "</head><body>"
        '<img src="http://images.example.invalid/logo.png" alt="logo">'
        "<p>Refund window is 30 days. " + ("policy text " * 40) + "</p>"
        "</body></html>",
        encoding="utf-8",
    )
    (corpus / "memo.md").write_text(
        "# Memo\n\n" + ("Internal guidance without any remote fetch. " * 30),
        encoding="utf-8",
    )
    output = tmp_path / "document-profile.json"
    code = analyze_main(
        [
            "--directory",
            str(corpus),
            "--output",
            str(output),
            "--strategy",
            "full",
            "--seed",
            "4",
        ]
    )
    capsys.readouterr()
    assert code == 0, "local document analysis should succeed offline"
    assert offline_guard == []
    profile = json.loads(output.read_text(encoding="utf-8"))
    snapshot = profile["envelope"]["config_snapshot"]
    assert snapshot["offline"] is True
    assert snapshot["external_calls_enabled"] is False


# ---------------------------------------------------------------------------
# Benchmark external adapter: fail closed without explicit authorisation
# ---------------------------------------------------------------------------
def _run_adapter(adapter: ExternalRealAdapter, db_path: Path, run_id: str):
    return run_benchmark(
        db_path=db_path,
        adapter=adapter,
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id=run_id,
    )


def test_external_adapter_is_disabled_by_default_and_never_calls_transport(
    tmp_path,
) -> None:
    called: list[Any] = []
    adapter = ExternalRealAdapter(transport=lambda request: called.append(request))
    db_path = tmp_path / "bench.sqlite3"
    with pytest.raises(AdapterNotAuthorizedError):
        _run_adapter(adapter, db_path, "run-priv-denied")
    assert called == []
    assert list_runs(db_path) == []


def test_external_authorization_flag_alone_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ExternalAuthorization(enabled=True)
    with pytest.raises(ValidationError):
        ExternalAuthorization(enabled=True, authorized_by="owner", authorization_ref="ticket-1")


def test_authorized_external_adapter_without_transport_fails_closed(tmp_path) -> None:
    adapter = ExternalRealAdapter(
        authorization=ExternalAuthorization(
            enabled=True,
            authorized_by="owner",
            authorization_ref="ticket-1",
            allow_network=True,
        ),
        transport=None,
    )
    db_path = tmp_path / "bench.sqlite3"
    with pytest.raises(AdapterNotConfiguredError):
        _run_adapter(adapter, db_path, "run-priv-noraise")
    assert list_runs(db_path) == []


def test_cli_build_adapter_requires_explicit_and_complete_authorization() -> None:
    base = dict(
        external=False,
        authorize_external=False,
        seed=7,
        authorized_by=None,
        authorization_ref=None,
        allow_network=False,
    )
    # Simulated adapter is the default and is not the external one.
    simulated = _build_adapter(argparse.Namespace(**base))
    assert not isinstance(simulated, ExternalRealAdapter)

    external = dict(base, external=True)
    with pytest.raises(_CliError) as missing_flag:
        _build_adapter(argparse.Namespace(**external))
    assert missing_flag.value.code == "external_requires_authorization"

    incomplete = dict(
        external, authorize_external=True, authorized_by="owner", allow_network=False
    )
    with pytest.raises(_CliError) as partial:
        _build_adapter(argparse.Namespace(**incomplete))
    assert partial.value.code == "external_authorization_incomplete"

    complete = dict(
        external,
        authorize_external=True,
        authorized_by="owner",
        authorization_ref="ticket-1",
        allow_network=True,
    )
    adapter = _build_adapter(argparse.Namespace(**complete))
    assert isinstance(adapter, ExternalRealAdapter)
    # Even a fully authorised CLI adapter has no transport: it fails closed.
    assert adapter._transport is None
    assert adapter.authorization.enabled is True
    with pytest.raises(AdapterNotConfiguredError):
        adapter.preflight(make_protocol(), make_protocol().candidates[0])
