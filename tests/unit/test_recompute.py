"""Unit tests for deterministic recomputation and the fixed recompute CLI."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app.cli.recompute import main as cli_main
from app.db.init_db import init_db
from app.services.case_loader import load_case_bundle
from app.services.catalog_loader import build_catalog_snapshot
from app.services.profile_store import save_company_profile
from app.services.recompute import recompute_report
from app.services.report_export import report_digest
from app.services.report_store import (
    ReportSnapshotMissingError,
    ReportStoreError,
    generate_and_save_report,
    get_report_record,
)

ROOT = Path(__file__).resolve().parents[2]
STAGE6_TEST_ONLY_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"


def _profile():
    bundle = load_case_bundle("case_01_low_risk_low_load_low_budget")
    return next(v.input for v in bundle.variants if v.variant_id == "default")


def _snapshot(profile):
    return build_catalog_snapshot(
        STAGE6_TEST_ONLY_ROOT,
        snapshot_id="stage6-test-snapshot",
        created_at="2026-12-16T00:00:00Z",
        trace_id=profile.trace_id,
    )


@pytest.fixture
def prepared(tmp_path: Path):
    db_path = tmp_path / "recompute.sqlite"
    init_db(db_path)
    profile = _profile()
    save_company_profile(db_path, profile)
    record = generate_and_save_report(
        db_path,
        profile.trace_id,
        engine_catalog_snapshot=_snapshot(profile),
    )
    return db_path, profile, record


def _run_cli(db_path: Path, report_id: str) -> subprocess.CompletedProcess[str]:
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


def test_recompute_matches_and_is_deterministic(prepared) -> None:
    db_path, _, record = prepared
    first = recompute_report(db_path, record["report_id"])
    second = recompute_report(db_path, record["report_id"])
    assert first.status == "matched"
    assert first.differences == ()
    assert first.report_id == record["report_id"]
    assert first.report_digest == first.recomputed_digest
    assert first.report_digest == record["report_digest"]
    assert first.compared_paths
    assert first.compared_field_count >= len(first.compared_paths)
    assert len(first.compared_paths) <= 2000
    assert first.formula_refs
    assert first.cost_snapshot_id
    assert first.test_only is True
    ignored_paths = {item.path for item in first.ignored_fields}
    assert "$.created_at" in ignored_paths
    assert all(item.reason for item in first.ignored_fields)
    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def test_recompute_uses_saved_snapshots_not_latest_catalog(
    tmp_path: Path, monkeypatch
) -> None:
    captured: list[str] = []
    original_generate = generate_and_save_report

    def _fail_on_live_catalog_load(*args, **kwargs):
        captured.append("used-live-loader")
        raise AssertionError("recompute must not load catalog files from disk")

    catalog_root = tmp_path / "catalogs_copy"
    shutil.copytree(STAGE6_TEST_ONLY_ROOT, catalog_root)
    db_path = tmp_path / "recompute_live.sqlite"
    init_db(db_path)
    profile = _profile()
    save_company_profile(db_path, profile)
    record = original_generate(db_path, profile.trace_id, catalog_root=catalog_root)

    # Mutate the catalog files on disk after the report was saved.  A
    # recompute that consulted the current catalogs or prices would drift.
    pricing_path = catalog_root / "catalogs" / "pricing.yaml"
    pricing_text = pricing_path.read_text(encoding="utf-8")
    assert "lower: 0.2" in pricing_text
    pricing_path.write_text(
        pricing_text.replace("lower: 0.2", "lower: 9.9", 1), encoding="utf-8"
    )
    (catalog_root / "catalogs" / "models.yaml").write_text(
        "models: []\n", encoding="utf-8"
    )

    import app.services.recompute as recompute_module
    import app.services.report_store as store_module

    monkeypatch.setattr(
        store_module, "load_catalog_snapshot", _fail_on_live_catalog_load
    )
    monkeypatch.setattr(
        store_module, "build_catalog_snapshot", _fail_on_live_catalog_load
    )
    monkeypatch.setattr(
        store_module, "load_rule_catalogs", _fail_on_live_catalog_load
    )
    monkeypatch.setattr(
        store_module, "load_architectures", _fail_on_live_catalog_load
    )
    assert not hasattr(recompute_module, "load_catalog_snapshot")
    assert not hasattr(recompute_module, "load_rule_catalogs")

    comparison = recompute_report(db_path, record["report_id"])
    assert comparison.status == "matched"
    assert comparison.differences == ()
    assert captured == []


def test_tampered_report_is_mismatched_and_differences_are_explicit(prepared) -> None:
    db_path, _, record = prepared
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT report_json FROM reports WHERE report_id = ?",
            (record["report_id"],),
        ).fetchone()
        doc = json.loads(row[0])
        original_title = doc["title"]
        doc["title"] = "篡改后的标题"
        doc["sections"][0]["key_points"] = ["篡改后的要点"]
        connection.execute(
            "UPDATE reports SET report_json = ? WHERE report_id = ?",
            (json.dumps(doc, ensure_ascii=False), record["report_id"]),
        )
        connection.commit()
    finally:
        connection.close()

    comparison = recompute_report(db_path, record["report_id"])
    assert comparison.status == "mismatched"
    assert comparison.differences
    by_path = {item.path: item for item in comparison.differences}
    assert "$.title" in by_path
    assert by_path["$.title"].expected == "篡改后的标题"
    assert by_path["$.title"].actual == original_title
    assert by_path["$.title"].kind == "value_mismatch"
    assert "$.sections[0].key_points[0]" in by_path
    assert comparison.recomputed_digest == record["report_digest"]
    assert comparison.report_digest != comparison.recomputed_digest
    assert all(item.path != "$.created_at" for item in comparison.differences)


def test_missing_snapshot_fails_closed(prepared) -> None:
    db_path, _, record = prepared
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "DELETE FROM report_snapshots WHERE report_id = ? AND kind = 'catalog'",
            (record["report_id"],),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ReportSnapshotMissingError) as excinfo:
        recompute_report(db_path, record["report_id"])
    assert excinfo.value.missing_kinds == ("catalog",)

    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE report_snapshots SET snapshot_json = 'not-json' "
            "WHERE report_id = ? AND kind = 'rule'",
            (record["report_id"],),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ReportStoreError):
        recompute_report(db_path, record["report_id"])


def test_tampered_saved_price_or_rule_snapshot_fails_closed(prepared) -> None:
    """Editing persisted price/rule snapshots must never silently recompute.

    Recompute reads the saved snapshots, so a tampered snapshot must be
    rejected (snapshot_invalid) instead of producing a different report that
    looks legitimately reproducible.
    """
    db_path, _, record = prepared
    original_price_json: str | None = None
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT snapshot_json FROM report_snapshots "
            "WHERE report_id = ? AND kind = 'price'",
            (record["report_id"],),
        ).fetchone()
        original_price_json = row[0]
        doc = json.loads(row[0])
        # Change a saved price value (2.0 CNY) inside the price snapshot while
        # leaving the report's catalog snapshot untouched.
        items = doc["catalog_snapshot"]["catalogs"]["pricing"]["items"]
        assert items[0]["price"]["lower"] == 2.0
        items[0]["price"]["lower"] = 99.0
        connection.execute(
            "UPDATE report_snapshots SET snapshot_json = ? "
            "WHERE report_id = ? AND kind = 'price'",
            (json.dumps(doc, ensure_ascii=False), record["report_id"]),
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(ReportStoreError):
        recompute_report(db_path, record["report_id"])
    cli_result = _run_cli(db_path, record["report_id"])
    assert cli_result.returncode == 2
    assert cli_result.stdout == ""
    assert json.loads(cli_result.stderr)["error"]["code"] == "snapshot_invalid"

    # Restore the price snapshot, then tamper the rule snapshot content.
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE report_snapshots SET snapshot_json = ? "
            "WHERE report_id = ? AND kind = 'price'",
            (original_price_json, record["report_id"]),
        )
        row = connection.execute(
            "SELECT snapshot_json FROM report_snapshots "
            "WHERE report_id = ? AND kind = 'rule'",
            (record["report_id"],),
        ).fetchone()
        rule_doc = json.loads(row[0])
        rule_doc["content"]["rule_set_id"] = "tampered-rule-set"
        connection.execute(
            "UPDATE report_snapshots SET snapshot_json = ? "
            "WHERE report_id = ? AND kind = 'rule'",
            (json.dumps(rule_doc, ensure_ascii=False), record["report_id"]),
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(ReportStoreError):
        recompute_report(db_path, record["report_id"])


def test_cli_matched_outputs_comparison_json(prepared) -> None:
    db_path, _, record = prepared
    result = _run_cli(db_path, record["report_id"])
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["status"] == "matched"
    assert payload["report_id"] == record["report_id"]
    assert payload["differences"] == []
    assert payload["report_digest"] == payload["recomputed_digest"]
    assert payload["compared_paths"]
    assert any(
        item["path"] == "$.created_at" for item in payload["ignored_fields"]
    )
    assert "$.created_at" not in payload["compared_paths"]
    assert all(
        path != "$.created_at" for path in payload["compared_paths"]
    )
    assert payload["test_only"] is True


def test_cli_mismatched_exit_code_and_error_paths(prepared, tmp_path: Path) -> None:
    db_path, _, record = prepared
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE reports SET report_json = replace(report_json, '\"title\":\"', "
            "'\"title\":\"X') WHERE report_id = ?",
            (record["report_id"],),
        )
        connection.commit()
    finally:
        connection.close()

    mismatched = _run_cli(db_path, record["report_id"])
    assert mismatched.returncode == 1
    payload = json.loads(mismatched.stdout)
    assert payload["status"] == "mismatched"
    assert payload["differences"]
    difference_paths = {item["path"] for item in payload["differences"]}
    assert "$.title" in difference_paths
    assert mismatched.stderr == ""

    missing_report = _run_cli(db_path, "report_does_not_exist")
    assert missing_report.returncode == 2
    assert missing_report.stdout == ""
    error = json.loads(missing_report.stderr)
    assert error["error"]["code"] == "report_not_found"

    # Missing snapshot → explicit snapshot_missing error.
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "DELETE FROM report_snapshots WHERE report_id = ? AND kind = 'input'",
            (record["report_id"],),
        )
        connection.commit()
    finally:
        connection.close()
    missing_snapshot = _run_cli(db_path, record["report_id"])
    assert missing_snapshot.returncode == 2
    assert missing_snapshot.stdout == ""
    error = json.loads(missing_snapshot.stderr)
    assert error["error"]["code"] == "snapshot_missing"
    assert "input" in error["error"]["message"]

    # Corrupt snapshot JSON → explicit snapshot_invalid error.
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE report_snapshots SET snapshot_json = '{broken' "
            "WHERE report_id = ? AND kind = 'calculation'",
            (record["report_id"],),
        )
        connection.commit()
    finally:
        connection.close()
    corrupt = _run_cli(db_path, record["report_id"])
    assert corrupt.returncode == 2
    assert json.loads(corrupt.stderr)["error"]["code"] == "snapshot_invalid"

    # Empty/blank report id is rejected as invalid arguments.
    empty = _run_cli(db_path, "   ")
    assert empty.returncode == 2
    assert json.loads(empty.stderr)["error"]["code"] == "invalid_arguments"


def test_cli_main_function_without_subprocess(prepared) -> None:
    db_path, _, record = prepared
    assert cli_main(["--report-id", record["report_id"], "--db-path", str(db_path)]) == 0
    assert cli_main(["--report-id", "report_missing", "--db-path", str(db_path)]) == 2


def test_recompute_does_not_change_stored_report_or_staleness(prepared) -> None:
    db_path, _, record = prepared
    before = get_report_record(db_path, record["report_id"])
    recompute_report(db_path, record["report_id"])
    after = get_report_record(db_path, record["report_id"])
    assert before == after
    assert after["freshness"]["stale"] is False
    assert after["report_digest"] == report_digest(
        __import__("app.schemas.report", fromlist=["Report"]).Report.model_validate(
            after["report"]
        )
    )


def test_recompute_covers_budget_and_unit_cost_fields(tmp_path: Path) -> None:
    from tests.unit.test_recommendation_budget import _known_workload, _with_budget

    db_path = tmp_path / "recompute_budget.sqlite"
    init_db(db_path)
    profile = _with_budget(
        _profile(),
        one_time_budget=(100.0, 200.0),
        monthly_budget=(2000.0, 3000.0),
    )
    save_company_profile(db_path, profile)
    snapshot = _snapshot(profile)
    record = generate_and_save_report(
        db_path,
        profile.trace_id,
        engine_catalog_snapshot=snapshot,
        workload=_known_workload(profile),
    )
    report = record["report"]
    cost = report["cost_summary"]
    assert cost is not None
    assert [a["name"] for a in cost["budget_assessments"]] == [
        "one_time_budget",
        "monthly_budget",
    ]
    assert cost["unit_request"]["value_status"] == "known"
    assert cost["unit_task"] is None
    generated = [tier for tier in report["tiers"] if tier.get("solution") is not None]
    assert generated
    for tier in generated:
        assert tier["solution"]["cost_estimate"]["budget_assessments"]

    comparison = recompute_report(db_path, record["report_id"])
    assert comparison.status == "matched"
    assert comparison.differences == ()
    assert comparison.report_digest == comparison.recomputed_digest
    from app.services.recompute import flatten_report
    from app.schemas.report import Report

    flat = flatten_report(Report.model_validate(report))
    assert flat["$.cost_summary.budget_assessments[0].name"] == "one_time_budget"
    assert flat["$.cost_summary.budget_assessments[0].message"]
    assert flat["$.cost_summary.unit_request.value_status"] == "known"
    assert flat["$.cost_summary.unit_task"] is None
    assert comparison.compared_field_count > len(comparison.compared_paths)

    # The fixed CLI prints the same machine-readable matched result.
    result = _run_cli(db_path, record["report_id"])
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "matched"
    assert payload["differences"] == []
    ignored = {item["path"] for item in payload["ignored_fields"]}
    assert "$.created_at" in ignored
    assert payload["report_digest"] == payload["recomputed_digest"]

    # A changed budget verdict in the stored report is surfaced as an explicit
    # difference at the precise field path (never silently hidden).
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT report_json FROM reports WHERE report_id = ?",
            (record["report_id"],),
        ).fetchone()
        doc = json.loads(row[0])
        original_message = doc["cost_summary"]["budget_assessments"][0]["message"]
        tampered = "篡改后的预算说明"
        doc["cost_summary"]["budget_assessments"][0]["message"] = tampered
        doc["minimum_plan"]["cost_estimate"]["budget_assessments"][0]["message"] = tampered
        for tier in doc["tiers"]:
            solution = tier.get("solution")
            if solution is None:
                continue
            if tier["tier"] == report["minimum_viable_tier"]:
                solution["cost_estimate"]["budget_assessments"][0]["message"] = tampered
        connection.execute(
            "UPDATE reports SET report_json = ? WHERE report_id = ?",
            (json.dumps(doc, ensure_ascii=False), record["report_id"]),
        )
        connection.commit()
    finally:
        connection.close()
    mismatched = recompute_report(db_path, record["report_id"])
    assert mismatched.status == "mismatched"
    by_path = {item.path: item for item in mismatched.differences}
    path = "$.cost_summary.budget_assessments[0].message"
    assert path in by_path
    assert by_path[path].expected == tampered
    assert by_path[path].actual == original_message
    assert by_path[path].kind == "value_mismatch"
