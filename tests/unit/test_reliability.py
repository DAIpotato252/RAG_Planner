"""Stage-8 reliability and failure-injection regression tests.

Owner: reliability (task t4).  Every test here is offline and self-contained:
it uses the temporary SQLite database provided by ``conftest.py`` and never
touches the real ``data/`` directory, external services or real enterprise
data.  Faults are injected into the temporary database only (a path that is
not an openable SQLite file, SQLite triggers that abort a single INSERT) so
that no real data is harmed.

Coverage map (see ``docs/evidence/reliability.md``):

* an unavailable/corrupt database makes the fixed recompute CLI fail with an
  explicit JSON ``storage_error`` and exit code 2, never a bare traceback and
  never exit code 1 (which is reserved for a deterministic mismatch);
* an unavailable database makes every stateful API fail closed (HTTP 500,
  unified error shape, traceable via ``trace_id``/``X-Request-ID`` and the
  request/error logs) instead of returning partial or success responses;
* an injected write failure is atomic, leaves no orphan rows, does not alter
  previously committed immutable reports and is cleanly retryable;
* a missing recompute snapshot fails closed without mutating the stored
  report, while the immutable report record itself stays readable;
* a full profile -> recommendation -> report -> export -> recompute API flow
  opens no network socket;
* the application package imports no HTTP/LLM client and has no optional LLM
  explainer module (stage-8 fact, recorded as ``not_applicable`` pending
  product confirmation; verified statically and at runtime).
"""

from __future__ import annotations

import ast
import io
import json
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.cli.recompute import main as recompute_main
from app.core.logging import ERROR_LOGGER_NAME, configure_logging
from app.main import create_app
from app.services.case_loader import load_case_bundle

ROOT = Path(__file__).resolve().parents[2]
PROFILES_PATH = "/api/v1/company-profiles"
RECOMMENDATIONS_PATH = "/api/v1/recommendations"
REPORTS_PATH = "/api/v1/reports"
BENCHMARKS_PATH = "/api/v1/benchmarks"
ERROR_KEYS = {"code", "message", "details", "trace_id"}
CASE_LOW = "case_01_low_risk_low_load_low_budget"
CASE_NO_EGRESS = "case_02_no_egress_no_gpu"
CASE_GPU = "case_03_single_gpu_private"


def _payload(case_id: str) -> dict[str, Any]:
    return load_case_bundle(case_id).variants[0].input.model_dump(mode="json")


def _assert_unified_error(
    response, status_code: int, *, expected_code: str
) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == expected_code
    assert isinstance(error["message"], str) and error["message"]
    assert error["trace_id"]
    assert response.headers["x-request-id"] == error["trace_id"]
    return error


def _seed_report(
    client: TestClient, case_id: str = CASE_LOW
) -> tuple[dict[str, Any], str, str]:
    payload = _payload(case_id)
    created = client.post(PROFILES_PATH, json=payload)
    assert created.status_code == 201, created.text
    recommendation = client.post(
        RECOMMENDATIONS_PATH, json={"trace_id": payload["trace_id"]}
    )
    assert recommendation.status_code == 201, recommendation.text
    recommendation_id = recommendation.json()["id"]
    report = client.post(REPORTS_PATH, json={"trace_id": payload["trace_id"]})
    assert report.status_code == 201, report.text
    return payload, report.json()["report_id"], recommendation_id


def _row_counts(db_path: Path) -> dict[str, int]:
    connection = sqlite3.connect(db_path)
    try:
        return {
            table: int(
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            )
            for table in ("reports", "report_snapshots")
        }
    finally:
        connection.close()


def _run_recompute_cli(
    db_path: Path, report_id: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            "app.cli.recompute",
            "--report-id",
            report_id,
            "--db-path",
            str(db_path),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )


# --------------------------------------------------------------------------- #
# Recompute CLI: unavailable/corrupt database must not look like a mismatch
# --------------------------------------------------------------------------- #
def test_recompute_cli_unavailable_database_is_explicit_error(
    tmp_path: Path, capsys
) -> None:
    # A database path that is a directory cannot be opened by SQLite.  Before
    # the fix this raised an uncaught sqlite3.OperationalError, printed a
    # traceback and exited with 1 -- the same exit code as a real mismatch.
    db_dir = tmp_path / "db_is_directory"
    db_dir.mkdir()
    result = _run_recompute_cli(db_dir, "report_any")
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "Traceback" not in result.stderr
    error = json.loads(result.stderr)["error"]
    assert error == {
        "code": "storage_error",
        "message": "The database could not be read.",
        "report_id": "report_any",
    }
    # Error output stays generic and does not echo local filesystem paths.
    assert str(db_dir) not in result.stderr

    # In-process: a database path whose parent directory is missing.
    missing_parent = tmp_path / "missing_parent" / "db.sqlite3"
    assert (
        recompute_main(
            ["--report-id", "report_any", "--db-path", str(missing_parent)]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == "storage_error"
    assert "Traceback" not in captured.err

    # In-process: a corrupt, non-SQLite file must also be an explicit error.
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"this is not a sqlite database at all " * 8)
    assert (
        recompute_main(["--report-id", "report_any", "--db-path", str(corrupt)])
        == 2
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == "storage_error"
    assert "Traceback" not in captured.err


# --------------------------------------------------------------------------- #
# API: database unavailable -> fail closed and traceable
# --------------------------------------------------------------------------- #
def test_api_database_unavailable_fails_closed_and_is_traceable(
    tmp_settings, tmp_path: Path
) -> None:
    stream = io.StringIO()
    app = create_app(tmp_settings)
    configure_logging("INFO", stream=stream, force=True)

    with TestClient(app, raise_server_exceptions=False) as client:
        payload, report_id, recommendation_id = _seed_report(client)
        # Simulate an unavailable database after startup: SQLite cannot open a
        # directory as a database file.  No real data path is touched.
        client.app.state.db_path = tmp_path

        requests: list[tuple[str, str, dict[str, Any] | None]] = [
            ("GET", f"{RECOMMENDATIONS_PATH}/{recommendation_id}", None),
            ("GET", f"{RECOMMENDATIONS_PATH}/{recommendation_id}/trace", None),
            ("POST", RECOMMENDATIONS_PATH, {"trace_id": payload["trace_id"]}),
            ("POST", REPORTS_PATH, {"trace_id": payload["trace_id"]}),
            ("GET", f"{REPORTS_PATH}/{report_id}", None),
            ("GET", f"{REPORTS_PATH}/{report_id}/download?format=html", None),
            ("GET", f"{BENCHMARKS_PATH}/runs", None),
            ("POST", f"{BENCHMARKS_PATH}/reports/{report_id}/recompute", None),
        ]
        trace_ids: list[str] = []
        for index, (method, url, body) in enumerate(requests):
            trace_id = f"rel-db-down-{index}"
            kwargs: dict[str, Any] = {"headers": {"X-Request-ID": trace_id}}
            if body is not None:
                kwargs["json"] = body
            response = client.request(method, url, **kwargs)
            error = _assert_unified_error(
                response, 500, expected_code="internal_error"
            )
            assert error["trace_id"] == trace_id
            assert error["message"] == "Internal server error."
            assert error["details"] is None
            # The response never leaks local paths or raw exception text.
            assert "unable to open database file" not in response.text
            assert str(tmp_path) not in response.text
            trace_ids.append(trace_id)

        # /healthz is documented as static metadata and does not touch the
        # database; it must stay available as a liveness probe.
        health = client.get("/healthz", headers={"X-Request-ID": "rel-health"})
        assert health.status_code == 200

    logs = stream.getvalue()
    assert ERROR_LOGGER_NAME in logs
    for trace_id in trace_ids:
        matching = [
            line for line in logs.splitlines() if f"trace_id={trace_id}" in line
        ]
        assert any("status=500" in line for line in matching), matching
        assert any("unhandled_exception" in line for line in matching), matching


# --------------------------------------------------------------------------- #
# API: write failure -> atomic, keeps immutable history, clean retry
# --------------------------------------------------------------------------- #
def test_write_failure_is_atomic_and_retryable_without_orphans(
    tmp_settings,
) -> None:
    app = create_app(tmp_settings)
    db_path = tmp_settings.db_path

    with TestClient(app, raise_server_exceptions=False) as client:
        # A previously committed report must survive later failed writes.
        _, report_a, _ = _seed_report(client, CASE_LOW)
        counts_before = _row_counts(db_path)
        assert counts_before == {"reports": 1, "report_snapshots": 6}

        # Controlled fault injection: only the next INSERT into reports fails.
        with sqlite3.connect(db_path) as connection:
            connection.execute(
                "CREATE TRIGGER rel_fail_report_insert BEFORE INSERT ON reports "
                "BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END"
            )
            connection.commit()

        payload_b = _payload(CASE_NO_EGRESS)
        assert client.post(PROFILES_PATH, json=payload_b).status_code == 201
        failed = client.post(
            REPORTS_PATH,
            json={"trace_id": payload_b["trace_id"]},
            headers={"X-Request-ID": "rel-report-write-fail"},
        )
        error = _assert_unified_error(failed, 500, expected_code="internal_error")
        assert error["trace_id"] == "rel-report-write-fail"

        # No orphan rows: the single transaction rolled back completely.
        assert _row_counts(db_path) == counts_before
        with sqlite3.connect(db_path) as connection:
            assert (
                connection.execute(
                    "SELECT COUNT(*) FROM reports WHERE trace_id = ?",
                    (payload_b["trace_id"],),
                ).fetchone()[0]
                == 0
            )

        # Previously committed report is untouched and still recomputes.
        still = client.get(f"{REPORTS_PATH}/{report_a}")
        assert still.status_code == 200, still.text
        recomputed = client.post(f"{BENCHMARKS_PATH}/reports/{report_a}/recompute")
        assert recomputed.status_code == 200, recomputed.text
        assert recomputed.json()["status"] == "matched"

        # Removing the fault lets an explicit retry succeed exactly once; a
        # repeated POST stays idempotent and does not create conflicts/dupes.
        with sqlite3.connect(db_path) as connection:
            connection.execute("DROP TRIGGER rel_fail_report_insert")
            connection.commit()
        retried = client.post(
            REPORTS_PATH,
            json={"trace_id": payload_b["trace_id"]},
            headers={"X-Request-ID": "rel-report-retry"},
        )
        assert retried.status_code == 201, retried.text
        retried_id = retried.json()["report_id"]
        again = client.post(REPORTS_PATH, json={"trace_id": payload_b["trace_id"]})
        assert again.status_code == 201, again.text
        assert again.json()["report_id"] == retried_id
        assert _row_counts(db_path) == {
            "reports": counts_before["reports"] + 1,
            "report_snapshots": counts_before["report_snapshots"] + 6,
        }

        # Same atomicity guarantee for recommendation writes: a failed write is
        # not shown as a completed recommendation, and retry succeeds.
        with sqlite3.connect(db_path) as connection:
            connection.execute(
                "CREATE TRIGGER rel_fail_recommendation_insert BEFORE INSERT ON "
                "recommendations BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END"
            )
            connection.commit()
        payload_c = _payload(CASE_GPU)
        assert client.post(PROFILES_PATH, json=payload_c).status_code == 201
        with sqlite3.connect(db_path) as connection:
            rec_total_before = connection.execute(
                "SELECT COUNT(*) FROM recommendations WHERE trace_id = ?",
                (payload_c["trace_id"],),
            ).fetchone()[0]
        assert rec_total_before == 0
        failed_rec = client.post(
            RECOMMENDATIONS_PATH,
            json={"trace_id": payload_c["trace_id"]},
            headers={"X-Request-ID": "rel-rec-write-fail"},
        )
        error = _assert_unified_error(
            failed_rec, 500, expected_code="internal_error"
        )
        assert error["trace_id"] == "rel-rec-write-fail"
        with sqlite3.connect(db_path) as connection:
            assert (
                connection.execute(
                    "SELECT COUNT(*) FROM recommendations WHERE trace_id = ?",
                    (payload_c["trace_id"],),
                ).fetchone()[0]
                == 0
            )
            connection.execute("DROP TRIGGER rel_fail_recommendation_insert")
            connection.commit()
        retried_rec = client.post(
            RECOMMENDATIONS_PATH, json={"trace_id": payload_c["trace_id"]}
        )
        assert retried_rec.status_code == 201, retried_rec.text
        with sqlite3.connect(db_path) as connection:
            assert (
                connection.execute(
                    "SELECT COUNT(*) FROM recommendations WHERE trace_id = ?",
                    (payload_c["trace_id"],),
                ).fetchone()[0]
                == 1
            )


# --------------------------------------------------------------------------- #
# API: missing recompute snapshot fails closed, report record stays immutable
# --------------------------------------------------------------------------- #
def test_recompute_missing_snapshot_fails_closed_without_mutating_report(
    tmp_settings,
) -> None:
    app = create_app(tmp_settings)
    db_path = tmp_settings.db_path
    with TestClient(app, raise_server_exceptions=False) as client:
        _, report_id, _ = _seed_report(client)
        with sqlite3.connect(db_path) as connection:
            before = connection.execute(
                "SELECT report_json, report_digest, stale FROM reports "
                "WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            connection.execute(
                "DELETE FROM report_snapshots WHERE report_id = ? AND kind = 'input'",
                (report_id,),
            )
            connection.commit()

        response = client.post(
            f"{BENCHMARKS_PATH}/reports/{report_id}/recompute",
            headers={"X-Request-ID": "rel-recompute-missing"},
        )
        error = _assert_unified_error(
            response, 409, expected_code="benchmark_recompute_failed"
        )
        assert error["trace_id"] == "rel-recompute-missing"
        assert error["details"]["report_id"] == report_id

        # The failed recompute did not modify the stored immutable report.
        with sqlite3.connect(db_path) as connection:
            after = connection.execute(
                "SELECT report_json, report_digest, stale FROM reports "
                "WHERE report_id = ?",
                (report_id,),
            ).fetchone()
        assert after == before

        # The stored report itself remains readable as an immutable record,
        # while deterministic verification fails closed with 409 above.
        still = client.get(f"{REPORTS_PATH}/{report_id}")
        assert still.status_code == 200, still.text


# --------------------------------------------------------------------------- #
# Offline boundary: full API flow opens no network socket
# --------------------------------------------------------------------------- #
def test_full_api_flow_opens_no_network_socket(
    tmp_settings, monkeypatch
) -> None:
    app = create_app(tmp_settings)

    def blocked(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("network access is not allowed in offline flows")

    original_socket = socket.socket

    class GuardedSocket(original_socket):
        """Refuse outbound connections without breaking local socketpairs."""

        def connect(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("network access is not allowed in offline flows")

        def connect_ex(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("network access is not allowed in offline flows")

    with TestClient(app) as client:
        # Guard outbound connections after the TestClient event loop exists
        # (on Windows the asyncio loop and anyio portal use local socketpairs
        # and worker-thread wakeups that must keep working).
        monkeypatch.setattr(socket, "socket", GuardedSocket)
        monkeypatch.setattr(socket, "create_connection", blocked)
        monkeypatch.setattr(socket, "getaddrinfo", blocked)

        payload = _payload(CASE_LOW)
        created = client.post(PROFILES_PATH, json=payload)
        assert created.status_code == 201, created.text
        recommendation = client.post(
            RECOMMENDATIONS_PATH, json={"trace_id": payload["trace_id"]}
        )
        assert recommendation.status_code == 201, recommendation.text
        report = client.post(REPORTS_PATH, json={"trace_id": payload["trace_id"]})
        assert report.status_code == 201, report.text
        report_id = report.json()["report_id"]

        html = client.get(f"{REPORTS_PATH}/{report_id}/download?format=html")
        assert html.status_code == 200, html.text
        recomputed = client.post(
            f"{BENCHMARKS_PATH}/reports/{report_id}/recompute"
        )
        assert recomputed.status_code == 200, recomputed.text
        assert recomputed.json()["status"] == "matched"


# --------------------------------------------------------------------------- #
# Stage-8 fact: no optional LLM explainer / hidden network client in app code
# --------------------------------------------------------------------------- #
_FORBIDDEN_IMPORT_ROOTS = {
    "socket",
    "requests",
    "httpx",
    "openai",
    "anthropic",
    "aiohttp",
    "urllib",
    "http",
    "ssl",
    "ftplib",
    "smtplib",
    "urllib3",
}


def test_application_package_has_no_llm_or_network_client_imports() -> None:
    """The optional LLM explainer is not implemented in the current code.

    The stage-8 reliability audit records this as ``not_applicable`` pending
    product confirmation.  This static guard proves the application package
    imports no HTTP/LLM client and contains no ``llm``/``explainer`` module, so
    no hidden explainer call can occur from the existing closed loop.
    """
    imported: list[tuple[str, str]] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                roots = [(node.module or "").split(".")[0]]
            else:
                continue
            for root in roots:
                if root in _FORBIDDEN_IMPORT_ROOTS:
                    imported.append((str(path.relative_to(ROOT)), root))
    assert imported == [], imported
    llm_modules = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "app").rglob("*.py")
        if any(token in path.stem.lower() for token in ("llm", "explainer"))
    ]
    assert llm_modules == [], llm_modules
