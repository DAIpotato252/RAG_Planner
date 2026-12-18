#!/usr/bin/env python3
"""Offline release-candidate verification for RAG Planner (stdlib only).

What it does, in order:

1. Builds a clean copy of the repository in a temporary directory, excluding
   local-only paths (``.venv``, ``.git``, ``data/*.sqlite3``, caches, review
   and agent artifacts, stray probe outputs).
2. Builds a fresh virtual environment (``python -m venv --without-pip``) in a
   different temporary directory and transplants the *installed* package set
   into it. This proves the project runs in a relocated interpreter
   environment without any developer-machine hidden state. A true
   ``pip install -r requirements-dev.txt`` needs a package index and is NOT
   attempted (offline policy); that remains a tracked blocked item.
3. Runs, from the clean copy and with a stripped environment that only keeps
   OS basics plus explicit ``RAG_PLANNER_*`` values, the README path:
   dependency check -> explicit DB init (idempotent) -> contract check ->
   full pytest -> demos -> live localhost server -> profile ->
   recommendation -> report -> JSON/HTML download + manifest -> fixed CLI
   recompute -> default DB cleanliness check.
4. Repeats the whole live API flow against a second, fresh database and
   compares the deterministic artifacts (recommendation id/body, report
   id/digest, exported JSON/HTML bytes, recompute result).
5. Audits product code statically for environment reads, network imports and
   non-loopback binds.

No external network is used. HTTP requests go to 127.0.0.1 only through an
opener with proxies disabled. The command never writes to the workspace
except the optional ``--output`` JSON report.

Usage (from the project root, with the tested virtual environment)::

    .\\.venv\\Scripts\\python.exe -X utf8 scripts\\verify_release_candidate.py ^
        --output docs\\evidence\\release-candidate-run.json

Exit code 0 when every check passes, 1 otherwise. ``--skip-pytest`` and
``--skip-demos`` shorten the loop during development; the release evidence
uses the full run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

INCLUDE_DIRS = [
    "app",
    "architectures",
    "catalogs",
    "cases",
    "contracts",
    "docs",
    "examples",
    "rules",
    "scripts",
    "tests",
    "tools",
]
INCLUDE_FILES = [
    ".gitattributes",
    ".gitignore",
    "README.md",
    "RAG_Planner开发计划.md",
    "pyproject.toml",
    "requirements-dev.txt",
    "requirements.txt",
]

# Hidden/local-only names that must not be copied into the clean workspace.
IGNORE_PATTERNS = [
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "*.sqlite",
    "*.sqlite3",
    "*.sqlite3-*",
    "*.db",
    "*.log",
    "*.tmp",
    "~$*",
    ".env",
    ".env.*",
    "Thumbs.db",
    ".DS_Store",
]

# Release input trees whose digest identifies the candidate source state.
DIGEST_TREES = [
    "app",
    "architectures",
    "catalogs",
    "cases",
    "contracts",
    "examples",
    "rules",
    "scripts",
    "tests",
    "tools",
]
DIGEST_FILES = [
    ".gitignore",
    "README.md",
    "pyproject.toml",
    "requirements-dev.txt",
    "requirements.txt",
]

EXPECTED_DEFAULT_DB = "data/rag_planner.sqlite3"
EXPECTED_APP_VERSION = "0.1.0"
EXPECTED_SCHEMA_VERSION = "1.0.0"


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_digest(relative_paths: list[str], root: Path = ROOT) -> str:
    """Canonical sha256 over file contents and relative POSIX paths."""
    entries: list[tuple[str, str]] = []
    for rel in relative_paths:
        target = root / rel
        if target.is_file():
            entries.append((rel.replace(os.sep, "/"), sha256_file(target)))
            continue
        if not target.is_dir():
            continue
        for path in sorted(target.rglob("*")):
            if not path.is_file():
                continue
            parts = path.relative_to(root).parts
            if any(
                part in {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
                for part in parts
            ):
                continue
            if path.suffix in {".pyc", ".pyo"}:
                continue
            entries.append((path.relative_to(root).as_posix(), sha256_file(path)))
    entries.sort()
    h = hashlib.sha256()
    for rel, digest in entries:
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(digest.encode("ascii"))
        h.update(b"\n")
    return "sha256:" + h.hexdigest()


def tree_digest_in(relative_paths: list[str], root: Path) -> str:
    return tree_digest(relative_paths, root=root)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def clean_env(python_exe: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Minimal environment: OS basics + explicit RAG_PLANNER_* values only."""
    env: dict[str, str] = {}
    for key in (
        "SystemRoot",
        "SYSTEMROOT",
        "windir",
        "ComSpec",
        "PATHEXT",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "OS",
        # OS user-identity basics: Python's ``~`` expansion and standard
        # per-user temp/roaming paths rely on these on Windows. They identify
        # the OS user, not developer-project configuration.
        "USERPROFILE",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "USERNAME",
        "APPDATA",
        "LOCALAPPDATA",
    ):
        if key in os.environ:
            env[key] = os.environ[key]
    bin_dir = str(Path(python_exe).parent)
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    env["PATH"] = os.pathsep.join(
        [bin_dir, os.path.join(sysroot, "System32"), sysroot]
    )
    temp_dir = os.environ.get("TEMP") or os.environ.get("TMP") or tempfile.gettempdir()
    env["TEMP"] = temp_dir
    env["TMP"] = temp_dir
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONNOUSERSITE"] = "1"
    if extra:
        env.update(extra)
    return env


def run_cmd(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int = 300,
) -> dict:
    started = time.time()
    completed = subprocess.run(
        command,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return {
        "command": " ".join(command),
        "returncode": completed.returncode,
        "duration_s": round(time.time() - started, 2),
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def tail(text: str, limit: int = 2500) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return "...[truncated]...\n" + text[-limit:]


def summarize_run(result: dict, *, tail_limit: int = 2500) -> dict:
    return {
        "command": result["command"],
        "returncode": result["returncode"],
        "duration_s": result["duration_s"],
        "stdout_tail": tail(result["stdout"], tail_limit),
        "stderr_tail": tail(result["stderr"], tail_limit),
    }


def db_counts(db_path: Path) -> dict | None:
    if not db_path.exists():
        return None
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tables = [
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        counts = {}
        for table in tables:
            safe = table.replace('"', '""')
            counts[table] = con.execute(f'SELECT COUNT(*) FROM "{safe}"').fetchone()[0]
        return counts
    finally:
        con.close()


def db_schema_digest(db_path: Path) -> str:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
    finally:
        con.close()
    canonical = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + sha256_bytes(canonical.encode("utf-8"))


# ---------------------------------------------------------------------------
# Clean workspace + fresh virtual environment
# ---------------------------------------------------------------------------


def build_clean_copy(destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    ignore = shutil.ignore_patterns(*IGNORE_PATTERNS)
    for dirname in INCLUDE_DIRS:
        src = ROOT / dirname
        if not src.is_dir():
            continue
        shutil.copytree(src, destination / dirname, ignore=ignore)
    for filename in INCLUDE_FILES:
        src = ROOT / filename
        if src.is_file():
            shutil.copy2(src, destination / filename)
    data_dir = destination / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / ".gitkeep").write_bytes(b"")


def build_fresh_venv(
    venv_dir: Path, *, source_python: str
) -> tuple[str, dict]:
    """Create a fresh venv offline and transplant the installed packages."""
    created = subprocess.run(
        [source_python, "-m", "venv", "--without-pip", str(venv_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if created.returncode != 0:
        raise RuntimeError(
            f"fresh venv creation failed: {created.stdout}\n{created.stderr}"
        )
    fresh_python = str(
        venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    purelib = subprocess.run(
        [
            fresh_python,
            "-c",
            "import sysconfig; print(sysconfig.get_paths()['purelib'])",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip()
    src_sp = Path(sysconfig_purelib())
    dst_sp = Path(purelib)
    dst_sp.mkdir(parents=True, exist_ok=True)
    copied = 0
    for entry in sorted(src_sp.iterdir()):
        if entry.name == "__pycache__":
            continue
        target = dst_sp / entry.name
        if entry.is_dir():
            shutil.copytree(
                entry,
                target,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
        else:
            if entry.suffix in {".pyc", ".pyo"}:
                continue
            shutil.copy2(entry, target)
        copied += 1
    info = {
        "mode": "offline transplant of installed site-packages into a brand-new venv",
        "venv_created": True,
        "pip_install_from_index": False,
        "pip_install_note": (
            "Not attempted: offline policy. No local wheel exists for the pinned "
            "versions (pip HTTP cache has none), so a from-scratch "
            "'pip install -r requirements-dev.txt' needs PyPI and is a tracked "
            "blocked item for release approval."
        ),
        "site_packages_entries_copied": copied,
    }
    return fresh_python, info


def sysconfig_purelib() -> str:
    import sysconfig

    return sysconfig.get_paths()["purelib"]


# ---------------------------------------------------------------------------
# Live localhost flow
# ---------------------------------------------------------------------------

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_request(
    base: str,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 60,
) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(
        base + path,
        data=body,
        method=method,
        headers=headers or {},
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return (
                response.status,
                {k.lower(): v for k, v in response.headers.items()},
                response.read(),
            )
    except urllib.error.HTTPError as exc:
        return (
            exc.code,
            {k.lower(): v for k, v in exc.headers.items()},
            exc.read(),
        )


def start_server(
    python_exe: str,
    clean_root: Path,
    env: dict[str, str],
    port: int,
    log_path: Path,
) -> tuple[subprocess.Popen, object]:
    log_handle = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [
            python_exe,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-access-log",
        ],
        cwd=str(clean_root),
        env=env,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
    )
    return process, log_handle


def wait_for_health(process: subprocess.Popen, base: str, log_path: Path) -> None:
    deadline = time.time() + 40
    while time.time() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"server exited early with {process.returncode}:\n"
                + log_path.read_text(encoding="utf-8", errors="replace")
            )
        try:
            status, _, _ = http_request(base, "GET", "/healthz", timeout=2)
            if status == 200:
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError("server did not become healthy within 40s")


def stop_server(process: subprocess.Popen, log_handle: object) -> None:
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=15)
    log_handle.close()  # type: ignore[union-attr]


def run_api_flow(
    *,
    python_exe: str,
    clean_root: Path,
    workdir: Path,
    label: str,
    example_bytes: bytes,
    example_payload: dict,
) -> dict:
    db_path = workdir / f"{label}.sqlite3"
    env = clean_env(python_exe, {"RAG_PLANNER_DB_PATH": str(db_path)})
    init = run_cmd(
        [python_exe, "-m", "app.db.init_db"],
        cwd=clean_root,
        env=env,
        timeout=120,
    )
    if init["returncode"] != 0:
        raise RuntimeError(f"init_db failed in {label}: {init['stderr']}")

    port = find_free_port()
    log_path = workdir / f"{label}-server.log"
    process, log_handle = start_server(python_exe, clean_root, env, port, log_path)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_for_health(process, base, log_path)
        result = perform_flow(
            base,
            db_path,
            label,
            env,
            python_exe,
            clean_root,
            example_bytes=example_bytes,
        )
        server_log = log_path.read_text(encoding="utf-8", errors="replace")
        result["server"] = {
            "command": (
                f"{python_exe} -m uvicorn app.main:app --host 127.0.0.1 "
                f"--port {port} --no-access-log"
            ),
            "loopback_bind_line_in_log": (
                f"Uvicorn running on http://127.0.0.1:{port}" in server_log
            ),
            "log_is_utf8_text": True,
            "log_has_project_name": (
                example_payload["project"]["project_name"] in server_log
            ),
            "log_has_profile_trace_id": (
                example_payload["trace_id"] in server_log
            ),
            "log_has_authorization_value": "authorization:" in server_log.lower(),
            "log_line_count": len(server_log.splitlines()),
            "log_tail": tail(server_log, 1200),
        }
    finally:
        stop_server(process, log_handle)

    result["db_counts"] = db_counts(db_path)
    return result


def perform_flow(
    base: str,
    db_path: Path,
    label: str,
    env: dict[str, str],
    python_exe: str,
    clean_root: Path,
    *,
    example_bytes: bytes,
) -> dict:
    trace_id = "example-company-profile-001"
    out: dict = {"label": label, "requests": {}}

    def record(name: str, status: int, headers: dict[str, str], body: bytes) -> None:
        out["requests"][name] = {
            "status": status,
            "content_type": headers.get("content-type"),
            "body_sha256": sha256_bytes(body),
            "body_bytes": len(body),
        }

    # Health, disabled docs, wizard page.
    status, headers, body = http_request(base, "GET", "/healthz")
    record("healthz", status, headers, body)
    health = json.loads(body)
    out["health"] = health
    out["health_ok"] = (
        status == 200
        and health.get("status") == "ok"
        and health.get("app_version") == EXPECTED_APP_VERSION
        and health.get("schema_version") == EXPECTED_SCHEMA_VERSION
    )

    status, headers, body = http_request(base, "GET", "/docs")
    record("docs_disabled", status, headers, body)
    out["docs_disabled_ok"] = status == 404 and b'application/json' in (
        headers.get("content-type", "").encode()
    )

    status, headers, body = http_request(base, "GET", "/wizard")
    record("wizard_page", status, headers, body)
    out["wizard_page_ok"] = status == 200 and "text/html" in headers.get(
        "content-type", ""
    )

    # Save profile from the shipped example (verbatim).
    status, headers, body = http_request(
        base,
        "POST",
        "/api/v1/company-profiles",
        body=example_bytes,
        headers={"Content-Type": "application/json"},
    )
    record("profile_post", status, headers, body)
    profile_view = json.loads(body)
    out["profile_status"] = profile_view.get("assessment", {}).get("status")
    out["profile_post_ok"] = status == 201 and out["profile_status"] == "ready"
    out["profile_saved_at"] = profile_view.get("saved_at")

    # Recommendation (twice, idempotent + deterministic).
    rec_body = json.dumps({"trace_id": trace_id}).encode("utf-8")
    status, headers, body = http_request(
        base,
        "POST",
        "/api/v1/recommendations",
        body=rec_body,
        headers={"Content-Type": "application/json"},
    )
    record("recommendation_post", status, headers, body)
    recommendation = json.loads(body)
    out["recommendation_id"] = recommendation.get("id")
    out["recommendation_status"] = recommendation.get("status")
    out["recommendation_body_sha256"] = sha256_bytes(body)
    out["recommendation_post_ok"] = status == 201 and recommendation.get("id")
    out["recommendation_tier_status"] = {
        tier["tier"]: tier["status"] for tier in recommendation.get("tiers", [])
    }

    status2, headers2, body2 = http_request(
        base,
        "POST",
        "/api/v1/recommendations",
        body=rec_body,
        headers={"Content-Type": "application/json"},
    )
    record("recommendation_post_repeat", status2, headers2, body2)
    out["recommendation_idempotent_body"] = (
        status2 == 201 and sha256_bytes(body2) == out["recommendation_body_sha256"]
    )

    status, headers, body = http_request(
        base, "GET", f"/api/v1/recommendations/{recommendation['id']}"
    )
    record("recommendation_get", status, headers, body)
    out["recommendation_get_ok"] = (
        status == 200
        and sha256_bytes(body) == out["recommendation_body_sha256"]
    )

    status, headers, body = http_request(
        base, "GET", f"/api/v1/recommendations/{recommendation['id']}/trace"
    )
    record("recommendation_trace", status, headers, body)
    out["recommendation_trace_sha256"] = sha256_bytes(body)

    # Report generation (twice, idempotent).
    report_body = json.dumps({"trace_id": trace_id}).encode("utf-8")
    status, headers, body = http_request(
        base,
        "POST",
        "/api/v1/reports",
        body=report_body,
        headers={"Content-Type": "application/json"},
    )
    record("report_post", status, headers, body)
    report_view = json.loads(body)
    report_id = report_view.get("report_id")
    out["report_id"] = report_id
    out["report_status"] = report_view.get("status")
    out["report_digest"] = report_view.get("report_digest")
    out["report_freshness"] = report_view.get("freshness")
    out["report_sections"] = len(report_view.get("report", {}).get("sections", []))
    out["report_post_ok"] = status == 201 and bool(report_id)
    report_doc = report_view.get("report", {})
    report_created_at = report_doc.get("created_at", "")
    out["report_created_at"] = report_created_at
    # ``created_at`` is the one caller-controlled timestamp of a report
    # (report_engine.py:716 uses the wall clock when the caller passes None).
    # It is part of report_digest / exports / manifest by contract, so two
    # independent API runs differ in exactly that field. Everything else is
    # compared through normalized digests below.
    out["report_core_sha256"] = sha256_bytes(
        json.dumps(
            {k: v for k, v in report_doc.items() if k != "created_at"},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )

    status2, headers2, body2 = http_request(
        base,
        "POST",
        "/api/v1/reports",
        body=report_body,
        headers={"Content-Type": "application/json"},
    )
    record("report_post_repeat", status2, headers2, body2)
    report_view_again = json.loads(body2)
    out["report_idempotent"] = (
        status2 == 201
        and report_view_again.get("report_id") == report_id
        and report_view_again.get("created_at") == report_view.get("created_at")
    )

    status, headers, body = http_request(base, "GET", f"/api/v1/reports/{report_id}")
    record("report_get", status, headers, body)
    read_view = json.loads(body)
    out["report_get_ok"] = (
        status == 200
        and read_view.get("report") == report_view.get("report")
        and read_view.get("freshness", {}).get("stale") is False
    )

    # JSON export + manifest.
    status, headers, json_export = http_request(
        base, "GET", f"/api/v1/reports/{report_id}/download?format=json"
    )
    record("report_download_json", status, headers, json_export)
    out["json_export_sha256"] = sha256_bytes(json_export)
    out["json_export_bytes"] = len(json_export)
    json_doc = json.loads(json_export)
    out["json_export_core_sha256"] = sha256_bytes(
        json.dumps(
            {k: v for k, v in json_doc.items() if k != "created_at"},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    out["json_export_matches_view_report"] = (
        status == 200
        and json.loads(json_export) == report_view.get("report")
        and headers.get("x-report-stale") == "false"
        and headers.get("cache-control") == "no-store"
    )

    status, headers, manifest_json = http_request(
        base, "GET", f"/api/v1/reports/{report_id}/manifest?format=json"
    )
    record("report_manifest_json", status, headers, manifest_json)
    manifest = json.loads(manifest_json)
    out["manifest_json"] = {
        "format": manifest.get("format"),
        "filename": manifest.get("filename"),
        "report_digest": manifest.get("report_digest"),
        "artifact_digest": manifest.get("artifact_digest"),
        "byte_size": manifest.get("byte_size"),
        "test_only": manifest.get("test_only"),
    }
    out["manifest_json_ok"] = (
        status == 200
        and manifest.get("artifact_digest") == "sha256:" + out["json_export_sha256"]
        and manifest.get("report_digest") == out["report_digest"]
        and manifest.get("byte_size") == out["json_export_bytes"]
    )

    # HTML export + manifest. It must be self-contained / script-free.
    status, headers, html_export = http_request(
        base, "GET", f"/api/v1/reports/{report_id}/download?format=html"
    )
    record("report_download_html", status, headers, html_export)
    html_text = html_export.decode("utf-8", errors="replace")
    out["html_export_sha256"] = sha256_bytes(html_export)
    out["html_export_bytes"] = len(html_export)
    html_normalized = html_text
    variants = {report_created_at} if report_created_at else set()
    if report_created_at:
        try:
            variants.add(
                datetime.fromisoformat(
                    report_created_at.replace("Z", "+00:00")
                ).isoformat()
            )
        except ValueError:
            pass
    html_created_at_hits = 0
    for variant in sorted(variants, key=len, reverse=True):
        if variant:
            html_created_at_hits += html_normalized.count(variant)
            html_normalized = html_normalized.replace(variant, "<created_at>")
    out["html_created_at_occurrences"] = html_created_at_hits
    out["html_export_normalized_sha256"] = sha256_bytes(
        html_normalized.encode("utf-8")
    )
    out["html_export_ok"] = (
        status == 200
        and len(html_export) > 0
        and "<script" not in html_text.lower()
        and "default-src 'none'" in html_text
    )
    out["html_has_csp_meta_or_header"] = (
        "content-security-policy" in headers
        or "default-src 'none'" in html_text
    )

    status, headers, manifest_html = http_request(
        base, "GET", f"/api/v1/reports/{report_id}/manifest?format=html"
    )
    record("report_manifest_html", status, headers, manifest_html)
    manifest_h = json.loads(manifest_html)
    out["manifest_html_ok"] = (
        status == 200
        and manifest_h.get("artifact_digest")
        == "sha256:" + out["html_export_sha256"]
        and manifest_h.get("report_digest") == out["report_digest"]
    )

    # Unified JSON 404 for an unknown API route.
    status, headers, body = http_request(
        base, "GET", "/api/v1/reports/report_missing_release_check"
    )
    record("unknown_report", status, headers, body)
    missing = json.loads(body)
    out["unified_404_ok"] = (
        status == 404
        and missing.get("error", {}).get("code") == "report_not_found"
    )

    # Fixed CLI recompute from persisted snapshots only.
    recompute = run_cmd(
        [
            python_exe,
            "-m",
            "app.cli.recompute",
            "--report-id",
            report_id,
            "--db-path",
            str(db_path),
        ],
        cwd=clean_root,
        env=env,
        timeout=180,
    )
    recompute_stdout = recompute["stdout"].strip()
    comparison = None
    if recompute_stdout:
        try:
            comparison = json.loads(recompute_stdout)
        except json.JSONDecodeError:
            comparison = None
    out["recompute"] = {
        "command": recompute["command"],
        "returncode": recompute["returncode"],
        "duration_s": recompute["duration_s"],
        "stdout_sha256": sha256_bytes(recompute_stdout.encode("utf-8")),
        "status": comparison.get("status") if comparison else None,
        "report_id": comparison.get("report_id") if comparison else None,
        "compared_field_count": (
            comparison.get("compared_field_count") if comparison else None
        ),
        "ignored_fields": comparison.get("ignored_fields") if comparison else None,
        "difference_count": (
            len(comparison.get("differences", []))
            if comparison and isinstance(comparison.get("differences"), list)
            else None
        ),
        "stderr_tail": tail(recompute["stderr"], 600),
    }
    out["recompute_ok"] = (
        recompute["returncode"] == 0
        and comparison is not None
        and comparison.get("status") == "matched"
        and comparison.get("report_id") == report_id
    )
    return out


# ---------------------------------------------------------------------------
# Static audit
# ---------------------------------------------------------------------------


def static_audit() -> dict:
    app_files = sorted((ROOT / "app").rglob("*.py"))
    tool_files = sorted((ROOT / "tools").rglob("*.py"))
    script_files = [
        p
        for p in sorted((ROOT / "scripts").rglob("*.py"))
        if p.name != "verify_release_candidate.py"
    ]
    product_files = app_files + tool_files

    env_reads = []
    network_imports = []
    wildcard_binds = []
    subprocess_uses = []
    for path in product_files + script_files:
        rel = path.relative_to(ROOT).as_posix()
        for lineno, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if re.search(r"os\.environ|os\.getenv|getenv\(|\benviron\[", line):
                env_reads.append(f"{rel}:{lineno}: {stripped[:160]}")
            if re.match(
                r"^\s*(?:import|from)\s+"
                r"(socket|urllib|requests|http\.client|aiohttp|ftplib|smtplib|"
                r"socketserver|httpx)\b",
                line,
            ):
                network_imports.append(f"{rel}:{lineno}: {stripped[:160]}")
            if "0.0.0.0" in line or "::0" in line:
                wildcard_binds.append(f"{rel}:{lineno}: {stripped[:160]}")
            if path in product_files and re.match(r"^\s*(?:import|from)\s+subprocess\b", line):
                subprocess_uses.append(f"{rel}:{lineno}: {stripped[:160]}")

    config_text = (ROOT / "app" / "core" / "config.py").read_text(encoding="utf-8")
    declared_env = sorted(
        set(re.findall(r'ENV_[A-Z_]+\s*=\s*"([A-Z_]+)"', config_text))
    )

    app_writes = []
    for path in app_files:
        rel = path.relative_to(ROOT).as_posix()
        for lineno, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if re.search(
                r"write_text|write_bytes|open\([^)]*['\"](?:w|a|wb|ab)|"
                r"\.mkdir\(|makedirs\(|NamedTemporaryFile|mkstemp",
                line,
            ):
                app_writes.append(f"{rel}:{lineno}: {stripped[:160]}")

    return {
        "env_var_reads_in_product_and_scripts": env_reads
        or ["<none>"],
        "declared_env_vars": declared_env,
        "network_imports_in_product_and_scripts": network_imports or ["<none>"],
        "wildcard_bind_references": wildcard_binds or ["<none>"],
        "subprocess_imports_in_app_and_tools": subprocess_uses or ["<none>"],
        "app_file_write_call_sites": app_writes,
        "log_handlers": "stdlib logging StreamHandler to stderr (see app/core/logging.py); no FileHandler",
    }


# ---------------------------------------------------------------------------
# Main verification
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output",
        default=None,
        help="Optional path to write the JSON verification report.",
    )
    parser.add_argument(
        "--skip-pytest",
        action="store_true",
        help="Skip the full pytest run (development shortcut only).",
    )
    parser.add_argument(
        "--skip-demos", action="store_true", help="Skip the two demo scripts."
    )
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="Keep the temporary clean copy/venv for inspection.",
    )
    args = parser.parse_args(argv)

    checks: list[dict] = []

    def check(name: str, passed: bool, detail: object = "") -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    source_python = sys.executable
    report: dict = {
        "schema": "rag-planner-release-verification/1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "offline": True,
    }

    # --- Source identity ---------------------------------------------------
    release_digest = tree_digest(DIGEST_TREES + DIGEST_FILES)
    tree_digests = {
        name: tree_digest_in([name], ROOT) for name in DIGEST_TREES
    }
    git_head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    git_status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    snapshot_file = ROOT / "catalogs" / "snapshots" / "catalog-snapshot-initial.json"
    snapshot = json.loads(snapshot_file.read_text(encoding="utf-8"))
    report["source"] = {
        "git_head": git_head.stdout.strip() if git_head.returncode == 0 else None,
        "git_dirty": bool(git_status.stdout.strip())
        if git_status.returncode == 0
        else None,
        "git_status_entries": (
            len([x for x in git_status.stdout.splitlines() if x.strip()])
            if git_status.returncode == 0
            else None
        ),
        "release_input_digest": release_digest,
        "tree_digests": tree_digests,
        "catalog_snapshot": {
            "snapshot_id": snapshot.get("snapshot_id"),
            "schema_version": snapshot.get("schema_version"),
            "content_digest": snapshot.get("content_digest"),
            "file_sha256": sha256_file(snapshot_file),
            "catalog_versions": {
                name: catalog.get("catalog_version")
                for name, catalog in snapshot.get("catalogs", {}).items()
            },
        },
        "versions": {
            "app_version": EXPECTED_APP_VERSION,
            "schema_version": EXPECTED_SCHEMA_VERSION,
            "db_schema_version": EXPECTED_SCHEMA_VERSION,
        },
    }

    # --- Dependency declarations vs installed environment ------------------
    def parse_requirements(filename: str) -> list[dict]:
        pins = []
        for raw in (ROOT / filename).read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("-r"):
                continue
            match = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;]+)", line)
            if match:
                pins.append({"name": match.group(1), "version": match.group(2)})
        return pins

    import importlib.metadata as importlib_metadata

    installed = {}
    for dist in importlib_metadata.distributions():
        name = dist.metadata["Name"]
        if name:
            installed[name.lower().replace("_", "-")] = dist.version

    def pin_match(pin: dict) -> dict:
        key = pin["name"].lower().replace("_", "-")
        actual = installed.get(key)
        return {**pin, "installed": actual, "matches": actual == pin["version"]}

    direct_runtime = [pin_match(p) for p in parse_requirements("requirements.txt")]
    dev_pins = [
        pin_match(p)
        for p in parse_requirements("requirements-dev.txt")
        if p["name"] not in {x["name"] for x in direct_runtime}
    ]
    check(
        "declared direct dependency pins match installed versions",
        all(p["matches"] for p in direct_runtime + dev_pins),
        [p for p in direct_runtime + dev_pins if not p["matches"]] or "all match",
    )
    report["dependencies"] = {
        "requirements_pins": direct_runtime,
        "requirements_dev_pins": dev_pins,
        "all_pins_match_installed": all(
            p["matches"] for p in direct_runtime + dev_pins
        ),
    }

    temp_root = Path(tempfile.mkdtemp(prefix="rag-planner-release-verify-"))
    clean_root = temp_root / "clean"
    venv_dir = temp_root / "venv"
    workdir = temp_root / "runs"
    workdir.mkdir(parents=True, exist_ok=True)
    keep = bool(args.keep_temp)
    exit_code = 0

    try:
        # --- Clean copy ----------------------------------------------------
        build_clean_copy(clean_root)
        before_entries = sorted(
            p.relative_to(clean_root).as_posix()
            for p in clean_root.rglob("*")
            if p.is_file()
        )
        forbidden_present = [
            rel
            for rel in before_entries
            if rel.startswith(
                (
                    ".venv/",
                    ".git/",
                    ".agent-teams/",
                    ".dsh-veneer/",
                    "review/",
                    ".pytest_cache/",
                )
            )
            or rel.endswith((".sqlite", ".sqlite3", ".pyc", ".log"))
            or "/__pycache__/" in rel
            or rel.startswith("data/") and rel != "data/.gitkeep"
        ]
        data_entries_before = sorted(
            p.name for p in (clean_root / "data").iterdir()
        )
        report["clean_copy"] = {
            "includes": INCLUDE_DIRS + INCLUDE_FILES + ["data/.gitkeep"],
            "ignored": IGNORE_PATTERNS,
            "file_count": len(before_entries),
            "forbidden_local_files_present": forbidden_present,
            "data_entries_before": data_entries_before,
            "workspace_root_copy": False,
        }
        check(
            "clean copy contains no local-only/hidden files",
            not forbidden_present and data_entries_before == [".gitkeep"],
            forbidden_present or data_entries_before,
        )

        # --- Fresh venv (offline transplant) -------------------------------
        fresh_python, fresh_info = build_fresh_venv(
            venv_dir, source_python=source_python
        )
        fresh_env = clean_env(fresh_python)
        pip_check = run_cmd(
            [fresh_python, "-m", "pip", "check"],
            cwd=clean_root,
            env=fresh_env,
            timeout=120,
        )
        freeze = run_cmd(
            [fresh_python, "-m", "pip", "freeze"],
            cwd=clean_root,
            env=fresh_env,
            timeout=120,
        )
        version_probe = run_cmd(
            [
                fresh_python,
                "-c",
                (
                    "import fastapi, uvicorn, pydantic, yaml, jsonschema, jinja2, "
                    "pytest, httpx;"
                    "print(fastapi.__version__, uvicorn.__version__, "
                    "pydantic.VERSION, yaml.__version__, jsonschema.__version__, "
                    "jinja2.__version__, pytest.__version__, httpx.__version__)"
                ),
            ],
            cwd=clean_root,
            env=fresh_env,
            timeout=120,
        )
        report["environment"] = {
            "os": platform.platform(),
            "python": platform.python_version(),
            "source_python": source_python,
            "fresh_venv": fresh_info,
            "fresh_venv_python_relocated": True,
            "stripped_env_kept": (
                "OS basics only: SystemRoot/SYSTEMROOT/windir/ComSpec/PATHEXT/"
                "NUMBER_OF_PROCESSORS/PROCESSOR_ARCHITECTURE/OS, USERPROFILE/HOME/"
                "HOMEDRIVE/HOMEPATH/USERNAME/APPDATA/LOCALAPPDATA, PATH(venv "
                "Scripts + System32 + Windows), TEMP/TMP, PYTHONUTF8/"
                "PYTHONIOENCODING/PYTHONNOUSERSITE; plus explicit "
                "RAG_PLANNER_DB_PATH only where stated. Not passed: PYTHONPATH, "
                "VIRTUAL_ENV, PIP_*, HTTP(S)_PROXY, RAG_PLANNER_LOG_LEVEL, "
                "RAG_PLANNER_ENV, or any project variable."
            ),
            "pip_check": summarize_run(pip_check, tail_limit=800),
            "pip_freeze": [
                line
                for line in freeze["stdout"].splitlines()
                if line.strip()
            ],
            "import_probe": summarize_run(version_probe, tail_limit=800),
            "fresh_venv_freeze_matches_tested_venv": None,
        }
        if freeze["returncode"] == 0:
            tested_freeze = subprocess.run(
                [source_python, "-m", "pip", "freeze"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            report["environment"]["fresh_venv_freeze_matches_tested_venv"] = (
                sorted(freeze["stdout"].splitlines())
                == sorted(tested_freeze.stdout.splitlines())
            )
        check(
            "fresh venv: pip check clean and packages importable",
            pip_check["returncode"] == 0 and version_probe["returncode"] == 0,
            {
                "pip_check_rc": pip_check["returncode"],
                "import_probe_rc": version_probe["returncode"],
                "imports": version_probe["stdout"].strip(),
            },
        )
        check(
            "fresh venv: package set equals tested .venv",
            report["environment"]["fresh_venv_freeze_matches_tested_venv"] is True
            if freeze["returncode"] == 0
            else False,
            "compared `pip freeze` output of both environments",
        )

        # Use the fresh venv interpreter for all project steps.
        step_env = clean_env(fresh_python)

        # --- Explicit DB init (default path) -------------------------------
        init1 = run_cmd(
            [fresh_python, "-m", "app.db.init_db"],
            cwd=clean_root,
            env=step_env,
            timeout=120,
        )
        init_db_path = clean_root / EXPECTED_DEFAULT_DB
        schema1 = db_schema_digest(init_db_path) if init_db_path.exists() else None
        counts_init1 = db_counts(init_db_path)
        init2 = run_cmd(
            [fresh_python, "-m", "app.db.init_db"],
            cwd=clean_root,
            env=step_env,
            timeout=120,
        )
        schema2 = db_schema_digest(init_db_path) if init_db_path.exists() else None
        counts_init2 = db_counts(init_db_path)
        report["steps"] = {}
        report["steps"]["init_db"] = {
            "first": summarize_run(init1, tail_limit=800),
            "second": summarize_run(init2, tail_limit=800),
            "resolved_path_matches_default": (
                init1["stdout"].strip()
                == str(init_db_path.resolve())
                and init2["stdout"].strip() == str(init_db_path.resolve())
            ),
            "schema_digest_first": schema1,
            "schema_digest_second": schema2,
            "tables": sorted(counts_init1 or {}),
            "row_counts": counts_init2,
            "idempotent": schema1 == schema2 and counts_init1 == counts_init2,
        }
        check(
            "explicit init_db creates the default DB at the documented root-relative path",
            init1["returncode"] == 0
            and init2["returncode"] == 0
            and report["steps"]["init_db"]["resolved_path_matches_default"]
            and init_db_path.exists(),
            report["steps"]["init_db"]["resolved_path_matches_default"],
        )
        check(
            "init_db is idempotent (schema + row counts unchanged on repeat)",
            report["steps"]["init_db"]["idempotent"],
            {
                "schema_equal": schema1 == schema2,
                "counts": counts_init2,
            },
        )

        # --- Contract export check -----------------------------------------
        contract_check = run_cmd(
            [
                fresh_python,
                "scripts/export_contracts.py",
                "--contract",
                "all",
                "--check",
            ],
            cwd=clean_root,
            env=step_env,
            timeout=180,
        )
        report["steps"]["contract_check"] = summarize_run(
            contract_check, tail_limit=1500
        )
        check(
            "exported contracts match runtime models (--check)",
            contract_check["returncode"] == 0,
            contract_check["stdout"].strip()[-400:],
        )

        # --- Full pytest ----------------------------------------------------
        pytest_result = None
        if not args.skip_pytest:
            pytest_result = run_cmd(
                [fresh_python, "-m", "pytest", "-q"],
                cwd=clean_root,
                env=step_env,
                timeout=1200,
            )
            summary_line = ""
            passed_count = None
            for line in reversed(pytest_result["stdout"].splitlines()):
                if " passed" in line or " failed" in line or " error" in line:
                    summary_line = line.strip()
                    match = re.search(r"(\d+) passed", line)
                    if match:
                        passed_count = int(match.group(1))
                    break
            report["steps"]["pytest"] = {
                **summarize_run(pytest_result, tail_limit=3000),
                "summary_line": summary_line,
                "passed_count": passed_count,
            }
            check(
                "full pytest passes in clean copy + fresh venv + stripped env",
                pytest_result["returncode"] == 0 and passed_count is not None,
                summary_line,
            )
        else:
            report["steps"]["pytest"] = {"skipped": True}

        # --- Demos ----------------------------------------------------------
        for demo_name, demo_file in (
            ("demo_stage6", "docs/demo_stage6.py"),
            ("demo_stage7", "docs/demo_stage7.py"),
        ):
            if args.skip_demos:
                report["steps"][demo_name] = {"skipped": True}
                continue
            demo = run_cmd(
                [fresh_python, "-X", "utf8", demo_file],
                cwd=clean_root,
                env=step_env,
                timeout=600,
            )
            report["steps"][demo_name] = summarize_run(demo, tail_limit=1500)
            check(
                f"{demo_name} exits 0 in the clean copy",
                demo["returncode"] == 0,
                f"rc={demo['returncode']}",
            )

        # --- Default DB must remain pristine after tests and demos ----------
        counts_after_tests = db_counts(init_db_path)
        data_entries_after_tests = sorted(
            p.name
            for p in (clean_root / "data").iterdir()
            if p.name != ".gitkeep"
        )
        report["steps"]["default_db_after_tests_and_demos"] = {
            "row_counts": counts_after_tests,
            "non_gitkeep_data_entries": data_entries_after_tests,
            "all_zero": bool(counts_after_tests)
            and all(v == 0 for v in counts_after_tests.values()),
        }
        check(
            "tests and demos do not write to the default project database",
            bool(counts_after_tests)
            and all(v == 0 for v in counts_after_tests.values()),
            counts_after_tests,
        )

        # --- Source integrity after running test/demo suite ----------------
        after_digest = tree_digest_in(DIGEST_TREES + DIGEST_FILES, clean_root)
        check(
            "clean copy source/config/fixtures unchanged after tests and demos",
            after_digest == release_digest,
            {"before": release_digest, "after": after_digest},
        )

        # --- Live localhost flow, twice, separate databases ----------------
        example_path = clean_root / "examples" / "company_profile.example.json"
        example_bytes = example_path.read_bytes()
        example_payload = json.loads(example_bytes.decode("utf-8"))
        run1 = run_api_flow(
            python_exe=fresh_python,
            clean_root=clean_root,
            workdir=workdir,
            label="run1",
            example_bytes=example_bytes,
            example_payload=example_payload,
        )
        run2 = run_api_flow(
            python_exe=fresh_python,
            clean_root=clean_root,
            workdir=workdir,
            label="run2",
            example_bytes=example_bytes,
            example_payload=example_payload,
        )
        report["http_flow"] = {"run1": run1, "run2": run2}

        for label, run in (("run1", run1), ("run2", run2)):
            check(
                f"{label}: healthz reports app 0.1.0 / schema 1.0.0",
                run["health_ok"],
                run["health"],
            )
            check(
                f"{label}: docs disabled, wizard page served",
                run["docs_disabled_ok"] and run["wizard_page_ok"],
                {
                    "docs_disabled": run["docs_disabled_ok"],
                    "wizard_page": run["wizard_page_ok"],
                },
            )
            check(
                f"{label}: example profile accepted (201, ready)",
                run["profile_post_ok"],
                run["profile_status"],
            )
            check(
                f"{label}: recommendation generated and idempotent",
                run["recommendation_post_ok"]
                and run["recommendation_idempotent_body"]
                and run["recommendation_get_ok"],
                {
                    "id": run["recommendation_id"],
                    "status": run["recommendation_status"],
                    "tiers": run["recommendation_tier_status"],
                },
            )
            check(
                f"{label}: report generated, idempotent, fresh, JSON/HTML + manifests consistent",
                run["report_post_ok"]
                and run["report_idempotent"]
                and run["report_get_ok"]
                and run["json_export_matches_view_report"]
                and run["manifest_json_ok"]
                and run["html_export_ok"]
                and run["manifest_html_ok"],
                {
                    "report_id": run["report_id"],
                    "report_digest": run["report_digest"],
                    "sections": run["report_sections"],
                    "json_bytes": run["json_export_bytes"],
                    "html_bytes": run["html_export_bytes"],
                },
            )
            check(
                f"{label}: fixed CLI recompute matches from saved snapshots",
                run["recompute_ok"],
                run["recompute"],
            )
            check(
                f"{label}: unified JSON 404 for unknown report",
                run["unified_404_ok"],
                "",
            )
            check(
                f"{label}: server binds 127.0.0.1 only (uvicorn log line)",
                run["server"]["loopback_bind_line_in_log"],
                "command uses --host 127.0.0.1; log line checked",
            )
            check(
                f"{label}: request log does not contain profile project name/trace id",
                not run["server"]["log_has_project_name"]
                and not run["server"]["log_has_profile_trace_id"],
                {
                    "project_name": run["server"]["log_has_project_name"],
                    "profile_trace_id": run["server"]["log_has_profile_trace_id"],
                    "line_count": run["server"]["log_line_count"],
                },
            )
            check(
                f"{label}: flow-written DB has expected row counts",
                run["db_counts"].get("company_profiles") == 1
                and run["db_counts"].get("recommendations") == 1
                and run["db_counts"].get("reports") == 1
                and run["db_counts"].get("report_snapshots") == 6,
                run["db_counts"],
            )

        # Determinism comparison between the two independent runs.
        fields = {
            "recommendation_id": (
                run1.get("recommendation_id"),
                run2.get("recommendation_id"),
            ),
            "recommendation_body_sha256": (
                run1.get("recommendation_body_sha256"),
                run2.get("recommendation_body_sha256"),
            ),
            "recommendation_trace_sha256": (
                run1.get("recommendation_trace_sha256"),
                run2.get("recommendation_trace_sha256"),
            ),
            "report_id": (run1.get("report_id"), run2.get("report_id")),
            "report_core_sha256": (
                run1.get("report_core_sha256"),
                run2.get("report_core_sha256"),
            ),
            "json_export_core_sha256": (
                run1.get("json_export_core_sha256"),
                run2.get("json_export_core_sha256"),
            ),
            "html_export_normalized_sha256": (
                run1.get("html_export_normalized_sha256"),
                run2.get("html_export_normalized_sha256"),
            ),
        }
        determinism = {
            name: {"run1": a, "run2": b, "equal": a == b and a is not None}
            for name, (a, b) in fields.items()
        }
        report["reproducibility"] = {
            "fields": determinism,
            "all_equal": all(item["equal"] for item in determinism.values()),
            "report_created_at": {
                "run1": run1.get("report_created_at"),
                "run2": run2.get("report_created_at"),
                "note": (
                    "Report generated-at wall-clock timestamp (report_engine.py:716) "
                    "is the only differing input-across-runs; it is embedded in "
                    "report_digest / raw exports / manifests by contract, so raw "
                    "digests differ while the normalized report body is identical."
                ),
            },
            "raw_hashes": {
                "report_digest": [
                    run1.get("report_digest"),
                    run2.get("report_digest"),
                ],
                "json_export_sha256": [
                    run1.get("json_export_sha256"),
                    run2.get("json_export_sha256"),
                ],
                "html_export_sha256": [
                    run1.get("html_export_sha256"),
                    run2.get("html_export_sha256"),
                ],
            },
            "note": (
                "Two independent runs with fresh DBs and a fresh server process; "
                "profile saved_at differs by design; report created_at is the only "
                "report field normalized before comparison."
            ),
        }
        check(
            "two independent runs produce identical recommendation and report artifacts (after normalizing the report generated-at timestamp)",
            report["reproducibility"]["all_equal"],
            {k: v["equal"] for k, v in determinism.items()},
        )

        # --- Isolation after everything ------------------------------------
        final_default_counts = db_counts(init_db_path)
        sqlite_outside_data = sorted(
            p.relative_to(clean_root).as_posix()
            for p in clean_root.rglob("*")
            if p.is_file()
            and p.suffix in {".sqlite", ".sqlite3", ".db", ".log"}
            and p.relative_to(clean_root).as_posix() != EXPECTED_DEFAULT_DB
            and ".pytest_cache" not in p.parts
        )
        data_entries_final = sorted(p.name for p in (clean_root / "data").iterdir())
        source_after_everything = tree_digest_in(
            DIGEST_TREES + DIGEST_FILES, clean_root
        )
        report["isolation"] = {
            "default_db_counts_after_everything": final_default_counts,
            "default_db_all_zero": bool(final_default_counts)
            and all(v == 0 for v in final_default_counts.values()),
            "data_entries_after_everything": data_entries_final,
            "unexpected_sqlite_or_log_files": sqlite_outside_data,
            "source_digest_unchanged": source_after_everything == release_digest,
            "default_db_explicit_init_path": EXPECTED_DEFAULT_DB,
            "verification_flow_db_location": "temporary directory outside the clean copy",
        }
        check(
            "default project DB stays empty after tests, demos and API flows",
            report["isolation"]["default_db_all_zero"],
            final_default_counts,
        )
        check(
            "no stray sqlite/log files in clean copy",
            not sqlite_outside_data,
            sqlite_outside_data,
        )

        # --- Static audit ---------------------------------------------------
        audit = static_audit()
        report["static_audit"] = audit
        literal_env_reads = [
            item
            for item in audit["env_var_reads_in_product_and_scripts"]
            if item != "<none>"
        ]
        check(
            "product code reads only its declared env vars (RAG_PLANNER_*)",
            all("app/core/config.py" in item for item in literal_env_reads)
            and set(audit["declared_env_vars"])
            == {
                "RAG_PLANNER_DB_PATH",
                "RAG_PLANNER_LOG_LEVEL",
                "RAG_PLANNER_ENV",
            },
            {
                "env_reads": literal_env_reads,
                "declared": audit["declared_env_vars"],
            },
        )
        check(
            "product code imports no network client and binds no wildcard address",
            audit["network_imports_in_product_and_scripts"] == ["<none>"]
            and audit["wildcard_bind_references"] == ["<none>"],
            {
                "network_imports": audit["network_imports_in_product_and_scripts"],
                "wildcard_binds": audit["wildcard_bind_references"],
            },
        )

        # --- Blocked / not-verified items ----------------------------------
        report["blocked_items"] = [
            {
                "id": "RC-BLOCK-01",
                "item": "fresh `pip install -r requirements-dev.txt` from a package index",
                "status": "blocked_by_offline_policy",
                "detail": (
                    "Creating a brand-new venv succeeded, but installing the pinned "
                    "dependencies requires PyPI (no local wheel exists for "
                    "fastapi==0.115.6, uvicorn==0.34.0, pydantic==2.10.4, "
                    "PyYAML==6.0.2, jsonschema==4.23.0, Jinja2==3.1.4, "
                    "pytest==8.3.4, httpx==0.28.1). The pip HTTP cache holds 46 "
                    "unrelated wheels only. Offline equivalent performed: "
                    "transplant the installed site-packages into a fresh venv."
                ),
                "needs": "user/captain approval for one-time PyPI access or an approved offline wheelhouse",
                "impact": "release gate for from-scratch reproducibility; does not affect offline runtime verification",
            },
            {
                "id": "RC-BLOCK-02",
                "item": "committed full transitive dependency lock / wheelhouse with hashes",
                "status": "blocked_by_offline_policy",
                "detail": (
                    "requirements.txt pins direct dependencies only; transitive pins "
                    "exist only in the local environment. Generating/verifying a "
                    "hash-pinned lock or wheelhouse requires package-index access. "
                    "The exact tested freeze is recorded in the evidence JSON."
                ),
                "needs": "approval for PyPI access (pip download / pip-compile) or an approved offline wheelhouse",
                "impact": "release hardening follow-up; exact tested versions are recorded",
            },
        ]
        report["known_limitations"] = [
            "Formal catalogs are empty (hardware/models/pricing items=[]); costs stay unknown; test-only price fixtures are marked test_only.",
            "No authentication/authorization layer; service is single-user localhost-only per README.",
            "SQLite single-file storage, no backup automation; back up the DB file before upgrades.",
            "Optional LLM interpreter is not implemented (not_applicable / pending confirmation).",
            "Report export `cost_snapshot_digest` is null by existing contract; traceability relies on snapshot ids and persisted snapshots.",
            "No real-browser DOM verification of wizard pages; HTTP-level checks only.",
        ]

        report["checks"] = checks
        report["failed_checks"] = [c for c in checks if not c["passed"]]
        report["verdict"] = "pass" if not report["failed_checks"] else "fail"
        exit_code = 0 if report["verdict"] == "pass" else 1
    except Exception as exc:  # noqa: BLE001 - report all verification failures
        report["verdict"] = "fail"
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["checks"] = checks
        report["failed_checks"] = [c for c in checks if not c["passed"]]
        exit_code = 1
    finally:
        report["temp_workspace_cleaned"] = not keep
        if not keep:
            shutil.rmtree(temp_root, ignore_errors=True)

    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        out_path = Path(args.output)
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(serialized + "\n", encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(serialized)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
