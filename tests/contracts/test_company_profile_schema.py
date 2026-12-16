"""Contract tests for the generated CompanyProfile JSON Schema.

These tests verify that:

* the checked-in ``contracts/company_profile.schema.json`` is generated from the
  runtime Pydantic models (no hand-maintained second schema);
* the schema is deterministic and the export script supports idempotent
  generation plus a drift-detecting ``--check`` mode;
* every field carries ``x-ui`` metadata and appendix A.2-A.8 is fully covered
  with no missing or extra field;
* real fixture inputs validate against the schema with ``jsonschema`` and
  structurally invalid inputs are rejected by the schema itself.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from app.schemas.common import CONTRACT_SCHEMA_VERSION
from app.schemas.company_profile import (
    COMPANY_PROFILE_SCHEMA_ID,
    CompanyProfile,
    export_company_profile_schema,
)
from scripts.export_contracts import main, render_schema

ROOT = Path(__file__).resolve().parents[2]
PLAN_PATH = ROOT / "RAG_Planner开发计划.md"
SCHEMA_PATH = ROOT / "contracts" / "company_profile.schema.json"
PROFILES_DIR = ROOT / "tests" / "fixtures" / "profiles"

# Heading -> number of rows in the appendix table. Guards the plan parser
# against accidentally reading the wrong table.
APPENDIX_ROW_COUNTS = {
    "A.2": 8,
    "A.3": 11,
    "A.4": 10,
    "A.5": 17,
    "A.6": 17,
    "A.7": 8,
    "A.8": 8,
}

GROUP_STEPS = {
    "分组: project": 1,
    "分组: documents": 2,
    "分组: workload": 3,
    "分组: security": 4,
    "分组: deployment": 5,
    "分组: budget_preferences": 6,
    "分组: sample": 7,
    "设备分组结构": 5,
}

REQUIRED_UI_KEYS = {
    "step",
    "step_title",
    "control",
    "required",
    "required_when",
    "show_when",
    "unit",
    "allowed_range",
    "presets",
    "supports_custom",
    "unknown_handling",
    "appendix_ref",
    "label",
}

# Conditional fields that must carry an explicit UI condition (not a required
# default) so the UI can show/hide them.
CONDITIONAL_FIELDS = {
    "project.existing_rag_system": {"required_when", "show_when"},
    "documents.page_count_range": {"required_when", "show_when"},
    "documents.file_count_range": {"required_when", "show_when"},
    "documents.file_formats_other": {"required_when", "show_when"},
    "workload.peak_hours": {"required_when", "show_when"},
    "workload.fixed_periods": {"required_when", "show_when"},
    "workload.custom_answer_length_chars": {"required_when", "show_when"},
    "security.business_system_types": {"required_when", "show_when"},
    "security.external_service_regions": {"required_when", "show_when"},
    "deployment.cloud_platform_region": {"show_when"},
    "deployment.servers[].custom_utilization_ratio": {"required_when", "show_when"},
    "budget_preferences.currency_other": {"required_when", "show_when"},
}

REQUIRED_CONFLICT_CODES = {
    "data_egress_public_api_conflict",
    "external_service_not_allowed_conflict",
    "acl_prefilter_conflict",
    "high_risk_safeguards_conflict",
}
REQUIRED_CONFIRMATION_CODES = {"unknown_data_boundary_public_api_confirmation"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _load_fixture(name: str) -> dict[str, Any]:
    return json.loads((PROFILES_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _parse_appendix_fields() -> dict[str, list[str]]:
    """Read appendix A.2-A.8 field names from the plan's markdown tables."""
    lines = PLAN_PATH.read_text(encoding="utf-8").splitlines()
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        heading = re.match(r"^###\s+(A\.\d+)\b", line)
        if heading:
            key = heading.group(1)
            current = key if key in APPENDIX_ROW_COUNTS else None
            if current is not None:
                sections[current] = []
            continue
        if line.startswith("## ") or line.startswith("### "):
            current = None
            continue
        if current is None or not line.startswith("|"):
            continue
        first_cell = line.split("|")[1].strip()
        if not first_cell or first_cell == "字段" or set(first_cell) <= {"-", ":"}:
            continue
        sections[current].append(first_cell)
    return sections


def _resolve(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    """Independent resolver for $ref and nullable anyOf wrappers."""
    resolved = dict(node)
    ref = resolved.get("$ref")
    if isinstance(ref, str):
        target = dict(defs.get(ref.rsplit("/", 1)[-1], {}))
        target.update({key: value for key, value in resolved.items() if key != "$ref"})
        resolved = target
    branches = resolved.get("anyOf")
    if isinstance(branches, list):
        non_null = [branch for branch in branches if branch.get("type") != "null"]
        if len(non_null) == 1:
            merged = _resolve(non_null[0], defs)
            merged.update({key: value for key, value in resolved.items() if key != "anyOf"})
            resolved = merged
    return resolved


def _walk_schema_fields(schema: dict[str, Any]) -> list[tuple[str, Any]]:
    """Independent walker mirroring how field paths are addressed in x-ui."""
    defs = schema.get("$defs", {})
    found: list[tuple[str, Any]] = []

    def walk(properties: dict[str, Any], prefix: str) -> None:
        for name, prop in properties.items():
            path = f"{prefix}.{name}" if prefix else name
            meta = prop.get("x-ui") if isinstance(prop, dict) else None
            found.append((path, meta))
            if not isinstance(meta, dict):
                continue
            if meta.get("normalization") in {"range", "quantity", "preference"}:
                continue
            resolved = _resolve(prop, defs)
            if resolved.get("type") == "object":
                walk(resolved.get("properties", {}), path)
            elif resolved.get("type") == "array":
                items = _resolve(resolved.get("items", {}), defs)
                if items.get("type") == "object":
                    walk(items.get("properties", {}), path + "[]")

    walk(schema.get("properties", {}), "")
    return found


def _schema_errors(schema: dict[str, Any], data: dict[str, Any]) -> list[Any]:
    return list(Draft202012Validator(schema).iter_errors(data))


# ---------------------------------------------------------------------------
# Appendix A coverage
# ---------------------------------------------------------------------------


def test_appendix_a_fields_are_fully_covered_without_extras():
    if not PLAN_PATH.exists():
        pytest.skip("internal specification file is not included in this repository")
    schema = _load_schema()
    appendix = _parse_appendix_fields()
    assert {section: len(names) for section, names in appendix.items()} == APPENDIX_ROW_COUNTS
    for section, names in appendix.items():
        assert len(set(names)) == len(names), f"duplicate field names in {section}"

    coverage = schema["x-field-coverage"]
    by_section: dict[str, list[dict[str, Any]]] = {}
    for entry in coverage:
        by_section.setdefault(entry["appendix_section"], []).append(entry)

    for section, names in appendix.items():
        entries = by_section.get(section, [])
        covered_names = [entry["appendix_field"] for entry in entries]
        # Order matches the appendix table so the schema reads like the plan.
        assert covered_names == names, f"coverage mismatch for {section}"
        for entry in entries:
            assert entry["schema_paths"], f"{entry['appendix_ref']} has no schema paths"
            assert entry["steps"] == [int(section.split(".")[1]) - 1]
            assert entry["controls"] and all(entry["controls"])
            for path in entry["schema_paths"]:
                assert path

    # Only the documented sections may appear in the coverage map.
    assert set(by_section) <= {*APPENDIX_ROW_COUNTS, "E", "G"}


def test_every_schema_field_has_full_xui_metadata():
    schema = _load_schema()
    walked = _walk_schema_fields(schema)
    paths = [path for path, _ in walked]
    assert len(paths) == len(set(paths)), "duplicate schema paths"
    assert paths

    allowed_sections = {*APPENDIX_ROW_COUNTS, "E", "G"}
    for path, meta in walked:
        assert isinstance(meta, dict), f"{path} has no x-ui metadata"
        missing = REQUIRED_UI_KEYS - set(meta)
        assert not missing, f"{path} missing x-ui keys {sorted(missing)}"
        assert isinstance(meta["step"], int) and meta["step"] >= 0, path
        assert isinstance(meta["required"], bool), path
        assert isinstance(meta["label"], str) and meta["label"].strip(), path
        assert isinstance(meta["appendix_ref"], str) and meta["appendix_ref"], path
        section = meta["appendix_ref"].split(" ", 1)[0]
        assert section in allowed_sections, f"{path} has unknown appendix section {section}"
        assert meta["unknown_handling"] in {
            "explicit_unknown_option",
            "value_status",
            "omit_null",
            "not_allowed",
            "tri_state",
        }, path
        if meta["control"] == "tri_state":
            assert meta["unknown_handling"] == "tri_state", path
        if meta["control"] == "group":
            assert meta["required"] is True, path


def test_coverage_paths_match_walked_fields_and_resolve():
    schema = _load_schema()
    meta_by_path = dict(_walk_schema_fields(schema))
    coverage = schema["x-field-coverage"]

    covered: list[str] = []
    for entry in coverage:
        section = entry["appendix_section"]
        field_name = entry["appendix_field"]
        for path in entry["schema_paths"]:
            assert path in meta_by_path, f"coverage path {path} not in schema"
            meta = meta_by_path[path]
            assert meta["appendix_ref"] == entry["appendix_ref"]
            # The section/field in the coverage entry is derived consistently.
            if section.startswith("A."):
                assert entry["appendix_ref"] == f"{section} {field_name}"
            elif section == "E":
                assert entry["appendix_ref"] == f"E {field_name}"
            elif section == "G":
                if field_name == "设备分组结构":
                    assert meta["appendix_ref"] == "G 设备分组结构"
                else:
                    assert field_name == f"分组: {meta['appendix_ref'][len('G 分组: '):]}"
            assert meta["step"] in entry["steps"]
            assert meta["control"] in entry["controls"]
            covered.append(path)

    assert len(covered) == len(set(covered)), "a schema path is covered twice"
    assert set(covered) == set(meta_by_path), (
        "fields missing from coverage: "
        f"{sorted(set(meta_by_path) - set(covered))}; "
        "coverage paths missing from schema: "
        f"{sorted(set(covered) - set(meta_by_path))}"
    )

    for entry in coverage:
        if entry["appendix_section"] == "G":
            assert entry["appendix_field"] in GROUP_STEPS
            assert entry["steps"] == [GROUP_STEPS[entry["appendix_field"]]]
        elif entry["appendix_section"] == "E":
            assert entry["steps"] == [0]


def test_conditional_fields_expose_required_and_show_conditions():
    schema = _load_schema()
    meta_by_path = dict(_walk_schema_fields(schema))
    for path, keys in CONDITIONAL_FIELDS.items():
        assert path in meta_by_path, path
        meta = meta_by_path[path]
        for key in keys:
            condition = meta[key]
            assert isinstance(condition, dict) and condition, f"{path}.{key} is empty"
            assert isinstance(condition.get("path"), str) and condition["path"], path
        # Conditional fields are never unconditionally required.
        assert meta["required"] is False, path

    # Required fields must not carry contradictory "only when" metadata.
    for path, meta in meta_by_path.items():
        if meta["required"] is True and not path.startswith("deployment.servers[]"):
            assert meta["required_when"] is None, f"required field {path} has required_when"


def test_security_required_fields_and_assessment_codes_are_in_schema():
    schema = _load_schema()
    security_required = set(schema["$defs"]["Security"]["required"])
    assert {
        "raw_documents_egress_allowed",
        "retrieval_chunks_egress_allowed",
        "user_query_egress_allowed",
        "model_output_egress_allowed",
        "external_service_permission",
        "acl_granularity",
        "must_acl_prefilter",
        "must_provide_citation",
        "must_retain_audit",
        "must_human_review",
        "needs_realtime_business_systems",
    } <= security_required

    conflict_codes = {item["code"] for item in schema["x-hard-conflict-codes"]}
    assert REQUIRED_CONFLICT_CODES <= conflict_codes
    confirmation_codes = {item["code"] for item in schema["x-confirmation-codes"]}
    assert REQUIRED_CONFIRMATION_CODES <= confirmation_codes
    for item in [
        *schema["x-hard-conflict-codes"],
        *schema["x-confirmation-codes"],
        *schema["x-warning-codes"],
    ]:
        assert item["code"] and item["rule"]


def test_schema_metadata_is_present_and_versioned():
    schema = _load_schema()
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == COMPANY_PROFILE_SCHEMA_ID
    assert schema["title"] == "CompanyProfile"
    assert schema["x-schema-version"] == CONTRACT_SCHEMA_VERSION
    assert schema["additionalProperties"] is False
    assert "do not edit by hand" in schema["description"]
    for key in ("range", "units", "tristate", "device_group", "other_option", "assessment"):
        assert schema["x-semantics"][key]


# ---------------------------------------------------------------------------
# Single source of truth / reproducible export
# ---------------------------------------------------------------------------


def test_schema_is_generated_from_runtime_pydantic_models():
    loaded = _load_schema()
    runtime = CompanyProfile.model_json_schema(mode="validation")
    # Only top-level documentation/coverage metadata may be added on export;
    # the structural schema must be exactly what Pydantic emits.
    for key in ("$defs", "properties", "required", "additionalProperties", "type"):
        assert loaded[key] == runtime[key], f"schema.{key} differs from runtime models"
    assert loaded == export_company_profile_schema()
    assert SCHEMA_PATH.read_text(encoding="utf-8") == render_schema(export_company_profile_schema())
    assert render_schema() == render_schema()


def test_export_check_mode_matches_checked_in_schema(capsys):
    assert main(["--check"]) == 0
    captured = capsys.readouterr()
    assert "OK" in captured.out
    assert main(["--check", "--output", str(SCHEMA_PATH)]) == 0
    capsys.readouterr()


def test_export_generation_is_deterministic_and_idempotent(tmp_path):
    target = tmp_path / "schema.json"
    expected = render_schema()

    # --check reports missing outputs as drift.
    assert main(["--check", "--output", str(target)]) == 1

    assert main(["--output", str(target)]) == 0
    first = target.read_text(encoding="utf-8")
    assert first == expected
    assert json.loads(first) == export_company_profile_schema()

    # Re-running generation produces byte-identical output.
    assert main(["--output", str(target)]) == 0
    assert target.read_text(encoding="utf-8") == first
    assert list(tmp_path.iterdir()) == [target]  # no temp files left behind

    assert main(["--check", "--output", str(target)]) == 0

    # A hand edit is detected as drift and is repaired by regeneration.
    tampered = json.loads(first)
    tampered["title"] = "HandEdited"
    target.write_text(json.dumps(tampered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert main(["--check", "--output", str(target)]) == 1
    assert main(["--output", str(target)]) == 0
    assert target.read_text(encoding="utf-8") == first
    assert main(["--check", "--output", str(target)]) == 0


# ---------------------------------------------------------------------------
# jsonschema validation of real inputs
# ---------------------------------------------------------------------------


def test_exported_schema_is_a_valid_draft_2020_12_schema():
    Draft202012Validator.check_schema(_load_schema())


@pytest.mark.parametrize("fixture_name", ["minimal", "full"])
def test_fixture_profiles_validate_against_json_schema(fixture_name):
    schema = _load_schema()
    data = _load_fixture(fixture_name)
    assert _schema_errors(schema, data) == []


def _mutations() -> dict[str, Any]:
    def missing_tristate(d: dict[str, Any]) -> None:
        del d["security"]["raw_documents_egress_allowed"]

    def missing_envelope(d: dict[str, Any]) -> None:
        del d["created_at"]

    def unknown_enum(d: dict[str, Any]) -> None:
        d["security"]["acl_granularity"] = "group"

    def extra_top_level(d: dict[str, Any]) -> None:
        d["unexpected"] = True

    def extra_nested(d: dict[str, Any]) -> None:
        d["project"]["unexpected"] = True

    def missing_group(d: dict[str, Any]) -> None:
        del d["sample"]

    def coerced_string_tristate(d: dict[str, Any]) -> None:
        d["security"]["raw_documents_egress_allowed"] = "true"

    def integer_tristate(d: dict[str, Any]) -> None:
        d["security"]["must_human_review"] = 1

    def wrong_type(d: dict[str, Any]) -> None:
        d["security"]["must_retain_audit"] = "yes"

    def missing_required_group_field(d: dict[str, Any]) -> None:
        del d["budget_preferences"]["currency"]

    def bad_trace_id_type(d: dict[str, Any]) -> None:
        d["trace_id"] = ["trace"]

    return {
        "missing_tristate": missing_tristate,
        "missing_envelope": missing_envelope,
        "unknown_enum": unknown_enum,
        "extra_top_level": extra_top_level,
        "extra_nested": extra_nested,
        "missing_group": missing_group,
        "coerced_string_tristate": coerced_string_tristate,
        "integer_tristate": integer_tristate,
        "wrong_type": wrong_type,
        "missing_required_group_field": missing_required_group_field,
        "bad_trace_id_type": bad_trace_id_type,
    }


@pytest.mark.parametrize("mutation_name", sorted(_mutations()))
def test_structurally_invalid_inputs_are_rejected_by_jsonschema(mutation_name):
    schema = _load_schema()
    data = copy.deepcopy(_load_fixture("minimal"))
    _mutations()[mutation_name](data)
    assert _schema_errors(schema, data), f"{mutation_name} unexpectedly passed JSON Schema"


def test_jsonschema_and_pydantic_agree_on_valid_fixtures():
    from app.schemas.company_profile import CompanyProfile

    for fixture_name in ("minimal", "full"):
        data = _load_fixture(fixture_name)
        assert _schema_errors(_load_schema(), data) == []
        CompanyProfile.model_validate(data)
