"""Stage 7 benchmark CLI: validate, run (simulated default / external
fail-closed), import, query, compare, calibrate — exit codes, bounds, zero
network, no leakage of answer bodies or secrets, and negative controls."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from app.cli.benchmark import (
    DEFAULT_MAX_DURATION_SECONDS,
    EXIT_ERROR,
    EXIT_NOT_PASSED,
    EXIT_OK,
    SAFE_MAX_CONCURRENCY,
    SAFE_MAX_REQUESTS,
    main,
)
from app.db.init_db import init_db
from app.services.benchmark_contracts import eval_set_content_digest
from app.services.benchmark_metrics import PriceSnapshot
from app.services.benchmark_store import get_observations, get_run, list_runs
from app.services.case_loader import load_case_bundle
from app.services.catalog_loader import build_catalog_snapshot
from app.services.profile_store import save_company_profile
from app.services.report_store import generate_and_save_report
from tests.unit import test_stage7_calibration as calib

ROOT = Path(__file__).resolve().parents[2]
TEST_CATALOG_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
SNAPSHOT_AT = "2026-12-16T00:00:00Z"
ANSWER_TEXT = "Refunds are accepted within 30 days."


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _write(tmp_path: Path, name: str, payload) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _protocol_file(tmp_path: Path, name: str = "protocol.json", **kwargs) -> Path:
    return _write(tmp_path, name, calib.make_protocol(**kwargs).model_dump(mode="json"))


def _eval_file(
    tmp_path: Path, question_ids=("q-1",), name: str = "eval_set.json"
) -> Path:
    return _write(
        tmp_path, name, calib.make_eval_set(question_ids=tuple(question_ids)).model_dump(mode="json")
    )


def _price_file(tmp_path: Path) -> Path:
    return _write(tmp_path, "price.json", calib.price_snapshot().model_dump(mode="json"))


def _invoke(capsys, *argv) -> tuple[int, str, str]:
    code = main([str(item) for item in argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _out_json(out: str) -> dict:
    return json.loads(out)


def _err_json(err: str) -> dict:
    return json.loads(err)


def _run_args(protocol: Path, eval_set: Path, db_path: Path, *extra) -> list:
    return [
        "run",
        "--protocol",
        protocol,
        "--eval-set",
        eval_set,
        "--db-path",
        db_path,
        *extra,
    ]


def _import_args(
    protocol: Path,
    eval_set: Path,
    document: Path,
    db_path: Path,
    *extra,
) -> list:
    return [
        "import",
        "--protocol",
        protocol,
        "--eval-set",
        eval_set,
        "--document",
        document,
        "--db-path",
        db_path,
        *extra,
    ]


@pytest.fixture
def no_network(monkeypatch):
    def _blocked(*args, **kwargs):
        raise AssertionError("network access attempted on the default offline path")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)


@pytest.fixture
def baseline(tmp_path):
    db_path = tmp_path / "calibration.sqlite3"
    init_db(db_path)
    bundle = load_case_bundle("case_01_low_risk_low_load_low_budget")
    profile = next(v.input for v in bundle.variants if v.variant_id == "default")
    save_company_profile(db_path, profile)
    snapshot = build_catalog_snapshot(
        TEST_CATALOG_ROOT,
        snapshot_id="stage7-cli-snapshot",
        created_at=SNAPSHOT_AT,
        trace_id=profile.trace_id,
    )
    record = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=snapshot
    )
    protocol = calib.make_protocol()
    eval_set = calib.make_eval_set()
    return {
        "tmp_path": tmp_path,
        "db_path": db_path,
        "baseline_report_id": record["report_id"],
        "protocol": protocol,
        "eval_set": eval_set,
        "protocol_file": _write(
            tmp_path, "protocol.json", protocol.model_dump(mode="json")
        ),
        "eval_file": _write(tmp_path, "eval_set.json", eval_set.model_dump(mode="json")),
        "mapping_file": _write(tmp_path, "mapping.json", calib.mapping_payload()),
        "estimates_file": _write(
            tmp_path,
            "estimates.json",
            {name: value.model_dump(mode="json") for name, value in calib.baseline_estimates().items()},
        ),
    }


# ---------------------------------------------------------------------------
# validate-protocol / validate-eval-set
# ---------------------------------------------------------------------------
def test_validate_protocol_ok(tmp_path, capsys):
    protocol_file = _protocol_file(tmp_path)
    code, out, err = _invoke(capsys, "validate-protocol", "--protocol", protocol_file)
    assert code == EXIT_OK
    assert err == ""
    data = _out_json(out)
    assert data["valid"] is True
    assert data["kind"] == "protocol"
    assert data["protocol_id"] == "proto-1"
    assert data["protocol_version"] == "1.0.0"
    assert data["candidate_ids"] == ["cand-1"]
    assert data["eval_set_id"] == "eval-1"
    assert data["eval_set_version"] == "1.0.0"
    assert data["concurrency"] == 1
    assert data["pass_rule_count"] == 1


def test_validate_protocol_invalid_schema_returns_structured_error(tmp_path, capsys):
    payload = calib.protocol_payload()
    payload["load"]["concurrency"] = 0
    protocol_file = _write(tmp_path, "bad_protocol.json", payload)
    code, out, err = _invoke(capsys, "validate-protocol", "--protocol", protocol_file)
    assert code == EXIT_ERROR
    assert out == ""
    error = _err_json(err)["error"]
    assert error["code"] in ("schema_validation_failed", "invalid_input")
    assert error["command"] == "validate-protocol"
    assert "Traceback" not in err


def test_validate_protocol_missing_file(tmp_path, capsys):
    code, out, err = _invoke(
        capsys, "validate-protocol", "--protocol", tmp_path / "nope.json"
    )
    assert code == EXIT_ERROR
    assert out == ""
    error = _err_json(err)["error"]
    assert error["code"] == "file_not_found"
    # Local paths are never echoed: they are redacted to a placeholder.
    assert error["path"] == "[redacted_path]"
    assert "nope.json" not in err


def test_validate_eval_set_without_protocol(tmp_path, capsys):
    eval_file = _eval_file(tmp_path)
    code, out, err = _invoke(capsys, "validate-eval-set", "--eval-set", eval_file)
    assert code == EXIT_OK
    assert err == ""
    data = _out_json(out)
    assert data["valid"] is True
    assert data["kind"] == "eval_set"
    assert data["eval_set_id"] == "eval-1"
    assert data["eval_set_version"] == "1.0.0"
    assert data["question_count"] == 1
    assert data["protocol_checked"] is False
    assert data["content_digest"] == eval_set_content_digest(calib.make_eval_set())


def test_validate_eval_set_against_protocol_ok(tmp_path, capsys):
    eval_file = _eval_file(tmp_path)
    protocol_file = _protocol_file(tmp_path)
    code, out, err = _invoke(
        capsys,
        "validate-eval-set",
        "--eval-set",
        eval_file,
        "--protocol",
        protocol_file,
    )
    assert code == EXIT_OK
    data = _out_json(out)
    assert data["protocol_checked"] is True
    assert data["protocol_id"] == "proto-1"


def test_validate_eval_set_against_protocol_version_mismatch(tmp_path, capsys):
    eval_set = calib.make_eval_set()
    mismatched = eval_set.model_copy(update={"eval_set_version": "2.0.0"})
    eval_file = _write(tmp_path, "eval_mismatch.json", mismatched.model_dump(mode="json"))
    protocol_file = _protocol_file(tmp_path)
    code, out, err = _invoke(
        capsys,
        "validate-eval-set",
        "--eval-set",
        eval_file,
        "--protocol",
        protocol_file,
    )
    assert code == EXIT_ERROR
    assert out == ""
    error = _err_json(err)["error"]
    assert error["code"] == "eval_set_version_mismatch"
    assert error["command"] == "validate-eval-set"


# ---------------------------------------------------------------------------
# run: local simulated adapter
# ---------------------------------------------------------------------------
def test_run_simulated_default_succeeds_and_persists(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"

    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--run-id",
            "run-cli-sim",
            "--trace-id",
            "trace-cli-sim",
        ),
    )
    assert code == EXIT_OK, err
    assert err == ""
    data = _out_json(out)
    assert data["run_id"] == "run-cli-sim"
    assert data["trace_id"] == "trace-cli-sim"
    assert data["status"] == "complete"
    assert data["outcome"] == "pass"
    assert data["origin"] == "simulated"
    assert data["simulated"] is True
    assert data["stored"] is True
    assert data["requests_planned"] == 1
    assert data["requests_completed"] == 1
    assert data["observations_recorded"] == 1
    assert data["limit_reasons"] == []
    assert "simulated" in data["simulated_notice"].lower()
    assert data["verdict"]["outcome"] == "pass"
    assert data["aggregate_result"]["protocol_id"] == "proto-1"
    # Simulated results stay visible as simulated in the store as well.
    run = get_run(db_path, "run-cli-sim")
    assert run is not None
    assert run["origin"] == "simulated"
    assert run["simulated"] is True
    assert run["status"] == "complete"
    assert run["trace_id"] == "trace-cli-sim"


def test_run_uses_safe_default_limits_and_never_exceeds_them(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, _ = _invoke(
        capsys,
        *_run_args(protocol_file, eval_file, db_path, "--run-id", "run-limits"),
    )
    assert code == EXIT_OK
    data = _out_json(out)
    limits = data["metric_metadata"]["limits"]
    assert limits["max_requests"] == 1
    assert limits["max_concurrency"] == 1
    assert limits["max_duration_seconds"] == DEFAULT_MAX_DURATION_SECONDS
    assert limits["max_cost"] is None
    assert limits["timeout_seconds"] is None
    assert data["metric_metadata"]["effective_concurrency"] == 1


def test_run_question_subset_is_partial(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path, question_ids=("q-1", "q-2"))
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--run-id",
            "run-subset",
            "--question-id",
            "q-1",
        ),
    )
    assert code == EXIT_NOT_PASSED, err
    data = _out_json(out)
    # The selected question completed, so the run status is complete, but it
    # only measured a subset: it is flagged and never exits as a full pass.
    assert data["status"] == "complete"
    assert data["outcome"] == "pass"
    assert data["requests_planned"] == 1
    assert data["requests_completed"] == 1
    assert "question_subset" in data["limit_reasons"]
    assert data["metric_metadata"]["question_subset"] is True
    assert data["metric_metadata"]["selected_question_ids"] == ["q-1"]
    run = get_run(db_path, "run-subset")
    assert run["status"] == "complete"
    assert "question_subset" in run["limit_reasons"]


def test_run_max_requests_cap_records_partial_without_faking_completion(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path, repeats=2)
    eval_file = _eval_file(tmp_path, question_ids=("q-1", "q-2"))
    db_path = tmp_path / "bench.sqlite3"
    code, out, _ = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--run-id",
            "run-capped",
            "--max-requests",
            "2",
        ),
    )
    assert code == EXIT_NOT_PASSED
    data = _out_json(out)
    assert data["status"] == "partial"
    assert data["requests_planned"] == 4
    assert data["requests_completed"] == 2
    assert data["observations_recorded"] == 2
    assert "max_requests_reached" in data["limit_reasons"]
    assert len(get_observations(db_path, "run-capped")) == 2
    run = get_run(db_path, "run-capped")
    assert run["status"] == "partial"
    assert run["requests_planned"] == 4


def test_run_high_load_requires_explicit_flag(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--max-requests",
            str(SAFE_MAX_REQUESTS + 1),
        ),
    )
    assert code == EXIT_ERROR
    assert out == ""
    assert _err_json(err)["error"]["code"] == "high_load_requires_flag"
    assert not db_path.exists() or list_runs(db_path) == []


def test_run_high_load_requires_cost_cap(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--max-requests",
            str(SAFE_MAX_REQUESTS + 1),
            "--allow-high-load",
        ),
    )
    assert code == EXIT_ERROR
    assert _err_json(err)["error"]["code"] == "max_cost_required_for_high_load"
    assert not db_path.exists() or list_runs(db_path) == []


def test_run_cost_cap_requires_price_snapshot(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--max-requests",
            str(SAFE_MAX_REQUESTS + 1),
            "--allow-high-load",
            "--max-cost",
            "1.0",
        ),
    )
    assert code == EXIT_ERROR
    assert _err_json(err)["error"]["code"] == "price_snapshot_required_for_cost_limit"
    assert not db_path.exists() or list_runs(db_path) == []


def test_run_hard_cap_rejects_extreme_limits(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    price_file = _price_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--max-requests",
            "201",
            "--allow-high-load",
            "--max-cost",
            "1.0",
            "--price-snapshot",
            price_file,
        ),
    )
    assert code == EXIT_ERROR
    assert _err_json(err)["error"]["code"] == "limit_exceeds_hard_cap"
    assert not db_path.exists() or list_runs(db_path) == []


def test_run_cost_cap_stops_run_and_keeps_it_partial(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path, question_ids=("q-1", "q-2", "q-3"))
    price_file = _price_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--run-id",
            "run-cost",
            "--max-cost",
            "0.5",
            "--price-snapshot",
            price_file,
        ),
    )
    assert code == EXIT_NOT_PASSED, err
    data = _out_json(out)
    assert data["status"] == "partial"
    assert data["requests_planned"] == 3
    assert data["requests_completed"] == 2
    assert "max_cost_reached" in data["limit_reasons"]
    assert data["cost_spent_known"] == pytest.approx(0.8)
    assert data["metric_metadata"]["cost_limit"] == pytest.approx(0.5)
    cost = data["aggregate_result"]["cost"]
    assert cost["status"] == "computed"
    assert cost["total_cost"]["value"] == pytest.approx(0.8)
    assert cost["price_snapshot_id"] == "price-1"


def test_run_unknown_question_id_is_rejected_before_run_creation(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file, eval_file, db_path, "--question-id", "q-missing"
        ),
    )
    assert code == EXIT_ERROR
    assert _err_json(err)["error"]["code"] == "unknown_question"
    assert not db_path.exists() or list_runs(db_path) == []


def test_run_protocol_eval_identity_mismatch_is_rejected(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_set = calib.make_eval_set()
    mismatched = eval_set.model_copy(update={"eval_set_version": "2.0.0"})
    eval_file = _write(tmp_path, "eval_mismatch.json", mismatched.model_dump(mode="json"))
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys, *_run_args(protocol_file, eval_file, db_path, "--run-id", "run-bad")
    )
    assert code == EXIT_ERROR
    assert _err_json(err)["error"]["code"] == "eval_set_version_mismatch"
    assert not db_path.exists() or list_runs(db_path) == []


# ---------------------------------------------------------------------------
# run: external adapter is disabled by default and fails closed
# ---------------------------------------------------------------------------
def test_run_external_adapter_refused_without_authorization(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(protocol_file, eval_file, db_path, "--external", "--run-id", "run-ext"),
    )
    assert code == EXIT_ERROR
    assert out == ""
    assert _err_json(err)["error"]["code"] == "external_requires_authorization"
    assert not db_path.exists() or list_runs(db_path) == []


def test_run_external_adapter_refused_with_incomplete_authorization(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--external",
            "--authorize-external",
            "--authorized-by",
            "tester",
            "--run-id",
            "run-ext",
        ),
    )
    assert code == EXIT_ERROR
    assert _err_json(err)["error"]["code"] == "external_authorization_incomplete"
    assert not db_path.exists() or list_runs(db_path) == []


def test_run_external_authorized_but_unconfigured_fails_closed_without_network(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--external",
            "--authorize-external",
            "--authorized-by",
            "tester",
            "--authorization-ref",
            "CHG-1234",
            "--allow-network",
            "--run-id",
            "run-ext",
        ),
    )
    assert code == EXIT_ERROR
    assert out == ""
    assert _err_json(err)["error"]["code"] == "adapter_not_configured"
    assert not db_path.exists() or list_runs(db_path) == []


# ---------------------------------------------------------------------------
# import: external measured results, zero network
# ---------------------------------------------------------------------------
def test_import_external_measured_run_succeeds_and_hides_answer_bodies(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    document_file = _write(tmp_path, "doc.json", calib.external_document())
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_import_args(
            protocol_file, eval_file, document_file, db_path, "--run-id", "run-import"
        ),
    )
    assert code == EXIT_OK, err
    assert err == ""
    assert ANSWER_TEXT not in out
    data = _out_json(out)
    assert data["run_id"] == "run-import"
    assert data["origin"] == "external_real"
    assert data["simulated"] is False
    assert data["status"] == "complete"
    assert data["outcome"] == "pass"
    assert "simulated_notice" not in data
    run = get_run(db_path, "run-import")
    assert run["origin"] == "external_real"
    assert run["simulated"] is False
    stored = get_observations(db_path, "run-import")
    assert len(stored) == 1
    assert stored[0].observation.answer_text is None

    # Query by trace id: one run, no answer body in stdout.
    qcode, qout, qerr = _invoke(
        capsys,
        "query-run",
        "--trace-id",
        "trace-import-1",
        "--db-path",
        db_path,
    )
    assert qcode == EXIT_OK
    assert qerr == ""
    assert ANSWER_TEXT not in qout
    qdata = _out_json(qout)
    assert qdata["trace_id"] == "trace-import-1"
    assert qdata["run_count"] == 1
    assert qdata["runs"][0]["run_id"] == "run-import"


def test_import_simulated_document_is_marked_simulated(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    document = calib.external_document(
        import_id="import-sim",
        origin="simulated",
        probe_name="simulated-local",
        observations=[calib.external_observation(simulated=True)],
        notes=["simulated by local harness"],
    )
    document_file = _write(tmp_path, "doc_sim.json", document)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_import_args(
            protocol_file,
            eval_file,
            document_file,
            db_path,
            "--run-id",
            "run-sim-import",
        ),
    )
    assert code == EXIT_OK, err
    data = _out_json(out)
    assert data["origin"] == "simulated"
    assert data["simulated"] is True
    assert "simulated_notice" in data
    run = get_run(db_path, "run-sim-import")
    assert run["origin"] == "simulated"
    assert run["simulated"] is True
    assert run["probe_name"] == "simulated-local"


def test_import_rejects_simulated_results_marked_as_real(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    document = calib.external_document(
        observations=[calib.external_observation(simulated=True)]
    )
    document_file = _write(tmp_path, "doc_fake_real.json", document)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_import_args(
            protocol_file, eval_file, document_file, db_path, "--run-id", "run-fake"
        ),
    )
    assert code == EXIT_ERROR
    assert out == ""
    assert _err_json(err)["error"]["code"] == "simulated_marked_as_real"
    assert not db_path.exists() or list_runs(db_path) == []


def test_import_rejects_document_with_simulated_probe_name(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    document = calib.external_document(probe_name="simulated-local")
    document_file = _write(tmp_path, "doc_fake_probe.json", document)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_import_args(protocol_file, eval_file, document_file, db_path),
    )
    assert code == EXIT_ERROR
    error = _err_json(err)["error"]
    assert error["code"] in ("simulated_marked_as_real", "schema_validation_failed")
    assert not db_path.exists() or list_runs(db_path) == []


def test_import_rejects_missing_document_file(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_import_args(
            protocol_file, eval_file, tmp_path / "missing.json", db_path
        ),
    )
    assert code == EXIT_ERROR
    assert out == ""
    assert _err_json(err)["error"]["code"] == "file_not_found"
    assert not db_path.exists() or list_runs(db_path) == []


def test_import_rejects_malformed_json_document(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    bad = tmp_path / "bad.json"
    bad.write_text('{"import_id": "x", "import_id": "y"}', encoding="utf-8")
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys, *_import_args(protocol_file, eval_file, bad, db_path)
    )
    assert code == EXIT_ERROR
    assert _err_json(err)["error"]["code"] in ("duplicate_key", "invalid_json", "schema_validation_failed")
    assert not db_path.exists() or list_runs(db_path) == []


def test_import_rejects_protocol_identity_mismatch(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    document = calib.external_document(protocol_version="9.9.9")
    document_file = _write(tmp_path, "doc_bad_version.json", document)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_import_args(
            protocol_file, eval_file, document_file, db_path, "--run-id", "run-bad"
        ),
    )
    assert code == EXIT_ERROR
    assert out == ""
    assert _err_json(err)["error"]["code"] == "protocol_mismatch"
    assert not db_path.exists() or list_runs(db_path) == []


def test_import_rejects_secrets_without_echoing_them(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    secret = "sk-cli-abcdef1234567890"
    document = calib.external_document(
        observations=[
            calib.external_observation(metadata={"api_key": secret})
        ]
    )
    document_file = _write(tmp_path, "doc_secret.json", document)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys, *_import_args(protocol_file, eval_file, document_file, db_path)
    )
    assert code == EXIT_ERROR
    assert out == ""
    error = _err_json(err)["error"]
    assert error["code"] == "sensitive_material"
    assert secret not in err
    assert secret not in out
    assert ANSWER_TEXT not in err
    assert not db_path.exists() or list_runs(db_path) == []


def test_import_rejects_cookie_material(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    document = calib.external_document(
        observations=[
            calib.external_observation(metadata={"cookie": "sessionid=abc"})
        ]
    )
    document_file = _write(tmp_path, "doc_cookie.json", document)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys, *_import_args(protocol_file, eval_file, document_file, db_path)
    )
    assert code == EXIT_ERROR
    assert _err_json(err)["error"]["code"] == "sensitive_material"
    assert "sessionid=abc" not in err
    assert not db_path.exists() or list_runs(db_path) == []


def test_import_can_compute_cost_from_price_snapshot(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    document_file = _write(tmp_path, "doc.json", calib.external_document())
    price_file = _price_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_import_args(
            protocol_file,
            eval_file,
            document_file,
            db_path,
            "--run-id",
            "run-import-price",
            "--price-snapshot",
            price_file,
        ),
    )
    assert code == EXIT_OK, err
    data = _out_json(out)
    cost = data["aggregate_result"]["cost"]
    assert cost["status"] == "computed"
    assert cost["price_snapshot_id"] == "price-1"
    assert cost["total_cost"]["value"] == pytest.approx(0.4)
    assert "simulated_notice" not in data


def test_import_without_price_snapshot_leaves_cost_not_configured(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    document_file = _write(tmp_path, "doc.json", calib.external_document())
    db_path = tmp_path / "bench.sqlite3"
    code, out, err = _invoke(
        capsys,
        *_import_args(
            protocol_file, eval_file, document_file, db_path, "--run-id", "run-no-price"
        ),
    )
    assert code == EXIT_OK, err
    cost = _out_json(out)["aggregate_result"]["cost"]
    assert cost["status"] == "not_configured"
    assert cost["total_cost"] is None
    assert cost["cost_per_request"] is None


# ---------------------------------------------------------------------------
# query-run
# ---------------------------------------------------------------------------
def test_query_run_by_id_returns_identity_aggregate_and_events(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    _invoke(
        capsys,
        *_run_args(
            protocol_file, eval_file, db_path, "--run-id", "run-q", "--trace-id", "trace-q"
        ),
    )
    code, out, err = _invoke(
        capsys, "query-run", "--run-id", "run-q", "--db-path", db_path
    )
    assert code == EXIT_OK
    assert err == ""
    data = _out_json(out)
    assert data["run"]["run_id"] == "run-q"
    assert data["run"]["trace_id"] == "trace-q"
    assert data["run"]["origin"] == "simulated"
    assert data["run"]["simulated"] is True
    assert data["run"]["manifest"]["run_id"] == "run-q"
    assert data["aggregate"]["aggregate"]["success_rate"]["value"] == pytest.approx(
        1.0
    )
    assert data["verdict"]["outcome"] == "pass"
    assert data["observations"]["count"] == 1
    assert data["observations"]["simulated"] is True
    assert data["observations"]["all_observations_simulated"] is True
    assert data["observations"]["outcome_counts"] == {"success": 1}
    assert data["snapshots_present"]["protocol_snapshot"] is True
    assert isinstance(data["events"], list) and data["events"]
    events = [event["event_type"] for event in data["events"]]
    assert "status" in events
    assert "progress" in events
    assert all(isinstance(event, dict) for event in data["events"])


def test_query_run_unknown_id_returns_structured_error(tmp_path, capsys):
    db_path = tmp_path / "empty.sqlite3"
    code, out, err = _invoke(
        capsys, "query-run", "--run-id", "run-missing", "--db-path", db_path
    )
    assert code == EXIT_ERROR
    assert out == ""
    error = _err_json(err)["error"]
    assert error["code"] == "run_not_found"
    assert error["run_id"] == "run-missing"


def test_query_run_unknown_trace_returns_structured_error(tmp_path, capsys):
    db_path = tmp_path / "empty.sqlite3"
    code, out, err = _invoke(
        capsys, "query-run", "--trace-id", "trace-none", "--db-path", db_path
    )
    assert code == EXIT_ERROR
    error = _err_json(err)["error"]
    assert error["code"] == "run_not_found"
    assert error["trace_id"] == "trace-none"


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------
def test_compare_runs_of_same_protocol_are_comparable(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    for run_id in ("run-a", "run-b"):
        code, _, _ = _invoke(
            capsys,
            *_run_args(protocol_file, eval_file, db_path, "--run-id", run_id),
        )
        assert code == EXIT_OK
    code, out, err = _invoke(
        capsys,
        "compare",
        "--run-id-a",
        "run-a",
        "--run-id-b",
        "run-b",
        "--db-path",
        db_path,
    )
    assert code == EXIT_OK, err
    data = _out_json(out)
    assert data["comparable"] is True
    assert data["reasons"] == []
    assert data["identity"]["same_protocol"] is True
    assert data["identity"]["same_eval_set"] is True
    assert data["identity"]["same_candidate"] is True
    assert data["identity"]["same_origin"] is True
    assert data["identity"]["same_status"] is True
    assert data["left"]["run_id"] == "run-a"
    assert data["right"]["run_id"] == "run-b"


def test_compare_partial_runs_are_not_comparable(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path, question_ids=("q-1", "q-2"))
    db_path = tmp_path / "bench.sqlite3"
    _invoke(
        capsys, *_run_args(protocol_file, eval_file, db_path, "--run-id", "run-full")
    )
    code, _, _ = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--run-id",
            "run-part",
            "--question-id",
            "q-1",
        ),
    )
    assert code == EXIT_NOT_PASSED
    code, _, _ = _invoke(
        capsys,
        *_run_args(
            protocol_file,
            eval_file,
            db_path,
            "--run-id",
            "run-capped",
            "--max-requests",
            "1",
        ),
    )
    assert code == EXIT_NOT_PASSED

    # Subset run: status is complete but only part of the eval set was measured.
    code, out, err = _invoke(
        capsys,
        "compare",
        "--run-id-a",
        "run-full",
        "--run-id-b",
        "run-part",
        "--db-path",
        db_path,
    )
    assert code == EXIT_NOT_PASSED
    data = _out_json(out)
    assert data["comparable"] is False
    codes = {reason["code"] for reason in data["reasons"]}
    assert "run_question_subset" in codes
    assert data["identity"]["same_status"] is True
    assert data["identity"]["same_protocol"] is True

    # Interrupted / capped run: not complete at all.
    code, out, err = _invoke(
        capsys,
        "compare",
        "--run-id-a",
        "run-full",
        "--run-id-b",
        "run-capped",
        "--db-path",
        db_path,
    )
    assert code == EXIT_NOT_PASSED
    data = _out_json(out)
    assert data["comparable"] is False
    codes = {reason["code"] for reason in data["reasons"]}
    assert "run_not_complete" in codes
    assert data["identity"]["same_status"] is False


def test_compare_simulated_and_external_runs_is_not_comparable(
    tmp_path, capsys, no_network
):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    document_file = _write(tmp_path, "doc.json", calib.external_document())
    db_path = tmp_path / "bench.sqlite3"
    _invoke(
        capsys, *_run_args(protocol_file, eval_file, db_path, "--run-id", "run-sim")
    )
    code, _, err = _invoke(
        capsys,
        *_import_args(
            protocol_file, eval_file, document_file, db_path, "--run-id", "run-real"
        ),
    )
    assert code == EXIT_OK, err
    code, out, err = _invoke(
        capsys,
        "compare",
        "--run-id-a",
        "run-sim",
        "--run-id-b",
        "run-real",
        "--db-path",
        db_path,
    )
    assert code == EXIT_NOT_PASSED
    data = _out_json(out)
    assert data["comparable"] is False
    codes = {reason["code"] for reason in data["reasons"]}
    assert "origin_mismatch" in codes
    assert data["identity"]["same_origin"] is False


def test_compare_protocol_version_mismatch_is_not_comparable(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    protocol_payload = calib.make_protocol().model_dump(mode="json")
    protocol_payload["protocol_version"] = "1.0.1"
    protocol_v2_file = _write(tmp_path, "protocol_v2.json", protocol_payload)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    _invoke(
        capsys, *_run_args(protocol_file, eval_file, db_path, "--run-id", "run-v1")
    )
    code, _, err = _invoke(
        capsys, *_run_args(protocol_v2_file, eval_file, db_path, "--run-id", "run-v2")
    )
    assert code == EXIT_OK, err
    code, out, err = _invoke(
        capsys,
        "compare",
        "--run-id-a",
        "run-v1",
        "--run-id-b",
        "run-v2",
        "--db-path",
        db_path,
    )
    assert code == EXIT_NOT_PASSED
    data = _out_json(out)
    assert data["comparable"] is False
    codes = {reason["code"] for reason in data["reasons"]}
    assert "protocol_version_mismatch" in codes
    assert data["identity"]["same_protocol"] is False


def test_compare_unknown_run_returns_error(tmp_path, capsys, no_network):
    protocol_file = _protocol_file(tmp_path)
    eval_file = _eval_file(tmp_path)
    db_path = tmp_path / "bench.sqlite3"
    _invoke(capsys, *_run_args(protocol_file, eval_file, db_path, "--run-id", "run-only"))
    code, out, err = _invoke(
        capsys,
        "compare",
        "--run-id-a",
        "run-only",
        "--run-id-b",
        "run-none",
        "--db-path",
        db_path,
    )
    assert code == EXIT_ERROR
    error = _err_json(err)["error"]
    assert error["code"] == "run_not_found"
    assert error["run_id"] == "run-none"


# ---------------------------------------------------------------------------
# calibrate
# ---------------------------------------------------------------------------
def test_calibrate_cli_applies_qualified_external_run(baseline, capsys, no_network):
    tmp_path = baseline["tmp_path"]
    db_path = baseline["db_path"]
    document_file = _write(tmp_path, "doc.json", calib.external_document())
    code, _, err = _invoke(
        capsys,
        *_import_args(
            baseline["protocol_file"],
            baseline["eval_file"],
            document_file,
            db_path,
            "--run-id",
            "run-cal-cli",
        ),
    )
    assert code == EXIT_OK, err
    code, out, err = _invoke(
        capsys,
        "calibrate",
        "--mapping",
        baseline["mapping_file"],
        "--protocol",
        baseline["protocol_file"],
        "--eval-set",
        baseline["eval_file"],
        "--run-id",
        "run-cal-cli",
        "--baseline-report-id",
        baseline["baseline_report_id"],
        "--baseline-estimates",
        baseline["estimates_file"],
        "--target-template-id",
        "lightweight_api",
        "--score-targets",
        json.dumps({calib.LATENCY_FIELD: 100.0, "quality": 2.0}),
        "--created-at",
        "2026-12-16T01:00:00Z",
        "--version-id",
        "calver-cli-1",
        "--db-path",
        db_path,
    )
    assert code == EXIT_OK, err
    data = _out_json(out)
    assert data["status"] == "calibrated"
    assert data["run_id"] == "run-cal-cli"
    assert data["trace_id"] == "trace-import-1"
    assert data["version"]["version_id"] == "calver-cli-1"
    assert data["version"]["status"] == "calibrated"
    assert data["version"]["baseline_report_id"] == baseline["baseline_report_id"]
    assert set(data["version"]["applied_fields"]) == {
        calib.LATENCY_FIELD,
        calib.QUALITY_FIELD,
    }
    assert data["recalculation"] is not None
    assert data["recalculation"]["new_report_id"] != baseline["baseline_report_id"]
    assert data["reasons"] == []
    assert len(data["records"]) == 2

    # Re-applying the same version id fails closed (append-only versions).
    code, out, err = _invoke(
        capsys,
        "calibrate",
        "--mapping",
        baseline["mapping_file"],
        "--protocol",
        baseline["protocol_file"],
        "--run-id",
        "run-cal-cli",
        "--baseline-report-id",
        baseline["baseline_report_id"],
        "--baseline-estimates",
        baseline["estimates_file"],
        "--created-at",
        "2026-12-16T01:00:00Z",
        "--version-id",
        "calver-cli-1",
        "--db-path",
        db_path,
    )
    assert code == EXIT_ERROR
    assert _err_json(err)["error"]["code"] in (
        "version_exists",
        "calibration_version_exists",
        "duplicate_version",
    )


def test_calibrate_cli_refuses_simulated_run_with_needs_new_test(
    baseline, capsys, no_network
):
    tmp_path = baseline["tmp_path"]
    db_path = baseline["db_path"]
    document = calib.external_document(
        import_id="import-sim-cal",
        origin="simulated",
        probe_name="simulated-local",
        observations=[calib.external_observation(simulated=True)],
    )
    document_file = _write(tmp_path, "doc_sim.json", document)
    code, _, err = _invoke(
        capsys,
        *_import_args(
            baseline["protocol_file"],
            baseline["eval_file"],
            document_file,
            db_path,
            "--run-id",
            "run-cal-sim",
        ),
    )
    assert code == EXIT_OK, err
    code, out, err = _invoke(
        capsys,
        "calibrate",
        "--mapping",
        baseline["mapping_file"],
        "--protocol",
        baseline["protocol_file"],
        "--run-id",
        "run-cal-sim",
        "--baseline-report-id",
        baseline["baseline_report_id"],
        "--baseline-estimates",
        baseline["estimates_file"],
        "--created-at",
        "2026-12-16T01:00:00Z",
        "--version-id",
        "calver-sim",
        "--db-path",
        db_path,
    )
    assert code == EXIT_NOT_PASSED
    assert err == ""
    data = _out_json(out)
    assert data["status"] == "needs_new_test"
    assert data["version"]["applied_fields"] == []
    assert data["recalculation"] is None
    codes = {reason["code"] for reason in data["reasons"]}
    assert "simulated_origin" in codes
    assert data["version"]["status"] == "needs_new_test"


def test_calibrate_cli_unknown_run_returns_error(baseline, capsys, no_network):
    code, out, err = _invoke(
        capsys,
        "calibrate",
        "--mapping",
        baseline["mapping_file"],
        "--protocol",
        baseline["protocol_file"],
        "--run-id",
        "run-missing",
        "--baseline-report-id",
        baseline["baseline_report_id"],
        "--baseline-estimates",
        baseline["estimates_file"],
        "--db-path",
        baseline["db_path"],
    )
    assert code == EXIT_ERROR
    error = _err_json(err)["error"]
    assert error["code"] == "run_not_found"
    assert error["run_id"] == "run-missing"


# ---------------------------------------------------------------------------
# Entry point / argparse
# ---------------------------------------------------------------------------
def test_main_returns_2_for_missing_arguments(capsys):
    code = main(["validate-protocol"])
    captured = capsys.readouterr()
    assert code == 2
    assert "usage:" in captured.err


def test_main_returns_2_for_unknown_command(capsys):
    code = main(["no-such-command"])
    captured = capsys.readouterr()
    assert code == 2
    assert "invalid choice" in captured.err or "usage:" in captured.err


def test_module_entrypoint_runs_in_subprocess(tmp_path):
    protocol_file = _protocol_file(tmp_path)
    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            "app.cli.benchmark",
            "validate-protocol",
            "--protocol",
            str(protocol_file),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert completed.returncode == EXIT_OK, completed.stderr
    data = json.loads(completed.stdout)
    assert data["valid"] is True
    assert data["protocol_id"] == "proto-1"
