"""Deterministic loader for the standard case library.

Layout (relative to a project root that also contains ``rules/``)::

    cases/definitions/<case_id>.json   -> CaseDefinition  (inputs)
    cases/expected/<case_id>.json      -> CaseExpected    (assertions)

The loader never evaluates assertions and never runs a recommendation engine.
It only:

* parses the JSON strictly (no duplicate keys, no NaN/Infinity),
* validates each file against the Pydantic case contract (unknown fields and
  unknown enum values are rejected),
* checks the file name equals the declared case ``id`` and that the fixed
  case/variant catalogue from :mod:`app.schemas.cases` is complete and matched,
* requires definition/expected ``id``, ``version``, ``description`` and variant
  ids/descriptions to match one-to-one,
* cross-checks every referenced rule id + version against the loaded rule
  catalogs (``rules/constraints.yaml`` + ``rules/recommendations.yaml`` under
  the same root) and every referenced confirmation code against the T2
  confirmation catalogue.

Architecture/component/capability/risk/exclusion codes are enum-typed in the
case schema, so unknown values are rejected while parsing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from pydantic import BaseModel, ValidationError

from app.core.config import project_root
from app.schemas.cases import (
    CASE_IDS,
    CASE_VARIANT_IDS,
    CASE_VARIANT_SCENARIOS,
    CaseBundle,
    CaseDefinition,
    CaseExpected,
    HardAssertions,
    ResolvedCaseVariant,
    SoftPreferences,
)
from app.schemas.field_specs import CONFIRMATION_CODES
from app.services.catalog_loader import (
    CatalogLoadError,
    RulesBundle,
    load_rules,
)

CASES_DIR = "cases"
DEFINITIONS_DIRNAME = "definitions"
EXPECTED_DIRNAME = "expected"

_T2_CONFIRMATION_CODES: frozenset[str] = frozenset(
    item["code"] for item in CONFIRMATION_CODES
)


class CaseLoadError(ValueError):
    """Raised when case files or their references are missing or invalid."""


# ---------------------------------------------------------------------------
# Root / path helpers
# ---------------------------------------------------------------------------


def _resolve_root(root: str | Path | None) -> Path:
    if root is None:
        return project_root()
    return Path(root)


def _require_known_case_id(case_id: str) -> str:
    if case_id not in CASE_IDS:
        raise CaseLoadError(
            f"unknown case id {case_id!r}; expected one of: {', '.join(CASE_IDS)}"
        )
    return case_id


def case_ids() -> tuple[str, ...]:
    """Return the fixed standard-case ids in catalogue order."""

    return CASE_IDS


def expected_variant_ids(case_id: str) -> tuple[str, ...]:
    """Return the fixed variant ids of ``case_id`` in catalogue order."""

    _require_known_case_id(case_id)
    return CASE_VARIANT_IDS[case_id]


def cases_root(root: str | Path | None = None) -> Path:
    """Return the ``cases`` directory under ``root`` (project root by default)."""

    return _resolve_root(root) / CASES_DIR


# ---------------------------------------------------------------------------
# Strict JSON loading
# ---------------------------------------------------------------------------


def _unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"non-finite JSON number is not allowed: {token}")


def _load_json_mapping(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise CaseLoadError(f"cannot read case file {path}: {exc}") from exc
    try:
        data = json.loads(
            text,
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_non_finite,
        )
    except ValueError as exc:  # json.JSONDecodeError is a ValueError subclass
        raise CaseLoadError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise CaseLoadError(f"{path}: top-level JSON value must be an object")
    return data


def _validate_model(model: type[BaseModel], data: Mapping[str, Any], source: Path):
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise CaseLoadError(f"{source}: case validation failed: {exc}") from exc


def _list_case_files(directory: Path, label: str) -> dict[str, Path]:
    if not directory.exists():
        raise CaseLoadError(f"{label} directory not found: {directory}")
    if not directory.is_dir():
        raise CaseLoadError(f"{label} path is not a directory: {directory}")
    found: dict[str, Path] = {}
    for entry in sorted(directory.iterdir(), key=lambda item: item.name):
        if entry.name.startswith("."):
            continue  # .gitkeep and other hidden placeholders
        if not entry.is_file() or entry.suffix.lower() != ".json":
            raise CaseLoadError(f"{label}: unexpected entry {entry.name!r} in {directory}")
        if entry.stem not in CASE_IDS:
            raise CaseLoadError(
                f"{label}: unexpected case file {entry.name!r}; "
                "file names must be one of the fixed standard case ids"
            )
        if entry.stem in found:
            raise CaseLoadError(f"{label}: duplicate case file for {entry.stem!r}")
        found[entry.stem] = entry
    missing = [case_id for case_id in CASE_IDS if case_id not in found]
    if missing:
        raise CaseLoadError(f"{label}: missing case files for: {', '.join(missing)}")
    return found


# ---------------------------------------------------------------------------
# Shape validators (catalogue alignment)
# ---------------------------------------------------------------------------


def _validate_definition_shape(definition: CaseDefinition, source: Path) -> None:
    expected_variants = CASE_VARIANT_IDS[definition.id]
    actual_variants = tuple(variant.variant_id for variant in definition.variants)
    if actual_variants != expected_variants:
        raise CaseLoadError(
            f"{source}: case {definition.id!r} must define variants "
            f"{list(expected_variants)} in order, got {list(actual_variants)}"
        )
    for variant in definition.variants:
        expected_scenario = CASE_VARIANT_SCENARIOS[definition.id][variant.variant_id]
        if variant.scenario is not expected_scenario:
            raise CaseLoadError(
                f"{source}: variant {variant.variant_id!r} of {definition.id!r} must declare "
                f"scenario {expected_scenario.value!r}, got {variant.scenario.value!r}"
            )


def _validate_expected_shape(expected: CaseExpected, source: Path) -> None:
    expected_variants = CASE_VARIANT_IDS[expected.id]
    actual_variants = tuple(variant.variant_id for variant in expected.variants)
    if actual_variants != expected_variants:
        raise CaseLoadError(
            f"{source}: case {expected.id!r} expectations must cover variants "
            f"{list(expected_variants)} in order, got {list(actual_variants)}"
        )


def _validate_pair(
    case_id: str,
    definition: CaseDefinition,
    expected: CaseExpected,
    definition_source: Path,
    expected_source: Path,
) -> None:
    if definition.id != case_id or expected.id != case_id:
        raise CaseLoadError(
            f"case {case_id!r}: definition id {definition.id!r} and expected id "
            f"{expected.id!r} must match the requested case id"
        )
    if definition.version != expected.version:
        raise CaseLoadError(
            f"case {case_id!r}: definition version {definition.version!r} does not match "
            f"expected version {expected.version!r}"
        )
    if definition.description != expected.description:
        raise CaseLoadError(
            f"case {case_id!r}: definition description and expected description must match"
        )
    definition_variants = [variant.variant_id for variant in definition.variants]
    expected_variants = [variant.variant_id for variant in expected.variants]
    if definition_variants != expected_variants:
        raise CaseLoadError(
            f"case {case_id!r}: variant ids differ between definition "
            f"({definition_variants}, {definition_source}) and expected "
            f"({expected_variants}, {expected_source})"
        )
    for definition_variant, expected_variant in zip(
        definition.variants, expected.variants
    ):
        if definition_variant.description != expected_variant.description:
            raise CaseLoadError(
                f"case {case_id!r}: variant {definition_variant.variant_id!r} description "
                "must match between definition and expected"
            )


# ---------------------------------------------------------------------------
# Rule / confirmation reference validation
# ---------------------------------------------------------------------------


def _rule_versions(rules: RulesBundle) -> dict[str, str]:
    versions: dict[str, str] = {}
    for catalog in (rules.constraints, rules.recommendations):
        for rule in catalog.rules:
            if rule.id in versions:
                raise CaseLoadError(f"duplicate rule id in rule catalogs: {rule.id!r}")
            versions[rule.id] = rule.version
    return versions


def _load_rule_versions(root: str | Path | None) -> dict[str, str]:
    try:
        rules = load_rules(root)
    except CatalogLoadError as exc:
        raise CaseLoadError(f"cannot load rule catalogs for case validation: {exc}") from exc
    return _rule_versions(rules)


def _validate_variant_references(
    case_id: str,
    variant_id: str,
    hard: HardAssertions,
    soft: SoftPreferences | None,
    rule_versions: Mapping[str, str],
) -> None:
    where = f"{case_id}/{variant_id}"
    for trigger in hard.required_rule_triggers:
        catalog_version = rule_versions.get(trigger.rule_id)
        if catalog_version is None:
            raise CaseLoadError(
                f"{where}: required rule {trigger.rule_id!r} does not exist in the rule catalogs"
            )
        if trigger.rule_version != catalog_version:
            raise CaseLoadError(
                f"{where}: required rule {trigger.rule_id!r} declares version "
                f"{trigger.rule_version!r} but the rule catalog has {catalog_version!r}"
            )
    for rule_id in hard.forbidden_rule_ids:
        if rule_id not in rule_versions:
            raise CaseLoadError(
                f"{where}: forbidden rule {rule_id!r} does not exist in the rule catalogs"
            )
    for code in hard.required_confirmation_codes:
        if code not in _T2_CONFIRMATION_CODES:
            raise CaseLoadError(
                f"{where}: confirmation code {code!r} does not exist in the T2 confirmation catalogue"
            )
    if soft is not None:
        forbidden_architectures = set(hard.forbidden_architectures)
        overlap = [
            architecture
            for architecture in soft.preferred_architecture_order
            if architecture in forbidden_architectures
        ]
        if overlap:
            raise CaseLoadError(
                f"{where}: soft preferred architectures include forbidden architecture(s): "
                + ", ".join(sorted(item.value for item in overlap))
            )


# ---------------------------------------------------------------------------
# Public loading API
# ---------------------------------------------------------------------------


def _definition_path(case_id: str, root: str | Path | None) -> Path:
    return cases_root(root) / DEFINITIONS_DIRNAME / f"{_require_known_case_id(case_id)}.json"


def _expected_path(case_id: str, root: str | Path | None) -> Path:
    return cases_root(root) / EXPECTED_DIRNAME / f"{_require_known_case_id(case_id)}.json"


def _parse_definition(path: Path) -> CaseDefinition:
    definition = _validate_model(CaseDefinition, _load_json_mapping(path), path)
    if definition.id != path.stem:
        raise CaseLoadError(
            f"{path}: case id {definition.id!r} must match the file name {path.stem!r}"
        )
    _validate_definition_shape(definition, path)
    return definition


def _parse_expected(path: Path) -> CaseExpected:
    expected = _validate_model(CaseExpected, _load_json_mapping(path), path)
    if expected.id != path.stem:
        raise CaseLoadError(
            f"{path}: case id {expected.id!r} must match the file name {path.stem!r}"
        )
    _validate_expected_shape(expected, path)
    return expected


def load_case_definition(case_id: str, root: str | Path | None = None) -> CaseDefinition:
    """Load and validate one ``cases/definitions/<case_id>.json`` file."""

    path = _definition_path(case_id, root)
    if not path.is_file():
        raise CaseLoadError(f"case definition file not found: {path}")
    return _parse_definition(path)


def load_case_expected(case_id: str, root: str | Path | None = None) -> CaseExpected:
    """Load and validate one ``cases/expected/<case_id>.json`` file."""

    path = _expected_path(case_id, root)
    if not path.is_file():
        raise CaseLoadError(f"case expectation file not found: {path}")
    return _parse_expected(path)


def load_case_definitions(root: str | Path | None = None) -> tuple[CaseDefinition, ...]:
    """Load every definition file; the directory must hold exactly the 10 case files."""

    directory = cases_root(root) / DEFINITIONS_DIRNAME
    files = _list_case_files(directory, "case definitions")
    return tuple(_parse_definition(files[case_id]) for case_id in CASE_IDS)


def load_case_expectations(root: str | Path | None = None) -> tuple[CaseExpected, ...]:
    """Load every expectation file; the directory must hold exactly the 10 case files."""

    directory = cases_root(root) / EXPECTED_DIRNAME
    files = _list_case_files(directory, "case expectations")
    return tuple(_parse_expected(files[case_id]) for case_id in CASE_IDS)


def _build_bundle(
    case_id: str,
    definition: CaseDefinition,
    expected: CaseExpected,
    rule_versions: Mapping[str, str],
    definition_source: Path,
    expected_source: Path,
) -> CaseBundle:
    _validate_pair(case_id, definition, expected, definition_source, expected_source)
    resolved: list[ResolvedCaseVariant] = []
    for definition_variant, expected_variant in zip(
        definition.variants, expected.variants
    ):
        _validate_variant_references(
            case_id,
            definition_variant.variant_id,
            expected_variant.hard_assertions,
            expected_variant.soft_preferences,
            rule_versions,
        )
        resolved.append(
            ResolvedCaseVariant(
                variant_id=definition_variant.variant_id,
                scenario=definition_variant.scenario,
                description=definition_variant.description,
                input=definition_variant.input,
                hard_assertions=expected_variant.hard_assertions,
                soft_preferences=expected_variant.soft_preferences,
                soft_preferences_absent_reason=expected_variant.soft_preferences_absent_reason,
                numeric_tolerance=expected_variant.numeric_tolerance,
            )
        )
    try:
        return CaseBundle(
            case_id=case_id,
            definition=definition,
            expected=expected,
            variants=resolved,
        )
    except ValidationError as exc:
        raise CaseLoadError(f"case {case_id!r}: bundle validation failed: {exc}") from exc


def load_case_bundle(case_id: str, root: str | Path | None = None) -> CaseBundle:
    """Load one case (definition + expectation) and cross-check it against the catalogs."""

    _require_known_case_id(case_id)
    definition_path = _definition_path(case_id, root)
    expected_path = _expected_path(case_id, root)
    if not definition_path.is_file():
        raise CaseLoadError(f"case definition file not found: {definition_path}")
    if not expected_path.is_file():
        raise CaseLoadError(f"case expectation file not found: {expected_path}")
    definition = _parse_definition(definition_path)
    expected = _parse_expected(expected_path)
    rule_versions = _load_rule_versions(root)
    return _build_bundle(
        case_id, definition, expected, rule_versions, definition_path, expected_path
    )


def load_case_bundles(root: str | Path | None = None) -> tuple[CaseBundle, ...]:
    """Load all 10 standard cases (11 variants) in catalogue order.

    Raises :class:`CaseLoadError` for missing, unexpected, duplicate or
    mismatched files/ids/variants or for any unresolvable rule / confirmation
    reference.
    """

    cases_dir = cases_root(root)
    definition_files = _list_case_files(
        cases_dir / DEFINITIONS_DIRNAME, "case definitions"
    )
    expected_files = _list_case_files(cases_dir / EXPECTED_DIRNAME, "case expectations")
    definitions = {
        case_id: _parse_definition(definition_files[case_id]) for case_id in CASE_IDS
    }
    expectations = {
        case_id: _parse_expected(expected_files[case_id]) for case_id in CASE_IDS
    }
    rule_versions = _load_rule_versions(root)
    bundles = [
        _build_bundle(
            case_id,
            definitions[case_id],
            expectations[case_id],
            rule_versions,
            definition_files[case_id],
            expected_files[case_id],
        )
        for case_id in CASE_IDS
    ]
    return tuple(bundles)


__all__ = [
    "CASES_DIR",
    "CaseLoadError",
    "DEFINITIONS_DIRNAME",
    "EXPECTED_DIRNAME",
    "case_ids",
    "cases_root",
    "expected_variant_ids",
    "load_case_bundle",
    "load_case_bundles",
    "load_case_definition",
    "load_case_definitions",
    "load_case_expected",
    "load_case_expectations",
]
