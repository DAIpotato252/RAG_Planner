"""Unit tests for report persistence, snapshots and staleness."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.db.init_db import init_db
from app.schemas.report import Report
from app.services.case_loader import load_case_bundle
from app.services.catalog_loader import build_catalog_snapshot
from app.services.profile_store import save_company_profile
from app.services.report_export import report_digest
from app.services.report_store import (
    ReportNotFoundError,
    ReportSnapshotMissingError,
    ReportStoreError,
    generate_and_save_report,
    get_report,
    get_report_record,
    list_reports,
    load_report_context,
    load_report_snapshots,
    mark_report_stale,
)
from app.services.recommendation_store import ProfileBlockedError, ProfileNotFoundError
from app.services.workload_profiling import profile_company_profile

ROOT = Path(__file__).resolve().parents[2]
STAGE6_TEST_ONLY_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
CREATED_AT = datetime(2026, 12, 16, 1, 2, 3, tzinfo=timezone.utc)


def _profile(case_id: str = "case_01_low_risk_low_load_low_budget", variant: str = "default"):
    bundle = load_case_bundle(case_id)
    return next(v.input for v in bundle.variants if v.variant_id == variant)


def _snapshot(profile, snapshot_id: str = "stage6-test-snapshot"):
    return build_catalog_snapshot(
        STAGE6_TEST_ONLY_ROOT,
        snapshot_id=snapshot_id,
        created_at="2026-12-16T00:00:00Z",
        trace_id=profile.trace_id,
    )


def _register_draft_snapshot(
    db_path: Path,
    profile,
    *,
    draft_id: str = "draft_t5_store",
    revision: int = 1,
    set_latest: bool = True,
) -> None:
    """Insert the minimal wizard draft/snapshot rows that define input lineage."""
    connection = sqlite3.connect(db_path)
    try:
        now = "2026-12-16T00:00:00Z"
        connection.execute(
            "INSERT OR IGNORE INTO wizard_drafts (draft_id, title, status, revision, "
            "current_step, draft_data_json, latest_snapshot_trace_id, "
            "latest_recommendation_id, submitted_revision, created_at, updated_at) "
            "VALUES (?, 'report-store-test', 'submitted', ?, 8, '{}', NULL, NULL, ?, ?, ?)",
            (draft_id, revision, revision, now, now),
        )
        snapshot_id = "profile_" + "a" * 32
        connection.execute(
            "INSERT INTO wizard_snapshots (trace_id, draft_id, draft_revision, "
            "draft_content_digest, input_snapshot_id, workload_profile_json, "
            "formula_registry_version, recommendation_id, stale, stale_reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 0, NULL, ?)",
            (
                profile.trace_id,
                draft_id,
                revision,
                "sha256:" + "0" * 64,
                snapshot_id,
                profile_company_profile(profile).model_dump_json(),
                "stage6_formulas@1.0.0",
                now,
            ),
        )
        if set_latest:
            connection.execute(
                "UPDATE wizard_drafts SET latest_snapshot_trace_id = ?, revision = ? "
                "WHERE draft_id = ?",
                (profile.trace_id, revision, draft_id),
            )
    finally:
        connection.commit()
        connection.close()


def _new_input(profile, trace_id: str, name: str = "更新后的输入"):
    return profile.model_copy(
        update={
            "trace_id": trace_id,
            "project": profile.project.model_copy(update={"project_name": name}),
        }
    )


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "reports.sqlite"
    init_db(path)
    return path


def test_generate_persists_report_with_six_snapshots(db_path: Path) -> None:
    profile = _profile()
    save_company_profile(db_path, profile)
    record = generate_and_save_report(
        db_path,
        profile.trace_id,
        engine_catalog_snapshot=_snapshot(profile),
        created_at=CREATED_AT,
    )
    report = Report.model_validate(record["report"])
    assert record["freshness"]["stale"] is False
    assert record["freshness"]["is_latest_for_input"] is True
    assert get_report(db_path, report.id) == record["report"]

    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute("SELECT * FROM reports").fetchall()
        assert len(rows) == 1
        row = rows[0]
        assert row["report_id"] == report.id
        assert row["recommendation_id"] == report.recommendation_id
        assert row["trace_id"] == profile.trace_id
        assert row["report_digest"] == report_digest(report)
        assert row["stale"] == 0
        assert json.loads(row["report_json"]) == record["report"]
        assert json.loads(row["recommendation_json"])["id"] == report.recommendation_id
        assert json.loads(row["trace_json"])["trace_id"] == profile.trace_id
        snap_rows = connection.execute(
            "SELECT kind, snapshot_id FROM report_snapshots ORDER BY kind"
        ).fetchall()
        assert [r["kind"] for r in snap_rows] == [
            "calculation",
            "catalog",
            "formula",
            "input",
            "price",
            "rule",
        ]
    finally:
        connection.close()

    snapshots = load_report_snapshots(db_path, report.id)
    assert snapshots["input"]["snapshot_id"] == report.input_snapshot.snapshot_id
    assert snapshots["rule"]["snapshot_id"] == report.rule_snapshot.snapshot_id
    assert snapshots["catalog"]["snapshot_id"] == report.catalog_snapshot.snapshot_id
    assert (
        snapshots["calculation"]["snapshot_id"]
        == report.calculation_snapshot.snapshot_id
    )
    assert snapshots["catalog"]["snapshot"]["content"] == report.catalog_snapshot.content
    assert (
        snapshots["price"]["snapshot"]["catalog_snapshot"]["snapshot_id"]
        == "stage6-test-snapshot"
    )
    assert snapshots["price"]["snapshot"]["present"] is True
    assert snapshots["formula"]["snapshot"]["formula_versions"] == [
        {"formula_id": ref.formula_id, "formula_version": ref.formula_version}
        for ref in report.version_stamp.formula_versions
    ]
    assert snapshots["formula"]["snapshot"]["present"] is True
    context = load_report_context(db_path, report.id)
    assert context["profile"].trace_id == profile.trace_id
    assert context["engine_catalog_snapshot"].snapshot_id == "stage6-test-snapshot"
    assert context["report"].id == report.id


def test_generate_is_idempotent_for_same_input(db_path: Path) -> None:
    profile = _profile()
    save_company_profile(db_path, profile)
    snapshot = _snapshot(profile)
    first = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=snapshot
    )
    second = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=snapshot
    )
    assert first["report_id"] == second["report_id"]
    assert first["created_at"] == second["created_at"]
    assert first["saved_at"] == second["saved_at"]
    assert len(list_reports(db_path)) == 1
    connection = sqlite3.connect(db_path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1
        assert (
            connection.execute("SELECT COUNT(*) FROM report_snapshots").fetchone()[0]
            == 6
        )
    finally:
        connection.close()


def test_new_input_marks_old_report_stale_but_keeps_it_readable(db_path: Path) -> None:
    old_profile = _profile()
    save_company_profile(db_path, old_profile)
    _register_draft_snapshot(db_path, old_profile, revision=1)
    old_record = generate_and_save_report(
        db_path,
        old_profile.trace_id,
        engine_catalog_snapshot=_snapshot(old_profile, "stage6-test-snapshot"),
        created_at=CREATED_AT,
    )
    assert old_record["freshness"]["stale"] is False

    new_profile = _new_input(old_profile, "t5-store-newer-input-001")
    save_company_profile(db_path, new_profile)
    _register_draft_snapshot(db_path, new_profile, revision=2)

    # A newer input snapshot alone (before any new report exists) marks the
    # old report stale on read; it never silently passes as latest.
    stale_view = get_report_record(db_path, old_record["report_id"])
    assert stale_view is not None
    assert stale_view["freshness"]["stale"] is True
    assert stale_view["freshness"]["is_latest_for_input"] is False
    assert stale_view["freshness"]["stale_reason"] == "newer_input_snapshot_available"
    assert stale_view["freshness"]["current_input_trace_id"] == new_profile.trace_id
    # Stale report content is still readable for traceability.
    assert stale_view["report"] == old_record["report"]
    assert stale_view["report"]["title"] == old_record["report"]["title"]

    new_record = generate_and_save_report(
        db_path,
        new_profile.trace_id,
        engine_catalog_snapshot=_snapshot(new_profile, "stage6-test-snapshot"),
        created_at=CREATED_AT,
    )
    assert new_record["report_id"] != old_record["report_id"]
    assert new_record["freshness"]["stale"] is False
    assert new_record["trace_id"] == new_profile.trace_id

    old_again = get_report_record(db_path, old_record["report_id"])
    assert old_again["freshness"]["stale"] is True
    assert old_again["freshness"]["is_latest_for_input"] is False
    assert old_again["report"] == old_record["report"]
    all_reports = list_reports(db_path)
    assert {item["report_id"] for item in all_reports} == {
        old_record["report_id"],
        new_record["report_id"],
    }
    fresh_only = list_reports(db_path, include_stale=False)
    assert [item["report_id"] for item in fresh_only] == [new_record["report_id"]]
    old_trace = list_reports(db_path, trace_id=old_profile.trace_id)
    assert len(old_trace) == 1
    assert old_trace[0]["freshness"]["stale"] is True
    assert old_trace[0]["report_id"] == old_record["report_id"]


def test_generating_new_report_marks_old_one_stale_at_insert(db_path: Path) -> None:
    old_profile = _profile()
    save_company_profile(db_path, old_profile)
    _register_draft_snapshot(db_path, old_profile, revision=1)
    old_record = generate_and_save_report(
        db_path,
        old_profile.trace_id,
        engine_catalog_snapshot=_snapshot(old_profile),
    )
    new_profile = _new_input(old_profile, "t5-store-newer-input-002")
    save_company_profile(db_path, new_profile)
    _register_draft_snapshot(db_path, new_profile, revision=2)

    # Generate the new report without reading the old one first: the insert
    # itself must flip the old row to stale.
    new_record = generate_and_save_report(
        db_path,
        new_profile.trace_id,
        engine_catalog_snapshot=_snapshot(new_profile),
    )
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        old_row = connection.execute(
            "SELECT stale, stale_reason, stale_at FROM reports WHERE report_id = ?",
            (old_record["report_id"],),
        ).fetchone()
        assert old_row["stale"] == 1
        assert old_row["stale_reason"] == "superseded_by_newer_input"
        assert old_row["stale_at"]
        new_row = connection.execute(
            "SELECT stale FROM reports WHERE report_id = ?",
            (new_record["report_id"],),
        ).fetchone()
        assert new_row["stale"] == 0
    finally:
        connection.close()


def test_explicit_mark_stale_and_missing_report(db_path: Path) -> None:
    profile = _profile()
    save_company_profile(db_path, profile)
    record = generate_and_save_report(
        db_path,
        profile.trace_id,
        engine_catalog_snapshot=_snapshot(profile),
    )
    assert mark_report_stale(db_path, "report_missing", "manual") is False
    assert mark_report_stale(db_path, record["report_id"], "manual_flag") is True
    view = get_report_record(db_path, record["report_id"])
    assert view["freshness"]["stale"] is True
    assert view["freshness"]["stale_reason"] == "manual_flag"
    assert get_report_record(db_path, "report_missing") is None
    assert get_report(db_path, "report_missing") is None
    with pytest.raises(ReportNotFoundError):
        load_report_snapshots(db_path, "report_missing")
    with pytest.raises(ReportNotFoundError):
        load_report_context(db_path, "report_missing")


def test_missing_and_corrupt_snapshots_fail_closed(db_path: Path) -> None:
    profile = _profile()
    save_company_profile(db_path, profile)
    record = generate_and_save_report(
        db_path,
        profile.trace_id,
        engine_catalog_snapshot=_snapshot(profile),
    )
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "DELETE FROM report_snapshots WHERE report_id = ? AND kind = 'calculation'",
            (record["report_id"],),
        )
        connection.execute(
            "DELETE FROM report_snapshots WHERE report_id = ? AND kind = 'rule'",
            (record["report_id"],),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ReportSnapshotMissingError) as excinfo:
        load_report_snapshots(db_path, record["report_id"])
    assert excinfo.value.missing_kinds == ("rule", "calculation")
    with pytest.raises(ReportSnapshotMissingError):
        load_report_context(db_path, record["report_id"])

    # Corrupt catalog snapshot content: digest mismatch must fail closed.
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT snapshot_json FROM report_snapshots WHERE report_id = ? AND kind = 'catalog'",
            (record["report_id"],),
        ).fetchone()
    finally:
        connection.close()
    payload = json.loads(row[0])
    assert isinstance(payload, dict)
    payload["content"]["catalogs"]["pricing"] = []
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE report_snapshots SET snapshot_json = ? WHERE report_id = ? AND kind = 'catalog'",
            (json.dumps(payload), record["report_id"]),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ReportStoreError):
        load_report_context(db_path, record["report_id"])


def test_generate_requires_saved_profile_and_rejects_blocked(db_path: Path) -> None:
    with pytest.raises(ProfileNotFoundError):
        generate_and_save_report(db_path, "t5-store-missing-profile")

    from app.schemas.company_profile import DeploymentMode

    base = _profile("case_02_no_egress_no_gpu")
    blocked = base.model_copy(
        update={
            "deployment": base.deployment.model_copy(
                update={"deployment_mode": DeploymentMode.PUBLIC_MODEL_API}
            )
        }
    )
    save_company_profile(db_path, blocked)
    with pytest.raises(ProfileBlockedError):
        generate_and_save_report(db_path, blocked.trace_id)
    assert list_reports(db_path) == []
