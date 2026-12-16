"""Schema export tests for the three public output/input contracts (T3).

The checked-in ``contracts/*.schema.json`` files must be byte-for-byte the
deterministic serialisation of the runtime Pydantic models.  These tests also
exercise the export script's write / check / drift behaviour.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from app.schemas.company_profile import (
    COMPANY_PROFILE_SCHEMA_ID,
    export_company_profile_schema,
)
from app.schemas.recommendation import (
    RECOMMENDATION_SCHEMA_ID,
    export_recommendation_schema,
)
from app.schemas.report import REPORT_SCHEMA_ID, export_report_schema
from scripts import export_contracts as ec


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONTRACTS_DIR = PROJECT_ROOT / "contracts"
EXPECTED_IDS = {
    "company_profile": COMPANY_PROFILE_SCHEMA_ID,
    "recommendation": RECOMMENDATION_SCHEMA_ID,
    "report": REPORT_SCHEMA_ID,
}


@pytest.mark.parametrize("name", ec.CONTRACT_NAMES)
def test_checked_in_schema_matches_runtime_models(name):
    path = CONTRACTS_DIR / f"{name}.schema.json"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert text == ec.render_contract(name)
    schema = json.loads(text)
    assert schema == ec.export_contract(name)
    assert schema["$id"] == EXPECTED_IDS[name]


@pytest.mark.parametrize("name", ec.CONTRACT_NAMES)
def test_checked_in_schema_uses_the_expected_exporter(name):
    exporter = {
        "company_profile": export_company_profile_schema,
        "recommendation": export_recommendation_schema,
        "report": export_report_schema,
    }[name]
    assert ec.export_contract(name) == exporter()
    assert ec.render_contract(name) == (
        json.dumps(exporter(), ensure_ascii=False, indent=2) + "\n"
    )


def test_registry_is_stable_and_default_stays_company_profile():
    assert ec.CONTRACT_NAMES == ("company_profile", "recommendation", "report")
    assert ec.DEFAULT_CONTRACT == "company_profile"
    assert ec.DEFAULT_OUTPUT == CONTRACTS_DIR / "company_profile.schema.json"
    for name in ec.CONTRACT_NAMES:
        assert ec.default_output_for(name) == CONTRACTS_DIR / f"{name}.schema.json"
        assert ec.default_output_for(name).is_file()


def test_legacy_t2_invocations_still_check_company_profile(capsys):
    assert ec.main(["--check"]) == 0
    output = capsys.readouterr().out
    assert "company_profile.schema.json" in output
    assert "OK " in output
    capsys.readouterr()
    # Legacy default generation path used by T2: --output alone means the
    # company_profile contract.
    assert ec.main(["--contract", "company_profile", "--check"]) == 0
    assert ec.main(["--contract", "all", "--check"]) == 0
    output = capsys.readouterr().out
    assert output.count("OK ") >= 3
    for name in ec.CONTRACT_NAMES:
        assert f"{name}.schema.json" in output


@pytest.mark.parametrize("name", ec.CONTRACT_NAMES)
def test_contract_check_succeeds(name, capsys):
    assert ec.main(["--contract", name, "--check"]) == 0
    assert capsys.readouterr().out.startswith("OK ")


def test_all_contracts_write_and_check_use_contracts_dir(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ec, "CONTRACTS_DIR", tmp_path)
    assert ec.main(["--contract", "all"]) == 0
    capsys.readouterr()
    for name in ec.CONTRACT_NAMES:
        target = tmp_path / f"{name}.schema.json"
        assert target.is_file()
        assert target.read_bytes() == ec.render_contract(name).encode("utf-8")
    assert ec.main(["--contract", "all", "--check"]) == 0
    capsys.readouterr()
    # A drifted file is reported and makes the whole check fail.
    target = tmp_path / "recommendation.schema.json"
    target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert ec.main(["--contract", "all", "--check"]) == 1
    captured = capsys.readouterr()
    assert "DRIFT" in captured.err
    assert "report.schema.json" in captured.out


@pytest.mark.parametrize("name", ec.CONTRACT_NAMES)
def test_single_contract_explicit_output_and_idempotent_write(tmp_path, name, capsys):
    target = tmp_path / "nested" / f"{name}.schema.json"
    assert ec.main(["--contract", name, "--output", str(target)]) == 0
    first = target.read_bytes()
    assert first == ec.render_contract(name).encode("utf-8")
    capsys.readouterr()
    assert ec.main(["--contract", name, "--output", str(target)]) == 0
    second = target.read_bytes()
    assert second == first
    assert ec.main(["--contract", name, "--output", str(target), "--check"]) == 0
    assert "OK " in capsys.readouterr().out
    # No temporary files are left behind by the atomic write.
    assert [path.name for path in target.parent.iterdir()] == [target.name]


@pytest.mark.parametrize("name", ec.CONTRACT_NAMES)
def test_check_detects_drift_missing_file_and_never_writes(tmp_path, name, capsys):
    target = tmp_path / f"{name}.schema.json"
    assert ec.main(["--contract", name, "--output", str(target)]) == 0
    capsys.readouterr()
    original = target.read_text(encoding="utf-8")
    drifted = original.replace('"$id"', '"$id" ', 1)
    assert drifted != original
    target.write_text(drifted, encoding="utf-8")
    assert ec.main(["--contract", name, "--output", str(target), "--check"]) == 1
    captured = capsys.readouterr()
    assert "DRIFT" in captured.err
    assert target.read_text(encoding="utf-8") == drifted
    target.unlink()
    assert ec.main(["--contract", name, "--output", str(target), "--check"]) == 1
    captured = capsys.readouterr()
    assert "MISSING" in captured.err
    assert not target.exists()


def test_check_does_not_touch_checked_in_files(monkeypatch, capsys):
    monkeypatch.setattr(ec, "CONTRACTS_DIR", CONTRACTS_DIR)
    before = {
        name: (CONTRACTS_DIR / f"{name}.schema.json").read_bytes()
        for name in ec.CONTRACT_NAMES
    }
    assert ec.main(["--contract", "all", "--check"]) == 0
    capsys.readouterr()
    after = {
        name: (CONTRACTS_DIR / f"{name}.schema.json").read_bytes()
        for name in ec.CONTRACT_NAMES
    }
    assert before == after


def test_contract_all_with_output_is_a_usage_error(tmp_path, capsys):
    target = tmp_path / "should_not_exist.json"
    with pytest.raises(SystemExit) as excinfo:
        ec.main(["--contract", "all", "--output", str(target)])
    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert "--output cannot be combined with --contract all" in captured.err
    assert not target.exists()


def test_unknown_contract_and_unknown_argument_are_rejected(tmp_path, capsys):
    with pytest.raises(KeyError):
        ec.export_contract("unknown")
    with pytest.raises(KeyError):
        ec.render_contract("unknown")
    with pytest.raises(KeyError):
        ec.default_output_for("unknown")
    with pytest.raises(SystemExit) as excinfo:
        ec.main(["--contract", "unknown"])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        ec.main(["--definitely-not-an-option"])
    assert excinfo.value.code == 2
    capsys.readouterr()


def test_write_schema_creates_parent_directories_and_replaces_atomically(tmp_path):
    target = tmp_path / "a" / "b" / "schema.json"
    ec.write_schema(target, "first\n")
    assert target.read_text(encoding="utf-8") == "first\n"
    ec.write_schema(target, "second\n")
    assert target.read_text(encoding="utf-8") == "second\n"
    assert [path.name for path in target.parent.iterdir()] == ["schema.json"]


def test_render_is_deterministic_utf8_lf_and_untouched_by_calls():
    for name in ec.CONTRACT_NAMES:
        first = ec.render_contract(name)
        second = ec.render_contract(name)
        assert first == second
        assert first.endswith("\n") and not first.endswith("\n\n")
        assert "\r" not in first
        assert all(not line.endswith(" ") for line in first.splitlines())
        # Non-ASCII text is written as UTF-8, not \uXXXX escapes.
        assert "\\u" not in first or "\\u" in json.dumps(
            json.loads(first), ensure_ascii=False, indent=2
        )
        assert json.loads(first) == ec.export_contract(name)


@pytest.mark.parametrize("name", ec.CONTRACT_NAMES)
def test_all_schemas_are_valid_draft_2020_12(name):
    schema = ec.export_contract(name)
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == EXPECTED_IDS[name]
    assert schema["x-schema-version"] == "1.0.0"
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert "x-semantics" in schema
    assert "required" in schema


def test_schema_ids_are_unique_and_registered():
    ids = [ec.export_contract(name)["$id"] for name in ec.CONTRACT_NAMES]
    assert len(ids) == len(set(ids)) == 3
    assert set(ids) == set(EXPECTED_IDS.values())
    for name in ec.CONTRACT_NAMES:
        assert ec.export_contract(name)["$id"] == EXPECTED_IDS[name]


def test_cli_subprocess_check_succeeds():
    result = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "export_contracts.py"),
            "--contract",
            "all",
            "--check",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("OK ") >= 3


def test_regenerated_files_are_identical_to_checked_in_files(tmp_path, monkeypatch):
    monkeypatch.setattr(ec, "CONTRACTS_DIR", tmp_path)
    assert ec.main(["--contract", "all"]) == 0
    for name in ec.CONTRACT_NAMES:
        checked_in = CONTRACTS_DIR / f"{name}.schema.json"
        regenerated = tmp_path / f"{name}.schema.json"
        assert checked_in.read_bytes() == regenerated.read_bytes()
        assert checked_in.read_bytes() == ec.render_contract(name).encode("utf-8")
