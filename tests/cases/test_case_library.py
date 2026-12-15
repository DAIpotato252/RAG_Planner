"""Standard-case library tests (T6): catalogue, inputs, references, determinism.

These tests load the checked-in ``cases/definitions`` and ``cases/expected``
files through :mod:`app.services.case_loader` and verify:

* exactly 10 definitions + 10 expectations, 11 variants, fixed ids/order;
* every scenario of the task's 10-case/11-variant coverage list is mapped once;
* each input validates with the runtime ``CompanyProfile`` model **and** with
  ``contracts/company_profile.schema.json`` (Draft 2020-12);
* every architecture/component/capability/rule/confirmation/risk/exclusion
  reference resolves against the T2/T3/T4 catalogues;
* hard assertions, soft preferences and numeric tolerances are well-formed;
* loading is deterministic and the files contain no secrets or network data.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from app.schemas.architectures import ArchitectureId, CapabilityId, ComponentId
from app.schemas.cases import (
    CASE_IDS,
    CASE_VARIANT_IDS,
    CASE_VARIANT_SCENARIOS,
    TOLERANCE_METRIC_UNITS,
    TOLERANCE_SEMANTICS,
    CaseBundle,
    CaseScenarioCode,
    ToleranceMetric,
)
from app.schemas.company_profile import CompanyProfile, PreferenceDimension
from app.schemas.field_specs import CONFIRMATION_CODES
from app.schemas.recommendation import (
    ExclusionReasonCode,
    RecommendationStatus,
    RiskCode,
    TierName,
)
from app.services.case_loader import (
    case_ids,
    expected_variant_ids,
    load_case_bundle,
    load_case_bundles,
    load_case_definition,
    load_case_definitions,
    load_case_expected,
    load_case_expectations,
)
from app.services.catalog_loader import (
    architecture_ids,
    capability_ids,
    component_ids,
    load_rules,
)

from tests.cases.helpers import (
    ALL_CASE_IDS,
    CASES_DIR,
    CONTRACT_SCHEMA_PATH,
    read_json,
)

FIXED_VERSION = "1.0.0"
FIXED_CREATED_AT = datetime(2026, 12, 15, 0, 0, 0, tzinfo=timezone.utc)
DEFAULT_VARIANT = "default"

EXPECTED_VARIANT_IDS: dict[str, tuple[str, ...]] = {
    **{case_id: (DEFAULT_VARIANT,) for case_id in ALL_CASE_IDS[:9]},
    ALL_CASE_IDS[9]: ("hard_budget_no_candidate", "severe_missing_information"),
}

# Task scenario -> (case id, variant id). Every scenario appears exactly once.
EXPECTED_SCENARIOS: dict[str, tuple[str, str]] = {
    "low_risk_low_load_low_budget": (ALL_CASE_IDS[0], DEFAULT_VARIANT),
    "no_egress_no_gpu": (ALL_CASE_IDS[1], DEFAULT_VARIANT),
    "single_gpu_private": (ALL_CASE_IDS[2], DEFAULT_VARIANT),
    "scanned_documents": (ALL_CASE_IDS[3], DEFAULT_VARIANT),
    "department_acl": (ALL_CASE_IDS[4], DEFAULT_VARIANT),
    "high_concurrency_service": (ALL_CASE_IDS[5], DEFAULT_VARIANT),
    "realtime_business_tools": (ALL_CASE_IDS[6], DEFAULT_VARIANT),
    "high_risk_audit_human_review": (ALL_CASE_IDS[7], DEFAULT_VARIANT),
    "unknown_boundary_public_api": (ALL_CASE_IDS[8], DEFAULT_VARIANT),
    "hard_budget_no_candidate": (ALL_CASE_IDS[9], "hard_budget_no_candidate"),
    "severe_missing_information": (ALL_CASE_IDS[9], "severe_missing_information"),
}

ALL_TOLERANCE_METRICS = {
    ToleranceMetric.DIMENSION_WEIGHT_RATIO,
    ToleranceMetric.WEIGHTED_SCORE_POINTS,
    ToleranceMetric.RANK_POSITION,
    ToleranceMetric.COST_ONE_TIME_MAJOR_UNITS,
    ToleranceMetric.COST_MONTHLY_MAJOR_UNITS,
}
NO_SOFT_TOLERANCE_METRICS = {
    ToleranceMetric.WEIGHTED_SCORE_POINTS,
    ToleranceMetric.RANK_POSITION,
}

CJK_PATTERN = re.compile(r"[\u4e00-\u9fff]")

SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9]{8,}"),
    re.compile(r"api[_-]?key", re.IGNORECASE),
    re.compile(r"password", re.IGNORECASE),
    re.compile(r"PRIVATE KEY"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+"),
)
IPV4_PATTERN = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def bundles() -> dict[str, CaseBundle]:
    return {bundle.case_id: bundle for bundle in load_case_bundles()}


@pytest.fixture(scope="module")
def raw_definitions() -> dict[str, dict[str, Any]]:
    paths = sorted((CASES_DIR / "definitions").glob("*.json"))
    return {path.stem: read_json(path) for path in paths}


@pytest.fixture(scope="module")
def raw_expectations() -> dict[str, dict[str, Any]]:
    paths = sorted((CASES_DIR / "expected").glob("*.json"))
    return {path.stem: read_json(path) for path in paths}


@pytest.fixture(scope="module")
def schema_validator() -> Draft202012Validator:
    schema = read_json(CONTRACT_SCHEMA_PATH)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@pytest.fixture(scope="module")
def upstream_catalogues() -> dict[str, Any]:
    rules = load_rules()
    rule_versions: dict[str, str] = {}
    for catalog in (rules.constraints, rules.recommendations):
        for rule in catalog.rules:
            assert rule.id not in rule_versions, f"duplicate rule id {rule.id!r}"
            rule_versions[rule.id] = rule.version
    return {
        "rule_versions": rule_versions,
        "architectures": set(architecture_ids()),
        "components": set(component_ids()),
        "capabilities": set(capability_ids()),
        "confirmation_codes": {item["code"] for item in CONFIRMATION_CODES},
    }


# ---------------------------------------------------------------------------
# Catalogue and file layout
# ---------------------------------------------------------------------------


def test_standard_case_ids_are_fixed_and_ordered() -> None:
    assert tuple(CASE_IDS) == ALL_CASE_IDS
    assert len(CASE_IDS) == 10
    assert len(set(CASE_IDS)) == len(CASE_IDS)
    assert case_ids() == CASE_IDS


def test_variant_catalogue_matches_task_spec() -> None:
    assert {key: tuple(value) for key, value in CASE_VARIANT_IDS.items()} == EXPECTED_VARIANT_IDS
    assert sum(len(ids) for ids in CASE_VARIANT_IDS.values()) == 11
    for case_id, variant_ids in EXPECTED_VARIANT_IDS.items():
        assert expected_variant_ids(case_id) == variant_ids


def test_files_on_disk_match_the_catalogue() -> None:
    for side in ("definitions", "expected"):
        directory = CASES_DIR / side
        names = sorted(
            entry.stem
            for entry in directory.iterdir()
            if entry.is_file() and not entry.name.startswith(".")
        )
        assert names == list(CASE_IDS)
        assert all(entry.suffix == ".json" for entry in directory.iterdir() if entry.is_file())


def test_loader_returns_ten_bundles_with_eleven_variants() -> None:
    loaded = load_case_bundles()
    assert len(loaded) == 10
    assert tuple(bundle.case_id for bundle in loaded) == CASE_IDS
    assert sum(len(bundle.variants) for bundle in loaded) == 11

    definitions = load_case_definitions()
    expectations = load_case_expectations()
    assert tuple(d.id for d in definitions) == CASE_IDS
    assert tuple(e.id for e in expectations) == CASE_IDS


def test_case_10_exposes_both_variants(bundles: dict[str, CaseBundle]) -> None:
    bundle = bundles[ALL_CASE_IDS[9]]
    assert tuple(v.variant_id for v in bundle.variants) == (
        "hard_budget_no_candidate",
        "severe_missing_information",
    )
    assert bundle.variant("hard_budget_no_candidate").scenario is (
        CaseScenarioCode.HARD_BUDGET_NO_CANDIDATE
    )
    assert bundle.variant("severe_missing_information").scenario is (
        CaseScenarioCode.SEVERE_MISSING_INFORMATION
    )
    with pytest.raises(KeyError):
        bundle.variant("no_such_variant")


def test_scenario_coverage_maps_each_task_scenario_once(
    bundles: dict[str, CaseBundle],
) -> None:
    seen: dict[str, tuple[str, str]] = {}
    for bundle in bundles.values():
        for variant in bundle.variants:
            code = variant.scenario.value
            assert code not in seen, f"scenario {code!r} used more than once"
            seen[code] = (bundle.case_id, variant.variant_id)
    assert seen == EXPECTED_SCENARIOS
    assert set(seen) == {scenario.value for scenario in CaseScenarioCode}
    assert len(seen) == 11

    for case_id, expected_map in CASE_VARIANT_SCENARIOS.items():
        for variant_id, scenario in expected_map.items():
            assert EXPECTED_SCENARIOS[scenario.value] == (case_id, variant_id)


# ---------------------------------------------------------------------------
# Metadata envelope
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_case_metadata_envelope_is_complete_and_fixed(
    case_id: str,
    bundles: dict[str, CaseBundle],
    raw_definitions: dict[str, dict[str, Any]],
    raw_expectations: dict[str, dict[str, Any]],
) -> None:
    bundle = bundles[case_id]
    definition = bundle.definition
    expected = bundle.expected
    raw_def = raw_definitions[case_id]
    raw_exp = raw_expectations[case_id]

    for side, obj, raw in (
        ("definition", definition, raw_def),
        ("expected", expected, raw_exp),
    ):
        assert raw["id"] == case_id, side
        assert obj.id == case_id, side
        assert obj.version == FIXED_VERSION, side
        assert raw["schema_version"] == "1.0.0", side
        assert obj.schema_version == "1.0.0", side
        assert obj.created_at == FIXED_CREATED_AT, side
        assert raw["created_at"] == "2026-12-15T00:00:00Z", side
        assert obj.source_versions.root, f"{side} source_versions must not be empty"
        assert all(
            isinstance(key, str) and key and isinstance(value, str) and value
            for key, value in obj.source_versions.root.items()
        ), side
        assert 1 <= len(obj.assumptions) <= 20, side
        assert all(item.strip() for item in obj.assumptions), side
        assert CJK_PATTERN.search(obj.description), f"{side} description must be Chinese"
        assert CJK_PATTERN.search(raw["description"]), side

    # Definition and expectation share the same envelope metadata.
    assert definition.version == expected.version
    assert definition.description == expected.description
    assert definition.created_at == expected.created_at
    # The expectation may pin extra upstream contracts (e.g. the report
    # contract) but every version pinned by the definition must agree.
    def_versions = definition.source_versions.root
    exp_versions = expected.source_versions.root
    assert "case_contract" in def_versions and "company_profile" in def_versions
    assert "case_contract" in exp_versions and "company_profile" in exp_versions
    for key, value in def_versions.items():
        assert exp_versions.get(key) == value, f"source_versions[{key!r}] mismatch"

    # Variant descriptions must match one-to-one and be meaningful Chinese.
    assert len(definition.variants) == len(expected.variants)
    for def_variant, exp_variant in zip(definition.variants, expected.variants):
        assert def_variant.variant_id == exp_variant.variant_id
        assert def_variant.description == exp_variant.description
        assert CJK_PATTERN.search(def_variant.description)
        assert len(def_variant.description) > 5
        assert def_variant.input.trace_id
        assert def_variant.input.created_at == FIXED_CREATED_AT


def test_trace_ids_are_unique_per_variant(bundles: dict[str, CaseBundle]) -> None:
    trace_ids = [
        variant.input.trace_id
        for bundle in bundles.values()
        for variant in bundle.variants
    ]
    assert len(trace_ids) == 11
    assert len(set(trace_ids)) == 11


def test_single_case_loaders_match_bulk_loader(bundles: dict[str, CaseBundle]) -> None:
    for case_id in CASE_IDS:
        bundle = load_case_bundle(case_id)
        assert bundle.model_dump(mode="json") == bundles[case_id].model_dump(mode="json")
        assert (
            load_case_definition(case_id).model_dump(mode="json")
            == bundle.definition.model_dump(mode="json")
        )
        assert (
            load_case_expected(case_id).model_dump(mode="json")
            == bundle.expected.model_dump(mode="json")
        )


# ---------------------------------------------------------------------------
# Inputs: Pydantic + JSON Schema double validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_case_inputs_validate_with_pydantic_and_json_schema(
    case_id: str,
    bundles: dict[str, CaseBundle],
    raw_definitions: dict[str, dict[str, Any]],
    schema_validator: Draft202012Validator,
) -> None:
    bundle = bundles[case_id]
    raw_variants = raw_definitions[case_id]["variants"]
    assert [raw["variant_id"] for raw in raw_variants] == [
        variant.variant_id for variant in bundle.variants
    ]
    for raw_variant, resolved in zip(raw_variants, bundle.variants):
        raw_input = raw_variant["input"]

        parsed = CompanyProfile.model_validate(raw_input)
        assert parsed.model_dump(mode="json") == resolved.input.model_dump(mode="json")

        errors = sorted(
            schema_validator.iter_errors(raw_input),
            key=lambda error: list(error.absolute_path),
        )
        assert errors == [], (
            f"{case_id}/{resolved.variant_id} failed JSON Schema validation: "
            + "; ".join(error.message for error in errors[:3])
        )


def test_json_schema_is_checked_in_draft_2020_12() -> None:
    schema = read_json(CONTRACT_SCHEMA_PATH)
    assert schema.get("$schema") == "https://json-schema.org/draft/2020-12/schema"


# ---------------------------------------------------------------------------
# Reference resolution against T2/T3/T4 catalogues
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_assertion_references_resolve_against_upstream_catalogues(
    case_id: str,
    bundles: dict[str, CaseBundle],
    upstream_catalogues: dict[str, Any],
) -> None:
    architectures: set[str] = upstream_catalogues["architectures"]
    components: set[str] = upstream_catalogues["components"]
    capabilities: set[str] = upstream_catalogues["capabilities"]
    rule_versions: dict[str, str] = upstream_catalogues["rule_versions"]
    confirmation_codes: set[str] = upstream_catalogues["confirmation_codes"]

    for variant in bundles[case_id].variants:
        hard = variant.hard_assertions
        where = f"{case_id}/{variant.variant_id}"

        assert hard.allowed_statuses, where
        assert all(isinstance(status, RecommendationStatus) for status in hard.allowed_statuses)

        for arch in hard.forbidden_architectures:
            assert isinstance(arch, ArchitectureId) and arch.value in architectures, where
        for group in hard.required_architecture_any_of:
            assert group, where
            for arch in group:
                assert isinstance(arch, ArchitectureId) and arch.value in architectures, where
        for component in hard.forbidden_components:
            assert isinstance(component, ComponentId) and component.value in components, where
        for component in hard.required_components:
            assert isinstance(component, ComponentId) and component.value in components, where
        for capability in hard.required_capabilities:
            assert isinstance(capability, CapabilityId) and capability.value in capabilities, where
        for group in hard.required_capability_any_of:
            for capability in group:
                assert (
                    isinstance(capability, CapabilityId) and capability.value in capabilities
                ), where

        for trigger in hard.required_rule_triggers:
            assert trigger.rule_id in rule_versions, (
                f"{where}: rule {trigger.rule_id!r} missing from rule catalogues"
            )
            assert trigger.rule_version == rule_versions[trigger.rule_id], where
            assert len(set(trigger.evidence)) == len(trigger.evidence), where
        for rule_id in hard.forbidden_rule_ids:
            assert rule_id in rule_versions, (
                f"{where}: forbidden rule {rule_id!r} missing from rule catalogues"
            )
        for code in hard.required_confirmation_codes:
            assert code in confirmation_codes, (
                f"{where}: confirmation code {code!r} missing from T2 catalogue"
            )
        for risk in hard.required_risk_codes:
            assert isinstance(risk, RiskCode), where
        for reason in hard.required_exclusion_reason_codes:
            assert isinstance(reason, ExclusionReasonCode), where


# ---------------------------------------------------------------------------
# Soft preferences and numeric tolerances
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_soft_preferences_are_machine_readable(
    case_id: str,
    bundles: dict[str, CaseBundle],
    upstream_catalogues: dict[str, Any],
) -> None:
    architectures: set[str] = upstream_catalogues["architectures"]
    for variant in bundles[case_id].variants:
        where = f"{case_id}/{variant.variant_id}"
        soft = variant.soft_preferences
        if soft is None:
            assert variant.soft_preferences_absent_reason is not None, where
            assert variant.soft_preferences_absent_reason.strip(), where
            assert len(variant.soft_preferences_absent_reason) >= 10, where
            continue

        assert variant.soft_preferences_absent_reason is None, where
        assert soft.rationale.strip(), where
        assert CJK_PATTERN.search(soft.rationale), where
        assert soft.preferred_tier_order or soft.preferred_architecture_order or soft.dimension_weights

        assert len(set(soft.preferred_tier_order)) == len(soft.preferred_tier_order), where
        for tier in soft.preferred_tier_order:
            assert isinstance(tier, TierName), where
        for arch in soft.preferred_architecture_order:
            assert isinstance(arch, ArchitectureId), where
            assert arch.value in architectures, where
            assert arch not in variant.hard_assertions.forbidden_architectures, where
        assert len(set(soft.preferred_architecture_order)) == len(
            soft.preferred_architecture_order
        ), where

        dimensions = [weight.dimension for weight in soft.dimension_weights]
        assert len(set(dimensions)) == len(dimensions), where
        for dimension in dimensions:
            assert isinstance(dimension, PreferenceDimension), where
        for weight in soft.dimension_weights:
            assert 0.0 <= weight.weight <= 1.0, where
        if soft.dimension_weights:
            total = sum(weight.weight for weight in soft.dimension_weights)
            assert abs(total - 1.0) <= 1e-6, f"{where}: weights sum to {total}"


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_numeric_tolerance_is_always_present_and_bounded(
    case_id: str,
    bundles: dict[str, CaseBundle],
) -> None:
    for variant in bundles[case_id].variants:
        where = f"{case_id}/{variant.variant_id}"
        tolerance = variant.numeric_tolerance
        assert tolerance.semantics == TOLERANCE_SEMANTICS, where
        assert tolerance.rules, where
        metrics = [rule.metric for rule in tolerance.rules]
        assert len(set(metrics)) == len(metrics), where
        for rule in tolerance.rules:
            assert rule.unit is TOLERANCE_METRIC_UNITS[rule.metric], where
            assert 0.0 <= rule.relative <= 1.0, where
            assert rule.absolute >= 0.0, where
            assert rule.relative > 0.0 or rule.absolute > 0.0, where

        expected_metrics = (
            ALL_TOLERANCE_METRICS
            if variant.soft_preferences is not None
            else NO_SOFT_TOLERANCE_METRICS
        )
        assert set(metrics) == expected_metrics, (
            f"{where}: tolerance metrics {sorted(m.value for m in metrics)} "
            f"do not match soft-preference presence"
        )
        # Core ranking tolerances are declared for every variant.
        assert ToleranceMetric.WEIGHTED_SCORE_POINTS in metrics, where
        assert ToleranceMetric.RANK_POSITION in metrics, where


# ---------------------------------------------------------------------------
# Determinism and data hygiene
# ---------------------------------------------------------------------------


def test_repeated_loading_is_deterministic() -> None:
    first = load_case_bundles()
    second = load_case_bundles()
    first_dump = json.dumps(
        [bundle.model_dump(mode="json") for bundle in first],
        ensure_ascii=False,
        sort_keys=True,
    )
    second_dump = json.dumps(
        [bundle.model_dump(mode="json") for bundle in second],
        ensure_ascii=False,
        sort_keys=True,
    )
    assert first_dump == second_dump
    assert first == second


def test_case_files_have_no_secret_material_or_network_identifiers() -> None:
    for side in ("definitions", "expected"):
        for path in sorted((CASES_DIR / side).glob("*.json")):
            text = path.read_text(encoding="utf-8")
            for pattern in SECRET_PATTERNS:
                assert pattern.search(text) is None, (
                    f"{path.name}: forbidden secret-like pattern {pattern.pattern!r}"
                )
            assert IPV4_PATTERN.search(text) is None, (
                f"{path.name}: looks like it contains a literal IPv4 address"
            )
