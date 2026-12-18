"""Regression tests: report_store must fail closed on ``wizard_snapshots`` reads.

Before this fix ``_load_saved_workload`` returned ``None`` and
``_lineage_for_connection`` fell back to ``trace:<trace_id>`` on *any* exception,
so a database read failure silently produced a report from a recomputed
workload with the saved draft lineage lost.  The new behaviour: only a missing
row (the query succeeds and returns nothing) keeps the legacy fallback; storage
or unexpected errors propagate to the API/CLI error handling.
"""

from __future__ import annotations

import io
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.logging import configure_logging
from app.main import create_app
from app.services import report_store
from app.services.case_loader import load_case_bundle
from app.services.catalog_loader import build_catalog_snapshot
from app.services.profile_store import save_company_profile
from app.services.report_store import generate_and_save_report
from app.services.workload_profiling import profile_company_profile

ROOT = Path(__file__).resolve().parents[2]
STAGE6_TEST_ONLY_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
PROFILES_PATH = "/api/v1/company-profiles"
REPORTS_PATH = "/api/v1/reports"
ERROR_KEYS = {"code", "message", "details", "trace_id"}
CASE = "case_01_low_risk_low_load_low_budget"
DRAFT_ID = "draft_t5_failclosed"


def _profile():
    bundle = load_case_bundle(CASE)
    return next(v.input for v in bundle.variants if v.variant_id == "default")


def _snapshot(profile):
    return build_catalog_snapshot(
        STAGE6_TEST_ONLY_ROOT,
        snapshot_id="stage6-test-snapshot",
        created_at="2026-12-16T00:00:00Z",
        trace_id=profile.trace_id,
    )


def _new_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "reports.sqlite"
    from app.db.init_db import init_db

    init_db(db_path)
    return db_path


def _register_draft_snapshot(db_path: Path, profile) -> None:
    """Insert the minimal draft/snapshot rows so the saved lineage is a draft."""
    connection = sqlite3.connect(db_path)
    try:
        now = "2026-12-16T00:00:00Z"
        connection.execute(
            "INSERT OR IGNORE INTO wizard_drafts (draft_id, title, status, revision, "
            "current_step, draft_data_json, latest_snapshot_trace_id, "
            "latest_recommendation_id, submitted_revision, created_at, updated_at) "
            "VALUES (?, 'report-store-failclosed', 'submitted', 1, 8, '{}', NULL, "
            "NULL, 1, ?, ?)",
            (DRAFT_ID, now, now),
        )
        connection.execute(
            "INSERT INTO wizard_snapshots (trace_id, draft_id, draft_revision, "
            "draft_content_digest, input_snapshot_id, workload_profile_json, "
            "formula_registry_version, recommendation_id, stale, stale_reason, created_at) "
            "VALUES (?, ?, 1, ?, ?, ?, ?, NULL, 0, NULL, ?)",
            (
                profile.trace_id,
                DRAFT_ID,
                "sha256:" + "0" * 64,
                "profile_" + "a" * 32,
                profile_company_profile(profile).model_dump_json(),
                "stage6_formulas@1.0.0",
                now,
            ),
        )
        connection.execute(
            "UPDATE wizard_drafts SET latest_snapshot_trace_id = ? WHERE draft_id = ?",
            (profile.trace_id, DRAFT_ID),
        )
    finally:
        connection.commit()
        connection.close()


def _rename_table(db_path: Path, old: str, new: str) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(f"ALTER TABLE {old} RENAME TO {new}")
    finally:
        connection.commit()
        connection.close()


def _report_row_counts(db_path: Path) -> dict[str, int]:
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


def _report_lineage(db_path: Path, report_id: str) -> tuple[str, str | None]:
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT input_lineage, draft_id FROM reports WHERE report_id = ?",
            (report_id,),
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    return row[0], row[1]


# --------------------------------------------------------------------------- #
# Unit: storage failure while reading wizard_snapshots must propagate
# --------------------------------------------------------------------------- #
def test_generate_report_propagates_wizard_snapshot_read_failure(
    tmp_path: Path,
) -> None:
    db_path = _new_db(tmp_path)
    profile = _profile()
    save_company_profile(db_path, profile)
    # The profile row is readable; only wizard_snapshots becomes unreadable.
    _rename_table(db_path, "wizard_snapshots", "wizard_snapshots_offline")
    before = _report_row_counts(db_path)

    with pytest.raises(sqlite3.Error) as excinfo:
        generate_and_save_report(
            db_path, profile.trace_id, engine_catalog_snapshot=_snapshot(profile)
        )
    assert "wizard_snapshots" in str(excinfo.value)
    # No partial report/snapshot rows are written on the failed generation.
    assert _report_row_counts(db_path) == before == {
        "reports": 0,
        "report_snapshots": 0,
    }


def test_missing_wizard_snapshot_row_keeps_trace_lineage_fallback(
    tmp_path: Path,
) -> None:
    db_path = _new_db(tmp_path)
    profile = _profile()
    save_company_profile(db_path, profile)

    # The query succeeds and returns no row: legacy None / trace: semantics stay.
    record = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=_snapshot(profile)
    )
    assert record["freshness"]["stale"] is False
    assert _report_lineage(db_path, record["report_id"]) == (
        f"trace:{profile.trace_id}",
        None,
    )


def test_lineage_read_failure_propagates_instead_of_silent_trace_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _new_db(tmp_path)
    profile = _profile()
    save_company_profile(db_path, profile)
    _register_draft_snapshot(db_path, profile)
    before = _report_row_counts(db_path)

    real_open = report_store.open_connection

    class _FailDraftLineageConnection:
        """Allow every query except the one resolving draft lineage."""

        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def execute(self, sql: str, parameters: Any = ()):
            if "SELECT draft_id FROM wizard_snapshots" in sql:
                raise sqlite3.OperationalError(
                    "simulated wizard_snapshots read failure"
                )
            return self._inner.execute(sql, parameters)

    @contextmanager
    def failing_open(db_path: str | Path) -> Iterator[_FailDraftLineageConnection]:
        with real_open(db_path) as connection:
            yield _FailDraftLineageConnection(connection)

    monkeypatch.setattr(report_store, "open_connection", failing_open)

    # Before the fix this returned a report saved with the wrong
    # ``trace:<trace_id>`` lineage instead of ``draft:<draft_id>``.
    with pytest.raises(sqlite3.OperationalError, match="simulated wizard_snapshots"):
        generate_and_save_report(
            db_path, profile.trace_id, engine_catalog_snapshot=_snapshot(profile)
        )
    assert _report_row_counts(db_path) == before == {
        "reports": 0,
        "report_snapshots": 0,
    }

    # Normal path: the exact same draft snapshot yields the draft lineage.
    monkeypatch.undo()
    record = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=_snapshot(profile)
    )
    assert _report_lineage(db_path, record["report_id"]) == (
        f"draft:{DRAFT_ID}",
        DRAFT_ID,
    )


# --------------------------------------------------------------------------- #
# API: unified error + trace_id, no partial rows, clean retry after recovery
# --------------------------------------------------------------------------- #
def test_report_api_fails_closed_when_wizard_snapshot_read_fails(
    tmp_settings, tmp_path: Path
) -> None:
    stream = io.StringIO()
    app = create_app(tmp_settings)
    configure_logging("INFO", stream=stream, force=True)
    db_path = Path(tmp_settings.db_path)
    profile = _profile()
    payload = profile.model_dump(mode="json")

    with TestClient(app, raise_server_exceptions=False) as client:
        created = client.post(PROFILES_PATH, json=payload)
        assert created.status_code == 201, created.text
        _rename_table(db_path, "wizard_snapshots", "wizard_snapshots_offline")
        before = _report_row_counts(db_path)
        trace_id = "rel-wizard-read-fail"

        response = client.post(
            REPORTS_PATH,
            json={"trace_id": payload["trace_id"]},
            headers={"X-Request-ID": trace_id},
        )

        assert response.status_code == 500, response.text
        body = response.json()
        assert set(body) == {"error"}
        error = body["error"]
        assert set(error) == ERROR_KEYS
        assert error["code"] == "internal_error"
        assert error["trace_id"] == trace_id
        assert response.headers["x-request-id"] == trace_id
        assert error["message"] == "Internal server error."
        assert error["details"] is None
        assert str(tmp_path) not in response.text
        assert "wizard_snapshots" not in response.text
        # The failed request neither succeeds silently nor leaves partial rows.
        assert _report_row_counts(db_path) == before == {
            "reports": 0,
            "report_snapshots": 0,
        }

        # After the storage failure is repaired the same request succeeds and
        # writes exactly one report with its six snapshots.
        _rename_table(db_path, "wizard_snapshots_offline", "wizard_snapshots")
        retry = client.post(
            REPORTS_PATH,
            json={"trace_id": payload["trace_id"]},
            headers={"X-Request-ID": "rel-wizard-read-retry"},
        )
        assert retry.status_code == 201, retry.text
        assert _report_row_counts(db_path) == {
            "reports": 1,
            "report_snapshots": 6,
        }

    matching = [
        line
        for line in stream.getvalue().splitlines()
        if f"trace_id={trace_id}" in line
    ]
    assert any("status=500" in line for line in matching), matching


def test_report_api_traceable_failure_when_lineage_read_fails(
    tmp_settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lineage-only read failure also surfaces as a traceable 500."""
    stream = io.StringIO()
    app = create_app(tmp_settings)
    configure_logging("INFO", stream=stream, force=True)
    db_path = Path(tmp_settings.db_path)
    profile = _profile()
    payload = profile.model_dump(mode="json")

    with TestClient(app, raise_server_exceptions=False) as client:
        created = client.post(PROFILES_PATH, json=payload)
        assert created.status_code == 201, created.text

    # Seed the draft snapshot outside the TestClient lifespan so the saved
    # lineage would normally be ``draft:<draft_id>``.
    _register_draft_snapshot(db_path, profile)
    real_open = report_store.open_connection

    class _FailDraftLineageConnection:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def execute(self, sql: str, parameters: Any = ()):
            if "SELECT draft_id FROM wizard_snapshots" in sql:
                raise sqlite3.OperationalError(
                    "simulated wizard_snapshots read failure"
                )
            return self._inner.execute(sql, parameters)

    @contextmanager
    def failing_open(db_path: str | Path) -> Iterator[_FailDraftLineageConnection]:
        with real_open(db_path) as connection:
            yield _FailDraftLineageConnection(connection)

    monkeypatch.setattr(report_store, "open_connection", failing_open)
    trace_id = "rel-wizard-lineage-fail"
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            REPORTS_PATH,
            json={"trace_id": payload["trace_id"]},
            headers={"X-Request-ID": trace_id},
        )
        assert response.status_code == 500, response.text
        error = response.json()["error"]
        assert set(error) == ERROR_KEYS
        assert error["code"] == "internal_error"
        assert error["trace_id"] == trace_id
        assert response.headers["x-request-id"] == trace_id
        assert _report_row_counts(db_path) == {
            "reports": 0,
            "report_snapshots": 0,
        }
        # An existing report row (if any) is untouched: none can be created with
        # the silently downgraded trace lineage.
        monkeypatch.undo()
        retry = client.post(
            REPORTS_PATH,
            json={"trace_id": payload["trace_id"]},
            headers={"X-Request-ID": "rel-wizard-lineage-retry"},
        )
        assert retry.status_code == 201, retry.text
        report_id = retry.json()["report_id"]
        assert _report_lineage(db_path, report_id) == (
            f"draft:{DRAFT_ID}",
            DRAFT_ID,
        )

    matching = [
        line
        for line in stream.getvalue().splitlines()
        if f"trace_id={trace_id}" in line
    ]
    assert any("status=500" in line for line in matching), matching


# --------------------------------------------------------------------------- #
# Freshness/staleness reads must also fail closed (t12)
# --------------------------------------------------------------------------- #
def _execute_sql(db_path: Path, sql: str, parameters: tuple = ()) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(sql, parameters)
    finally:
        connection.commit()
        connection.close()


def _stored_staleness(db_path: Path, report_id: str) -> tuple:
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT stale, stale_reason, stale_at FROM reports WHERE report_id = ?",
            (report_id,),
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    return row[0], row[1], row[2]


@pytest.mark.parametrize(
    ("table", "marker"),
    [
        ("wizard_snapshots", "wizard_snapshots"),
        ("wizard_drafts", "wizard_drafts"),
    ],
)
def test_report_freshness_propagates_wizard_table_read_failure(
    tmp_path: Path, table: str, marker: str
) -> None:
    """Reading a report view must not hide wizard-table read errors as fresh."""
    db_path = _new_db(tmp_path)
    profile = _profile()
    save_company_profile(db_path, profile)
    _register_draft_snapshot(db_path, profile)
    record = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=_snapshot(profile)
    )
    report_id = record["report_id"]
    assert record["freshness"]["stale"] is False
    assert record["freshness"]["current_input_trace_id"] == profile.trace_id

    _rename_table(db_path, table, f"{table}_offline")

    # Before the fix both calls swallowed the OperationalError and returned
    # the report as fresh (current_input_trace_id=None).
    with pytest.raises(sqlite3.OperationalError, match=marker):
        report_store.get_report_record(db_path, report_id)
    with pytest.raises(sqlite3.OperationalError, match=marker):
        report_store.list_reports(db_path, include_stale=False)
    assert _stored_staleness(db_path, report_id) == (0, None, None)

    _rename_table(db_path, f"{table}_offline", table)
    restored = report_store.get_report_record(db_path, report_id)
    assert restored is not None
    assert restored["freshness"]["stale"] is False
    assert restored["freshness"]["stale_reason"] is None
    assert restored["freshness"]["current_input_trace_id"] == profile.trace_id
    assert [item["report_id"] for item in report_store.list_reports(db_path)] == [
        report_id
    ]


def test_report_api_freshness_read_failure_returns_traceable_500(
    tmp_settings, tmp_path: Path
) -> None:
    """List/read/download/manifest return a unified traceable 500, not fresh."""
    stream = io.StringIO()
    app = create_app(tmp_settings)
    configure_logging("INFO", stream=stream, force=True)
    db_path = Path(tmp_settings.db_path)
    profile = _profile()
    payload = profile.model_dump(mode="json")

    with TestClient(app, raise_server_exceptions=False) as client:
        created = client.post(PROFILES_PATH, json=payload)
        assert created.status_code == 201, created.text
        _register_draft_snapshot(db_path, profile)
        seed = client.post(
            REPORTS_PATH,
            json={"trace_id": payload["trace_id"]},
            headers={"X-Request-ID": "rel-freshness-seed"},
        )
        assert seed.status_code == 201, seed.text
        report_id = seed.json()["report_id"]
        assert seed.json()["freshness"]["stale"] is False
        assert _report_lineage(db_path, report_id) == (f"draft:{DRAFT_ID}", DRAFT_ID)

        _rename_table(db_path, "wizard_snapshots", "wizard_snapshots_offline")
        endpoints = [
            ("list", REPORTS_PATH),
            ("list-include-stale", f"{REPORTS_PATH}?include_stale=true"),
            ("read", f"{REPORTS_PATH}/{report_id}"),
            ("download", f"{REPORTS_PATH}/{report_id}/download?format=json"),
            ("manifest", f"{REPORTS_PATH}/{report_id}/manifest?format=json"),
        ]
        trace_ids: list[str] = []
        for name, path in endpoints:
            trace_id = f"rel-freshness-{name}"
            trace_ids.append(trace_id)
            response = client.get(path, headers={"X-Request-ID": trace_id})
            # Before the fix these were 200 responses carrying the report as
            # fresh (stale=false) despite the unreadable wizard_snapshots table.
            assert response.status_code == 500, (name, response.text)
            body = response.json()
            assert set(body) == {"error"}, name
            error = body["error"]
            assert set(error) == ERROR_KEYS, name
            assert error["code"] == "internal_error", name
            assert error["trace_id"] == trace_id, name
            assert response.headers["x-request-id"] == trace_id, name
            assert error["message"] == "Internal server error.", name
            assert error["details"] is None, name
            assert report_id not in response.text, name
            assert str(tmp_path) not in response.text, name
            assert "wizard_snapshots" not in response.text, name

        # The failed reads must not mutate the stored report freshness row.
        assert _stored_staleness(db_path, report_id) == (0, None, None)

        _rename_table(db_path, "wizard_snapshots_offline", "wizard_snapshots")
        listed = client.get(
            REPORTS_PATH, headers={"X-Request-ID": "rel-freshness-list-recovered"}
        )
        assert listed.status_code == 200, listed.text
        items = listed.json()["reports"]
        assert [item["report_id"] for item in items] == [report_id]
        assert items[0]["freshness"]["stale"] is False
        assert items[0]["freshness"]["current_input_trace_id"] == profile.trace_id
        read = client.get(
            f"{REPORTS_PATH}/{report_id}",
            headers={"X-Request-ID": "rel-freshness-read-recovered"},
        )
        assert read.status_code == 200, read.text
        assert read.json()["freshness"]["stale"] is False
        download = client.get(
            f"{REPORTS_PATH}/{report_id}/download?format=json",
            headers={"X-Request-ID": "rel-freshness-download-recovered"},
        )
        assert download.status_code == 200, download.text
        assert download.headers["x-report-stale"] == "false"
        assert download.headers["x-report-freshness"] == "fresh"
        manifest = client.get(
            f"{REPORTS_PATH}/{report_id}/manifest?format=json",
            headers={"X-Request-ID": "rel-freshness-manifest-recovered"},
        )
        assert manifest.status_code == 200, manifest.text
        assert manifest.headers["x-report-freshness"] == "fresh"

    log_lines = stream.getvalue().splitlines()
    for trace_id in trace_ids:
        matching = [line for line in log_lines if f"trace_id={trace_id}" in line]
        assert any("status=500" in line for line in matching), (trace_id, matching)


def test_missing_wizard_rows_keep_freshness_fallback_semantics(
    tmp_path: Path,
) -> None:
    """A successful query with no row keeps the legacy freshness fallbacks."""
    db_path = _new_db(tmp_path)
    profile = _profile()
    save_company_profile(db_path, profile)
    _register_draft_snapshot(db_path, profile)
    record = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=_snapshot(profile)
    )
    report_id = record["report_id"]

    # 1) Snapshot row is gone; the draft pointer still names the report input.
    _execute_sql(
        db_path, "DELETE FROM wizard_snapshots WHERE draft_id = ?", (DRAFT_ID,)
    )
    fallback_draft = report_store.get_report_record(db_path, report_id)
    assert fallback_draft is not None
    assert fallback_draft["freshness"]["stale"] is False
    assert fallback_draft["freshness"]["stale_reason"] is None
    assert fallback_draft["freshness"]["is_latest_for_input"] is True
    assert fallback_draft["freshness"]["current_input_trace_id"] == profile.trace_id

    # 2) Neither a snapshot row nor a draft pointer: legacy None fallback.
    _execute_sql(
        db_path,
        "UPDATE wizard_drafts SET latest_snapshot_trace_id = NULL WHERE draft_id = ?",
        (DRAFT_ID,),
    )
    fallback_none = report_store.get_report_record(db_path, report_id)
    assert fallback_none is not None
    assert fallback_none["freshness"]["stale"] is False
    assert fallback_none["freshness"]["current_input_trace_id"] is None

    # 3) A newer draft pointer (no snapshot row) still marks the report stale.
    _execute_sql(
        db_path,
        "UPDATE wizard_drafts SET latest_snapshot_trace_id = ? WHERE draft_id = ?",
        ("trace_newer_snapshot", DRAFT_ID),
    )
    newer = report_store.get_report_record(db_path, report_id)
    assert newer is not None
    assert newer["freshness"]["stale"] is True
    assert newer["freshness"]["stale_reason"] == "newer_input_snapshot_available"
    assert newer["freshness"]["current_input_trace_id"] == "trace_newer_snapshot"
    assert newer["freshness"]["is_latest_for_input"] is False

    # 4) Already-stale report with no snapshot row: current_input_trace_id
    #    stays None while the persisted stale reason is preserved.
    stale_again = report_store.get_report_record(db_path, report_id)
    assert stale_again is not None
    assert stale_again["freshness"]["stale"] is True
    assert stale_again["freshness"]["stale_reason"] == "newer_input_snapshot_available"
    assert stale_again["freshness"]["current_input_trace_id"] is None
