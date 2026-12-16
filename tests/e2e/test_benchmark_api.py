"""End-to-end tests for the Stage-7 benchmark API, page and report provenance.

These tests exercise the new ``/api/v1/benchmarks`` routes and the
``/benchmarks`` page through the real FastAPI application (unified errors,
same-origin/offline page shell), and verify that the optional provenance links
remain backward compatible with reports written before Stage 7.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.schemas.report import Report
from app.services.recompute import recompute_report
from app.services.report_export import report_digest
from app.services.report_store import get_report_record, generate_and_save_report
from app.services.profile_store import save_company_profile
from tests.unit.test_stage7_calibration import (
    CAPACITY_FIELD,
    LATENCY_FIELD,
    QUALITY_FIELD,
    SNAPSHOT_AT,
    TEST_CATALOG_ROOT,
    UNKNOWN_FIELD,
    baseline_estimates,
    external_document,
    external_observation,
    import_run,
    make_eval_set,
    make_protocol,
    mapping_payload,
    protocol_payload,
    raw_report_rows,
)

BENCHMARKS_PATH = "/api/v1/benchmarks"
REPORTS_PATH = "/api/v1/reports"


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def client(tmp_settings):
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


@pytest.fixture
def baseline(client, tmp_settings):
    """A saved default case profile plus its baseline (uncalibrated) report."""
    from app.services.case_loader import load_case_bundle
    from app.services.catalog_loader import build_catalog_snapshot

    db_path = Path(tmp_settings.db_path)
    bundle = load_case_bundle("case_01_low_risk_low_load_low_budget")
    profile = next(v.input for v in bundle.variants if v.variant_id == "default")
    save_company_profile(db_path, profile)
    snapshot = build_catalog_snapshot(
        TEST_CATALOG_ROOT,
        snapshot_id="stage7-api-snapshot",
        created_at=SNAPSHOT_AT,
        trace_id=profile.trace_id,
    )
    record = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=snapshot
    )
    return {
        "db_path": db_path,
        "profile": profile,
        "project_root": Path(tmp_settings.project_root),
        "baseline_report_id": record["report_id"],
        "baseline_record": record,
    }


def _write_library_document(
    project_root: Path, kind: str, document_id: str, payload: dict[str, Any]
) -> Path:
    folder = project_root / "benchmarks" / kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{document_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _install_library(project_root: Path, *, mapping: bool = True) -> None:
    _write_library_document(
        project_root, "protocols", "proto-1", protocol_payload()
    )
    _write_library_document(
        project_root,
        "eval_sets",
        "eval-1",
        make_eval_set().model_dump(mode="json"),
    )
    if mapping:
        _write_library_document(
            project_root, "mappings", "map-1", mapping_payload()
        )


def _calibration_body(
    baseline: dict[str, Any],
    *,
    run_id: str = "run-cal-1",
    version_id: str = "calver-1",
    confirm: bool = True,
    **overrides: Any,
) -> dict[str, Any]:
    body = {
        "run_id": run_id,
        "baseline_report_id": baseline["baseline_report_id"],
        "mapping_id": "map-1",
        "baseline_estimates": {
            name: value.model_dump(mode="json")
            for name, value in baseline_estimates().items()
        },
        "target_template_id": "lightweight_api",
        "score_targets": {LATENCY_FIELD: 100.0, "quality": 2.0},
        "created_at": "2026-12-16T01:00:00Z",
        "version_id": version_id,
        "confirm": confirm,
    }
    body.update(overrides)
    return body


def _assert_unified_error(response, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    payload = response.json()
    assert set(payload) == {"error"}
    error = payload["error"]
    assert set(error) == {"code", "message", "details", "trace_id"}
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["trace_id"], str) and error["trace_id"]
    return error


def _table_count(db_path: Path, table: str) -> int:
    with sqlite3.connect(db_path) as connection:
        return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _calibrate(client: TestClient, baseline: dict[str, Any], **overrides: Any):
    _install_library(baseline["project_root"])
    run_id = overrides.pop("run_id", "run-cal-1")
    import_run(baseline["db_path"], run_id)
    response = client.post(
        f"{BENCHMARKS_PATH}/calibrations",
        json=_calibration_body(baseline, run_id=run_id, **overrides),
    )
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------------------------- #
# Read-only document library
# --------------------------------------------------------------------------- #


def test_library_directory_is_read_only_and_empty_without_documents(
    client, tmp_settings
) -> None:
    empty = client.get(f"{BENCHMARKS_PATH}/protocols")
    assert empty.status_code == 200
    payload = empty.json()
    assert payload["kind"] == "protocols"
    assert payload["available"] is False
    assert payload["documents"] == [] and payload["skipped"] == []
    assert payload["directory"] == "benchmarks/protocols"
    assert payload["links"]["eval_sets"] == f"{BENCHMARKS_PATH}/eval-sets"


def test_library_lists_and_reads_protocols_eval_sets_and_mappings(
    client, tmp_settings
) -> None:
    root = Path(tmp_settings.project_root)
    _install_library(root)
    _write_library_document(root, "protocols", "broken", {"schema_version": "1.0.0"})

    protocols = client.get(f"{BENCHMARKS_PATH}/protocols")
    assert protocols.status_code == 200
    listing = protocols.json()
    assert listing["kind"] == "protocols"
    assert listing["available"] is True
    assert listing["count"] == 1
    item = listing["documents"][0]
    assert item["document_id"] == "proto-1"
    assert item["protocol_id"] == "proto-1"
    assert item["protocol_version"] == "1.0.0"
    assert item["eval_set_id"] == "eval-1"
    assert item["candidate_ids"] == ["cand-1"]
    assert [skipped["document_id"] for skipped in listing["skipped"]] == ["broken"]
    assert listing["skipped"][0]["code"] == "document_invalid"
    # The library response never exposes an absolute filesystem path.
    assert str(tmp_settings.project_root) not in protocols.text

    detail = client.get(f"{BENCHMARKS_PATH}/protocols/proto-1")
    assert detail.status_code == 200
    assert detail.json()["protocol_id"] == "proto-1"
    assert detail.json()["dataset"]["eval_set_version"] == "1.0.0"

    eval_set = client.get(f"{BENCHMARKS_PATH}/eval-sets/eval-1")
    assert eval_set.status_code == 200
    assert eval_set.json()["questions"][0]["question_id"] == "q-1"

    mapping = client.get(f"{BENCHMARKS_PATH}/mappings/map-1")
    assert mapping.status_code == 200
    assert mapping.json()["mapping_id"] == "map-1"
    assert len(mapping.json()["entries"]) == 2
    assert mapping.json()["entries"][0]["estimate_field"] == LATENCY_FIELD
    assert "answer_text" not in mapping.text

    error = _assert_unified_error(
        client.get(f"{BENCHMARKS_PATH}/protocols/broken"),
        400,
        "benchmark_document_invalid",
    )
    assert error["details"]["document_id"] == "broken"
    _assert_unified_error(
        client.get(f"{BENCHMARKS_PATH}/protocols/missing"),
        404,
        "benchmark_protocol_not_found",
    )
    _assert_unified_error(
        client.get(f"{BENCHMARKS_PATH}/eval-sets/missing"),
        404,
        "benchmark_eval_set_not_found",
    )
    _assert_unified_error(
        client.get(f"{BENCHMARKS_PATH}/mappings/missing"),
        404,
        "benchmark_mapping_not_found",
    )
    _assert_unified_error(
        client.get(f"{BENCHMARKS_PATH}/mappings/-bad"),
        400,
        "benchmark_document_invalid",
    )


# --------------------------------------------------------------------------- #
# Runs: query by run_id / trace_id, detail, observations, redaction
# --------------------------------------------------------------------------- #


def test_run_views_query_detail_trace_and_redaction(client, baseline) -> None:
    db_path = baseline["db_path"]
    import_run(db_path, "run-cal-1")

    listing = client.get(f"{BENCHMARKS_PATH}/runs")
    assert listing.status_code == 200
    payload = listing.json()
    assert payload["count"] == 1
    summary = payload["runs"][0]
    assert summary["run_id"] == "run-cal-1"
    assert summary["trace_id"] == "trace-import-1"
    assert summary["status"] == "complete"
    assert summary["verdict_outcome"] == "pass"
    assert summary["origin"] == "external_real"
    assert summary["simulated"] is False
    assert summary["links"]["self"] == f"{BENCHMARKS_PATH}/runs/run-cal-1"

    assert client.get(f"{BENCHMARKS_PATH}/runs?run_id=run-cal-1").json()["count"] == 1
    assert (
        client.get(f"{BENCHMARKS_PATH}/runs?trace_id=trace-import-1").json()["count"]
        == 1
    )
    assert client.get(f"{BENCHMARKS_PATH}/runs?status=complete").json()["count"] == 1
    assert client.get(f"{BENCHMARKS_PATH}/runs?status=failed").json()["count"] == 0
    _assert_unified_error(
        client.get(f"{BENCHMARKS_PATH}/runs?run_id=missing-run"),
        404,
        "benchmark_run_not_found",
    )

    detail = client.get(f"{BENCHMARKS_PATH}/runs/run-cal-1")
    assert detail.status_code == 200, detail.text
    data = detail.json()
    assert data["simulated"] is False
    assert data["verdict"]["outcome"] == "pass"
    assert data["aggregate"]["full_answer_latency"]["p95"]["value"] == pytest.approx(
        100.0
    )
    assert data["failure"]["has_failure"] is False
    assert data["protocol_summary"]["protocol_id"] == "proto-1"
    assert data["protocol_summary"]["candidate_ids"] == ["cand-1"]
    assert data["eval_set_summary"]["eval_set_id"] == "eval-1"
    assert data["eval_set_summary"]["matches_run_digest"] is True
    assert data["observations"]["count"] == 1
    assert data["observations"]["outcome_counts"] == {"success": 1}
    observation = data["observations"]["items"][0]
    assert observation["observation_id"] == "ext-obs-q-1-0000"
    assert observation["latency"]["full_answer"]["value"] == pytest.approx(100.0)
    for forbidden in ("answer_text", "error_message", "metadata"):
        assert forbidden not in observation
    # The stored reference answer body must never be returned by the API.
    assert "Refunds are accepted within 30 days." not in detail.text
    assert set(data["links"]) >= {
        "self",
        "observations",
        "protocol",
        "metric_sources",
        "comparability",
        "calibrations",
    }

    observations = client.get(
        f"{BENCHMARKS_PATH}/runs/run-cal-1/observations?limit=1&offset=0"
    )
    assert observations.status_code == 200
    obs_payload = observations.json()
    assert obs_payload["count"] == 1
    assert len(obs_payload["items"]) == 1
    assert obs_payload["truncated"] is False
    assert "Refunds are accepted within 30 days." not in observations.text

    protocol = client.get(f"{BENCHMARKS_PATH}/runs/run-cal-1/protocol")
    assert protocol.status_code == 200
    assert protocol.json()["protocol_id"] == "proto-1"

    trace = client.get(f"{BENCHMARKS_PATH}/traces/trace-import-1")
    assert trace.status_code == 200
    trace_payload = trace.json()
    assert trace_payload["counts"] == {"runs": 1, "calibrations": 0}
    assert trace_payload["runs"][0]["run_id"] == "run-cal-1"
    _assert_unified_error(
        client.get(f"{BENCHMARKS_PATH}/traces/trace-missing"),
        404,
        "benchmark_trace_not_found",
    )
    for url in (
        f"{BENCHMARKS_PATH}/runs/missing",
        f"{BENCHMARKS_PATH}/runs/missing/observations",
        f"{BENCHMARKS_PATH}/runs/missing/metric-sources",
        f"{BENCHMARKS_PATH}/runs/missing/protocol",
    ):
        _assert_unified_error(client.get(url), 404, "benchmark_run_not_found")


# --------------------------------------------------------------------------- #
# Metric sources (estimate / document_sample / poc_measured)
# --------------------------------------------------------------------------- #


def test_metric_sources_show_estimate_vs_poc_measured(client, baseline) -> None:
    _install_library(baseline["project_root"])
    import_run(baseline["db_path"], "run-cal-1")
    response = client.post(
        f"{BENCHMARKS_PATH}/calibrations", json=_calibration_body(baseline)
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "calibrated"

    sources = client.get(f"{BENCHMARKS_PATH}/runs/run-cal-1/metric-sources")
    assert sources.status_code == 200
    data = sources.json()
    assert data["simulated"] is False
    assert data["origin"] == "external_real"
    measured = {
        (row["metric_name"], row["statistic"]): row
        for row in data["measured_metrics"]
    }
    latency_p95 = measured[("full_answer_latency", "p95")]
    assert latency_p95["value"] == pytest.approx(100.0)
    assert latency_p95["unit"] == "ms"
    assert latency_p95["value_status"] == "known"
    assert measured[("recall_at_k", "value")]["value"] == pytest.approx(1.0)

    fields = {row["estimate_field"]: row for row in data["estimate_fields"]}
    latency = fields[LATENCY_FIELD]
    assert latency["applied"] is True
    assert latency["source_before"] == "estimate"
    assert latency["source_after"] == "poc_measured"
    assert latency["previous_estimate"]["lower"] == pytest.approx(180.0)
    assert latency["previous_estimate"]["upper"] == pytest.approx(240.0)
    assert latency["measured"]["value"] == pytest.approx(100.0)
    assert latency["new_estimate"]["lower"] == pytest.approx(100.0)
    assert latency["rejection_reason"] is None
    assert latency["calibration_id"]
    assert latency["calibration_version_id"] == "calver-1"
    assert latency["run_id"] == "run-cal-1"
    assert latency["trace_id"] == "trace-import-1"
    quality = fields[QUALITY_FIELD]
    assert quality["applied"] is True
    assert quality["source_before"] == "estimate"
    assert quality["source_after"] == "poc_measured"
    # Unmapped baseline fields are preserved, not reported as measured.
    assert CAPACITY_FIELD not in fields and UNKNOWN_FIELD not in fields
    assert len(data["calibration_records"]) == 2
    assert data["calibrations"][0]["version_id"] == "calver-1"
    assert any("poc_measured" in note for note in data["notes"])


def test_simulated_run_is_marked_and_never_calibrated(client, baseline) -> None:
    db_path = baseline["db_path"]
    _install_library(baseline["project_root"])
    import_run(
        db_path,
        "run-sim",
        document=external_document(
            import_id="import-sim",
            origin="simulated",
            trace_id="trace-sim",
            observations=[external_observation(simulated=True)],
        ),
    )

    sources = client.get(f"{BENCHMARKS_PATH}/runs/run-sim/metric-sources").json()
    assert sources["simulated"] is True
    assert sources["origin"] == "simulated"
    assert any(
        "simulated" in note and "不参与正式校准" in note for note in sources["notes"]
    )

    detail = client.get(f"{BENCHMARKS_PATH}/runs/run-sim").json()
    assert detail["simulated"] is True
    assert any("simulated" in note for note in detail["notes"])

    before_rows = raw_report_rows(db_path, baseline["baseline_report_id"])
    response = client.post(
        f"{BENCHMARKS_PATH}/calibrations",
        json=_calibration_body(baseline, run_id="run-sim", version_id="calver-sim"),
    )
    assert response.status_code == 201, response.text
    outcome = response.json()
    assert outcome["status"] == "needs_new_test"
    assert {reason["code"] for reason in outcome["reasons"]} == {"simulated_origin"}
    assert outcome["recalculation"] is None
    assert outcome["version"]["new_report_id"] is None
    assert outcome["version"]["new_recommendation_id"] is None
    assert outcome["links"].get("report") is None
    # Baseline estimates are preserved and never replaced by zero.
    assert outcome["version"]["estimates"][LATENCY_FIELD]["lower"] == pytest.approx(
        180.0
    )
    assert raw_report_rows(db_path, baseline["baseline_report_id"]) == before_rows
    assert _table_count(db_path, "reports") == 1


# --------------------------------------------------------------------------- #
# Comparability warnings
# --------------------------------------------------------------------------- #


def test_comparability_warns_on_origin_protocol_and_question_mismatch(
    client, baseline
) -> None:
    db_path = baseline["db_path"]
    import_run(db_path, "run-cal-1")
    import_run(
        db_path,
        "run-cal-2",
        document=external_document(import_id="import-2", trace_id="trace-import-2"),
    )
    import_run(
        db_path,
        "run-sim",
        document=external_document(
            import_id="import-sim",
            origin="simulated",
            trace_id="trace-sim",
            observations=[external_observation(simulated=True)],
        ),
    )
    import_run(
        db_path,
        "run-diff-protocol",
        protocol=make_protocol(repeats=2),
        document=external_document(import_id="import-3", trace_id="trace-import-3"),
    )
    import_run(
        db_path,
        "run-subset",
        eval_set=make_eval_set(question_ids=("q-2",)),
        document=external_document(
            import_id="import-4",
            trace_id="trace-import-4",
            observations=[external_observation("q-2")],
        ),
    )

    same = client.get(
        f"{BENCHMARKS_PATH}/runs/run-cal-1/comparability?other_run_id=run-cal-2"
    )
    assert same.status_code == 200
    same_payload = same.json()
    assert same_payload["comparable"] is True
    assert same_payload["reasons"] == []
    for key in (
        "protocol_matches",
        "eval_set_digest_matches",
        "eval_set_identity_matches",
        "origin_matches",
        "simulated_matches",
        "same_question_set",
    ):
        assert same_payload["identity"][key] is True

    simulated = client.get(
        f"{BENCHMARKS_PATH}/runs/run-cal-1/comparability?other_run_id=run-sim"
    ).json()
    assert simulated["comparable"] is False
    codes = {reason["code"] for reason in simulated["reasons"]}
    assert {"origin_mismatch", "simulated_flag_mismatch"} <= codes
    assert simulated["identity"]["origin_matches"] is False
    assert simulated["identity"]["simulated_matches"] is False
    assert simulated["left"]["run_id"] == "run-cal-1"
    assert simulated["right"]["run_id"] == "run-sim"

    protocol = client.get(
        f"{BENCHMARKS_PATH}/runs/run-cal-1/comparability?other_run_id=run-diff-protocol"
    ).json()
    assert protocol["comparable"] is False
    assert "statistics_mismatch" in {r["code"] for r in protocol["reasons"]}
    assert protocol["identity"]["protocol_matches"] is False

    subset = client.get(
        f"{BENCHMARKS_PATH}/runs/run-cal-1/comparability?other_run_id=run-subset"
    ).json()
    assert subset["comparable"] is False
    subset_codes = {reason["code"] for reason in subset["reasons"]}
    assert "eval_set_content_mismatch" in subset_codes
    assert "run_question_subset" in subset_codes
    assert subset["identity"]["same_question_set"] is False

    _assert_unified_error(
        client.get(
            f"{BENCHMARKS_PATH}/runs/run-cal-1/comparability?other_run_id=missing"
        ),
        404,
        "benchmark_run_not_found",
    )
    missing_left = _assert_unified_error(
        client.get(
            f"{BENCHMARKS_PATH}/runs/missing/comparability?other_run_id=run-cal-1"
        ),
        404,
        "benchmark_run_not_found",
    )
    assert missing_left["details"]["role"] == "left"


# --------------------------------------------------------------------------- #
# Calibration confirmation flow
# --------------------------------------------------------------------------- #


def test_calibration_requires_explicit_confirmation(client, baseline) -> None:
    db_path = baseline["db_path"]
    _install_library(baseline["project_root"])
    import_run(db_path, "run-cal-1")
    before_rows = raw_report_rows(db_path, baseline["baseline_report_id"])

    response = client.post(
        f"{BENCHMARKS_PATH}/calibrations",
        json=_calibration_body(baseline, confirm=False),
    )
    error = _assert_unified_error(
        response, 400, "benchmark_calibration_not_confirmed"
    )
    assert error["details"] == {"confirm": False}
    # Nothing was written and no calibration version exists.
    assert client.get(f"{BENCHMARKS_PATH}/calibrations").json()["count"] == 0
    assert _table_count(db_path, "reports") == 1
    assert raw_report_rows(db_path, baseline["baseline_report_id"]) == before_rows


def test_calibration_confirmation_creates_new_report_recommendation_and_trace(
    client, baseline
) -> None:
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    _install_library(baseline["project_root"])
    import_run(db_path, "run-cal-1")
    before_rows = raw_report_rows(db_path, baseline_report_id)
    before_record = get_report_record(db_path, baseline_report_id)

    response = client.post(
        f"{BENCHMARKS_PATH}/calibrations", json=_calibration_body(baseline)
    )
    assert response.status_code == 201, response.text
    outcome = response.json()
    assert outcome["status"] == "calibrated"
    assert outcome["run_id"] == "run-cal-1"
    assert outcome["trace_id"] == "trace-import-1"
    assert outcome["reasons"] == []
    version = outcome["version"]
    assert version["version_id"] == "calver-1"
    assert version["status"] == "calibrated"
    assert version["baseline_report_id"] == baseline_report_id
    assert version["applied_fields"] == [LATENCY_FIELD, QUALITY_FIELD]
    assert version["rejected_fields"] == []
    new_report_id = version["new_report_id"]
    new_recommendation_id = version["new_recommendation_id"]
    assert new_report_id and new_report_id != baseline_report_id
    assert new_recommendation_id
    assert outcome["links"]["report"] == f"/api/v1/reports/{new_report_id}"
    assert outcome["links"]["report_download_html"].endswith("format=html")
    assert outcome["links"]["report_provenance"] == (
        f"{BENCHMARKS_PATH}/reports/{new_report_id}/provenance"
    )
    assert outcome["links"]["calibration"] == (
        f"{BENCHMARKS_PATH}/calibrations/calver-1"
    )
    assert outcome["links"]["recommendation"] == (
        f"/api/v1/recommendations/{new_recommendation_id}"
    )

    # The baseline report bytes, ID and snapshots are untouched.
    assert raw_report_rows(db_path, baseline_report_id) == before_rows
    after_record = get_report_record(db_path, baseline_report_id)
    assert after_record["report"] == before_record["report"]
    assert after_record["report_digest"] == before_record["report_digest"]
    assert _table_count(db_path, "reports") == 2

    # Calibration queries: by version id, run id, trace id.
    cal = client.get(f"{BENCHMARKS_PATH}/calibrations/calver-1")
    assert cal.status_code == 200
    assert cal.json()["status"] == "calibrated"
    assert cal.json()["version"]["new_report_id"] == new_report_id
    by_run = client.get(f"{BENCHMARKS_PATH}/calibrations?run_id=run-cal-1").json()
    assert by_run["count"] == 1
    assert by_run["calibrations"][0]["version_id"] == "calver-1"
    by_trace = client.get(f"{BENCHMARKS_PATH}/calibrations?trace_id=trace-import-1")
    assert by_trace.status_code == 200
    assert by_trace.json()["count"] == 1
    assert by_trace.json()["calibrations"][0]["new_report_id"] == new_report_id
    _assert_unified_error(
        client.get(f"{BENCHMARKS_PATH}/calibrations/missing-version"),
        404,
        "benchmark_calibration_not_found",
    )

    # Trace query now returns the run and the calibration version together.
    trace = client.get(f"{BENCHMARKS_PATH}/traces/trace-import-1")
    assert trace.status_code == 200
    assert trace.json()["counts"] == {"runs": 1, "calibrations": 1}
    assert trace.json()["calibrations"][0]["version_id"] == "calver-1"
    assert trace.json()["calibrations"][0]["links"]["report"] == (
        f"/api/v1/reports/{new_report_id}"
    )

    # New report provenance links to the run, trace, calibration and ranking.
    provenance = client.get(
        f"{BENCHMARKS_PATH}/reports/{new_report_id}/provenance"
    )
    assert provenance.status_code == 200
    prov = provenance.json()
    assert prov["has_provenance"] is True
    assert prov["provenance"]["calibration_version_id"] == "calver-1"
    assert prov["provenance"]["run_ids"] == ["run-cal-1"]
    assert prov["provenance"]["benchmark_trace_ids"] == ["trace-import-1"]
    assert prov["provenance"]["baseline_report_id"] == baseline_report_id
    assert prov["provenance"]["mapping_id"] == "map-1"
    assert prov["provenance"]["calibration_ids"] == [
        record["calibration_id"] for record in outcome["records"] if record["applied"]
    ]
    changes = {
        change["estimate_field"]: change for change in prov["metric_changes"]
    }
    latency_change = changes[LATENCY_FIELD]
    assert latency_change["source_before"] == "estimate"
    assert latency_change["source_after"] == "poc_measured"
    assert latency_change["applied"] is True
    assert latency_change["baseline_estimate"]["lower"] == pytest.approx(180.0)
    assert latency_change["measured"]["value"] == pytest.approx(100.0)
    assert latency_change["calibrated_estimate"]["lower"] == pytest.approx(100.0)
    assert latency_change["run_id"] == "run-cal-1"
    assert latency_change["trace_id"] == "trace-import-1"
    assert LATENCY_FIELD in prov["metric_source_summary"]["poc_measured"]
    assert QUALITY_FIELD in prov["metric_source_summary"]["poc_measured"]
    assert CAPACITY_FIELD in prov["metric_source_summary"]["estimate"]
    assert UNKNOWN_FIELD in prov["metric_source_summary"]["estimate"]
    assert isinstance(prov["ranking_impact"]["affects_ranking"], bool)
    assert prov["ranking_impact"]["summary"]
    assert prov["benchmark_runs"][0]["run_id"] == "run-cal-1"
    assert prov["benchmark_runs"][0]["found"] is True
    assert prov["calibrations"][0]["version_id"] == "calver-1"
    assert prov["links"]["report"] == f"/api/v1/reports/{new_report_id}"
    assert prov["links"]["download_html"].endswith("format=html")
    assert prov["links"]["recommendation"] == (
        f"/api/v1/recommendations/{new_recommendation_id}"
    )

    # Report API/list expose the new report alongside the unchanged baseline.
    reports = client.get(REPORTS_PATH).json()["reports"]
    assert {item["report_id"] for item in reports} == {
        baseline_report_id,
        new_report_id,
    }
    new_view = client.get(f"{REPORTS_PATH}/{new_report_id}")
    assert new_view.status_code == 200
    assert new_view.json()["report"]["provenance"]["calibration_version_id"] == (
        "calver-1"
    )
    old_view = client.get(f"{REPORTS_PATH}/{baseline_report_id}")
    assert old_view.json()["report"]["provenance"] is None

    # The new recommendation API resource resolves through the provenance link.
    recommendation = client.get(
        f"/api/v1/recommendations/{new_recommendation_id}"
    )
    assert recommendation.status_code == 200
    recommendation_payload = recommendation.json()
    assert recommendation_payload["provenance"]["calibration_version_id"] == (
        "calver-1"
    )
    assert recommendation_payload["provenance"]["run_ids"] == ["run-cal-1"]
    assert recommendation_payload["id"] == new_recommendation_id


def test_calibrated_report_exports_distinguish_sources_and_ranking(
    client, baseline
) -> None:
    outcome = _calibrate(client, baseline)
    new_report_id = outcome["version"]["new_report_id"]
    new_report_view = client.get(f"{REPORTS_PATH}/{new_report_id}").json()
    report = new_report_view["report"]

    html = client.get(f"{REPORTS_PATH}/{new_report_id}/download?format=html")
    assert html.status_code == 200, html.text
    html_text = html.content.decode("utf-8")
    assert "阶段 7 PoC 实测来源与校准追溯" in html_text
    assert "估算（estimate）" in html_text
    assert "阶段 5 文档样本（document_sample）" in html_text
    assert "阶段 7 PoC 实测（poc_measured）" in html_text
    assert "校准前估算（estimate）" in html_text
    assert "校准是否影响推荐排序" in html_text
    assert LATENCY_FIELD in html_text
    assert "run-cal-1" in html_text
    assert "trace-import-1" in html_text
    impact = report["provenance"]["ranking_impact"]
    assert impact["summary"] in html_text
    if impact["affects_ranking"]:
        assert "影响推荐排序" in html_text
    else:
        assert "不影响推荐排序" in html_text
    assert "<script" not in html_text.lower()

    json_download = client.get(f"{REPORTS_PATH}/{new_report_id}/download?format=json")
    assert json_download.status_code == 200
    exported = json.loads(json_download.content)
    assert exported == report
    provenance = exported["provenance"]
    assert provenance is not None
    assert provenance["calibration_version_id"] == "calver-1"
    assert provenance["run_ids"] == ["run-cal-1"]
    assert provenance["benchmark_trace_ids"] == ["trace-import-1"]
    changes = {c["estimate_field"]: c for c in provenance["metric_changes"]}
    assert changes[LATENCY_FIELD]["source_after"] == "poc_measured"
    assert changes[LATENCY_FIELD]["calibrated_estimate"]["lower"] == pytest.approx(
        100.0
    )
    assert provenance["ranking_impact"]["affects_ranking"] == impact["affects_ranking"]
    assert provenance["calibrated_metric_sources"][LATENCY_FIELD] == "poc_measured"
    assert provenance["calibrated_metric_sources"][CAPACITY_FIELD] == "estimate"


# --------------------------------------------------------------------------- #
# Backward compatibility: legacy reports and old recompute path
# --------------------------------------------------------------------------- #


def test_legacy_report_is_unchanged_and_has_no_poc_provenance(
    client, baseline
) -> None:
    db_path = baseline["db_path"]
    report_id = baseline["baseline_report_id"]

    # Simulate a report written before Stage 7: its stored JSON has no
    # ``provenance`` key at all.  Loading it must not require a rewrite.
    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT report_json FROM reports WHERE report_id = ?", (report_id,)
        ).fetchone()
        legacy_payload = json.loads(row[0])
        legacy_payload.pop("provenance", None)
        connection.execute(
            "UPDATE reports SET report_json = ? WHERE report_id = ?",
            (json.dumps(legacy_payload, ensure_ascii=False), report_id),
        )
        connection.commit()
    stored_digest = get_report_record(db_path, report_id)["report_digest"]
    assert stored_digest == report_digest(Report.model_validate(legacy_payload))

    view = client.get(f"{REPORTS_PATH}/{report_id}")
    assert view.status_code == 200
    assert view.json()["report"]["provenance"] is None
    assert view.json()["report_digest"] == stored_digest

    provenance = client.get(f"{BENCHMARKS_PATH}/reports/{report_id}/provenance")
    assert provenance.status_code == 200
    prov = provenance.json()
    assert prov["has_provenance"] is False
    assert prov["provenance"] is None
    assert prov["metric_changes"] == []
    assert prov["ranking_impact"] is None
    assert prov["benchmark_runs"] == []
    assert prov["calibrations"] == []
    assert prov["metric_source_summary"] == {
        "estimate": [],
        "document_sample": [],
        "poc_measured": [],
    }
    assert "旧报告" in prov["note"] and "不改写" in prov["note"]
    assert prov["links"]["report"] == f"/api/v1/reports/{report_id}"

    legacy_html = client.get(f"{REPORTS_PATH}/{report_id}/download?format=html")
    assert legacy_html.status_code == 200
    legacy_html_text = legacy_html.content.decode("utf-8")
    assert "本阶段未执行 PoC 实测" in legacy_html_text
    assert "本报告不含任何 PoC 实测结果" in legacy_html_text
    assert "阶段 7 PoC 实测来源与校准追溯" not in legacy_html_text

    legacy_json = client.get(f"{REPORTS_PATH}/{report_id}/download?format=json")
    legacy_export = json.loads(legacy_json.content)
    assert legacy_export["provenance"] is None
    assert set(legacy_export) == set(json.loads(json.dumps(legacy_payload))) | {
        "provenance"
    }

    # The old recompute path still works and reports no calibration source.
    old_recompute = client.post(f"{BENCHMARKS_PATH}/reports/{report_id}/recompute")
    assert old_recompute.status_code == 200, old_recompute.text
    old_payload = old_recompute.json()
    assert old_payload["status"] == "matched"
    assert old_payload["calibration_source"] is None
    assert old_payload["differences"] == []


def test_recompute_endpoint_includes_calibration_source_snapshot(
    client, baseline
) -> None:
    outcome = _calibrate(client, baseline)
    new_report_id = outcome["version"]["new_report_id"]
    baseline_report_id = baseline["baseline_report_id"]
    db_path = baseline["db_path"]

    response = client.post(f"{BENCHMARKS_PATH}/reports/{new_report_id}/recompute")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "matched"
    assert payload["report_id"] == new_report_id
    assert payload["differences"] == []
    source = payload["calibration_source"]
    assert source is not None
    assert source["calibration_version_id"] == "calver-1"
    assert source["calibration_ids"] == [
        record["calibration_id"] for record in outcome["records"] if record["applied"]
    ]
    assert source["mapping_id"] == "map-1"
    assert source["run_ids"] == ["run-cal-1"]
    assert source["benchmark_trace_ids"] == ["trace-import-1"]
    assert source["snapshot_id"]
    assert source["snapshot_digest"].startswith("sha256:")
    assert source["metric_sources"][LATENCY_FIELD] == "poc_measured"
    assert isinstance(source["affects_ranking"], bool)
    provenance_view = client.get(
        f"{BENCHMARKS_PATH}/reports/{new_report_id}/provenance"
    ).json()
    assert source["affects_ranking"] == provenance_view["ranking_impact"][
        "affects_ranking"
    ]
    assert payload["links"]["report"] == f"/api/v1/reports/{new_report_id}"

    # The persisted calibration snapshot row is linked to the new report only.
    with sqlite3.connect(db_path) as connection:
        rows = connection.execute(
            "SELECT report_id, kind, snapshot_id, content_sha256 FROM report_snapshots "
            "WHERE kind = 'calibration' ORDER BY report_id"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == new_report_id
    assert rows[0][2]

    # The service-level recompute agrees with the API and the baseline keeps
    # its old path (no calibration source snapshot required).
    service_comparison = recompute_report(db_path, new_report_id)
    assert service_comparison.status == "matched"
    assert service_comparison.calibration_source is not None
    baseline_comparison = recompute_report(db_path, baseline_report_id)
    assert baseline_comparison.status == "matched"
    assert baseline_comparison.calibration_source is None

    _assert_unified_error(
        client.post(f"{BENCHMARKS_PATH}/reports/missing-report/recompute"),
        404,
        "report_not_found",
    )
    _assert_unified_error(
        client.get(f"{BENCHMARKS_PATH}/reports/missing-report/provenance"),
        404,
        "report_not_found",
    )


def test_calibration_request_errors_use_unified_structure_without_echo(
    client, baseline
) -> None:
    db_path = baseline["db_path"]
    _install_library(baseline["project_root"])
    import_run(db_path, "run-cal-1")

    _assert_unified_error(
        client.post(
            f"{BENCHMARKS_PATH}/calibrations",
            json=_calibration_body(baseline, mapping_id="missing-map"),
        ),
        404,
        "benchmark_mapping_not_found",
    )
    _assert_unified_error(
        client.post(
            f"{BENCHMARKS_PATH}/calibrations",
            json=_calibration_body(baseline, run_id="missing-run"),
        ),
        404,
        "benchmark_run_not_found",
    )
    _assert_unified_error(
        client.post(
            f"{BENCHMARKS_PATH}/calibrations",
            json=_calibration_body(baseline, baseline_report_id="missing-report"),
        ),
        404,
        "report_not_found",
    )
    # Unknown body field: strict request validation; details never echo values.
    hostile = _calibration_body(baseline)
    hostile["unexpected"] = "secret-like-value-123"
    error = _assert_unified_error(
        client.post(f"{BENCHMARKS_PATH}/calibrations", json=hostile),
        422,
        "validation_error",
    )
    assert "secret-like-value-123" not in json.dumps(error)
    # Invalid mapping document is rejected with a unified error.
    _write_library_document(
        baseline["project_root"], "mappings", "bad-map", {"mapping_id": "bad-map"}
    )
    _assert_unified_error(
        client.post(
            f"{BENCHMARKS_PATH}/calibrations",
            json=_calibration_body(baseline, mapping_id="bad-map"),
        ),
        400,
        "benchmark_document_invalid",
    )


# --------------------------------------------------------------------------- #
# Page: offline thin shell and local static assets
# --------------------------------------------------------------------------- #


def test_benchmark_page_is_an_offline_shell_with_local_assets(client) -> None:
    page = client.get("/benchmarks")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    html = page.text
    assert "RAG Planner · 阶段 7 PoC 协议、实测与校准" in html
    assert 'href="/static/benchmarks/benchmarks.css"' in html
    assert 'src="/static/benchmarks/benchmarks.js"' in html
    assert 'id="benchmark-meta"' in html
    for control_id in (
        "query-run-id",
        "query-trace-id",
        "sources-run-id",
        "compare-right",
        "cal-form-confirm",
        "cal-submit",
        "prov-report-id",
        "prov-recompute",
    ):
        assert f'id="{control_id}"' in html
    assert "http://" not in html and "https://" not in html

    css = client.get("/static/benchmarks/benchmarks.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]

    script = client.get("/static/benchmarks/benchmarks.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    script_text = script.text
    assert '"use strict"' in script_text
    assert "/api/v1/benchmarks" in script_text
    assert "/api/v1/reports" in script_text
    assert "http://" not in script_text and "https://" not in script_text
    assert "fetch(" in script_text
    assert "credentials: \"same-origin\"" in script_text
    # The page script must not submit a calibration unless confirm is checked.
    assert "confirm: Boolean(byId(\"cal-form-confirm\").checked)" in script_text
