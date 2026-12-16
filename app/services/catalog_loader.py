"""Versioned data loader for architecture templates, catalogs and rules.

Responsibilities (data layer only — no rule evaluation, scoring or costing):

* load YAML with ``yaml.SafeLoader`` and reject duplicate mapping keys;
* validate every document with strict Pydantic models (``extra=forbid``) and
  reject unknown fields, invalid enum values, bad versions and duplicate ids;
* resolve data paths from the project root while allowing test injection;
* build deterministic, content-addressed :class:`CatalogSnapshot` objects and
  persist / reload them without consulting wall-clock time, hash randomisation
  or filesystem enumeration order.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import BaseModel, ValidationError
from yaml.constructor import ConstructorError

from app.core.config import project_root
from app.schemas.architectures import (
    ArchitectureCatalog,
    ArchitectureId,
    ArchitectureTemplate,
    ArchitectureVocabulary,
    architecture_vocabulary,
)
from app.schemas.catalogs import (
    CatalogBundle,
    CatalogSnapshot,
    HardwareCatalog,
    ModelCatalog,
    PricingCatalog,
    snapshot_to_json,
)
from app.schemas.common import Confidence
from app.schemas.policy_rules import PolicyCatalog, RuleCatalogSet
from app.schemas.rules import (
    ConstraintCatalog,
    RecommendationCatalog,
    RulesBundle,
)

__all__ = [
    "ARCHITECTURES_DIR",
    "CATALOG_SNAPSHOT_SCHEMA_VERSION",
    "CATALOGS_DIR",
    "CatalogLoadError",
    "DEFAULT_SNAPSHOT_ASSUMPTIONS",
    "DEFAULT_SNAPSHOT_CREATED_AT",
    "DEFAULT_SNAPSHOT_ID",
    "DEFAULT_SNAPSHOT_TRACE_ID",
    "EXPECTED_ARCHITECTURE_IDS",
    "RULES_DIR",
    "SNAPSHOTS_DIR",
    "SNAPSHOT_RELATIVE_PATH",
    "architecture_ids",
    "architecture_vocabulary",
    "build_catalog_snapshot",
    "capability_ids",
    "component_ids",
    "load_architecture",
    "load_architecture_templates",
    "load_architectures",
    "load_catalog_snapshot",
    "load_catalog_snapshot_json",
    "load_catalogs",
    "load_constraints",
    "load_hardware_catalog",
    "load_models_catalog",
    "load_policies",
    "load_pricing_catalog",
    "load_recommendations",
    "load_rule_catalogs",
    "load_rules",
    "load_yaml_mapping",
    "snapshot_path",
    "template_vocabulary",
    "write_catalog_snapshot",
]

ARCHITECTURES_DIR = "architectures"
CATALOGS_DIR = "catalogs"
RULES_DIR = "rules"
SNAPSHOTS_DIR = "catalogs/snapshots"

CATALOG_SNAPSHOT_SCHEMA_VERSION = "1.0.0"
DEFAULT_SNAPSHOT_ID = "catalog-snapshot-initial"
DEFAULT_SNAPSHOT_CREATED_AT = "2026-12-15T00:00:00Z"
DEFAULT_SNAPSHOT_TRACE_ID = "catalog-snapshot-initial"
SNAPSHOT_RELATIVE_PATH = Path(SNAPSHOTS_DIR) / "catalog-snapshot-initial.json"
DEFAULT_SNAPSHOT_ASSUMPTIONS: tuple[str, ...] = (
    "快照内容摘要为版本化目录规范 JSON 的 SHA-256；构建不依赖当前时间、哈希随机化或文件系统枚举顺序。",
    "快照仅记录版本化目录内容，不包含价格估算、性能推断或推荐结论。",
)

EXPECTED_ARCHITECTURE_IDS: tuple[str, ...] = tuple(
    item.value for item in ArchitectureId
)

_MODEL_CATALOG_FILE = "models.yaml"
_HARDWARE_CATALOG_FILE = "hardware.yaml"
_PRICING_CATALOG_FILE = "pricing.yaml"
_CONSTRAINTS_FILE = "constraints.yaml"
_RECOMMENDATIONS_FILE = "recommendations.yaml"
_POLICIES_FILE = "policies.yaml"

ModelT = TypeVar("ModelT", bound=BaseModel)


class CatalogLoadError(ValueError):
    """Raised when versioned data files or snapshots are unreadable or invalid."""


# ---------------------------------------------------------------------------
# YAML loading with duplicate-key rejection
# ---------------------------------------------------------------------------
class _UniqueKeySafeLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate keys in a mapping."""


def _construct_unique_mapping(
    loader: _UniqueKeySafeLoader, node: yaml.nodes.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in mapping
        except TypeError as exc:  # unhashable key
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found unhashable key {key!r}",
                key_node.start_mark,
            ) from exc
        if duplicate:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def load_yaml_mapping(path: str | Path) -> dict[str, Any]:
    """Load one YAML document that must be a mapping, rejecting duplicate keys."""

    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise CatalogLoadError(f"cannot read {target}: {exc}") from exc
    try:
        data = yaml.load(text, Loader=_UniqueKeySafeLoader)
    except yaml.YAMLError as exc:
        raise CatalogLoadError(f"{target}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise CatalogLoadError(f"{target}: top-level YAML document must be a mapping")
    return data


def _resolve_root(root: str | Path | None) -> Path:
    if root is None:
        return project_root()
    return Path(root)


def _validate_model(
    model_cls: type[ModelT], data: Any, *, source: str
) -> ModelT:
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        raise CatalogLoadError(f"{source}: validation failed: {exc}") from exc


def _load_file_model(
    model_cls: type[ModelT], path: Path
) -> ModelT:
    return _validate_model(model_cls, load_yaml_mapping(path), source=str(path))


# ---------------------------------------------------------------------------
# Architecture templates
# ---------------------------------------------------------------------------
def load_architectures(root: str | Path | None = None) -> ArchitectureCatalog:
    """Load the four architecture template files and validate set semantics."""

    base = _resolve_root(root) / ARCHITECTURES_DIR
    if not base.is_dir():
        raise CatalogLoadError(f"architecture directory not found: {base}")

    expected_files = {f"{template_id}.yaml" for template_id in EXPECTED_ARCHITECTURE_IDS}
    actual_files = {path.name for path in base.glob("*.yaml")}
    missing = sorted(expected_files - actual_files)
    unexpected = sorted(actual_files - expected_files)
    if missing:
        raise CatalogLoadError(
            f"{base}: missing architecture template files: {', '.join(missing)}"
        )
    if unexpected:
        raise CatalogLoadError(
            f"{base}: unexpected architecture template files: {', '.join(unexpected)}"
        )

    templates: list[ArchitectureTemplate] = []
    for template_id in EXPECTED_ARCHITECTURE_IDS:
        path = base / f"{template_id}.yaml"
        template = _validate_model(
            ArchitectureTemplate, load_yaml_mapping(path), source=str(path)
        )
        if template.id.value != template_id:
            raise CatalogLoadError(
                f"{path}: template id {template.id.value!r} does not match file "
                f"name {template_id!r}"
            )
        templates.append(template)

    try:
        catalog = ArchitectureCatalog(templates=templates)
    except ValidationError as exc:
        raise CatalogLoadError(f"{base}: architecture catalog invalid: {exc}") from exc
    if {template.id.value for template in catalog.templates} != set(
        EXPECTED_ARCHITECTURE_IDS
    ):
        raise CatalogLoadError(
            f"{base}: architecture template ids must be exactly "
            + ", ".join(EXPECTED_ARCHITECTURE_IDS)
        )
    return catalog


def load_architecture_templates(
    root: str | Path | None = None,
) -> ArchitectureCatalog:
    """Alias of :func:`load_architectures` for readability at call sites."""

    return load_architectures(root)


def load_architecture(
    architecture_id: str | ArchitectureId, root: str | Path | None = None
) -> ArchitectureTemplate:
    """Load one architecture template by its stable identifier."""

    target = (
        architecture_id.value
        if isinstance(architecture_id, ArchitectureId)
        else architecture_id
    )
    catalog = load_architectures(root)
    try:
        return catalog.get(target)
    except KeyError as exc:
        raise CatalogLoadError(
            f"unknown architecture template id: {target!r}; expected one of "
            + ", ".join(EXPECTED_ARCHITECTURE_IDS)
        ) from exc


def template_vocabulary() -> ArchitectureVocabulary:
    """Stable capability/component vocabulary usable by rules and cases."""

    return architecture_vocabulary()


def architecture_ids() -> tuple[str, ...]:
    return tuple(architecture_vocabulary().architectures)


def component_ids() -> tuple[str, ...]:
    return tuple(architecture_vocabulary().components)


def capability_ids() -> tuple[str, ...]:
    return tuple(architecture_vocabulary().capabilities)


# ---------------------------------------------------------------------------
# Catalogs (models / hardware / pricing)
# ---------------------------------------------------------------------------
def load_models_catalog(root: str | Path | None = None) -> ModelCatalog:
    path = _resolve_root(root) / CATALOGS_DIR / _MODEL_CATALOG_FILE
    return _load_file_model(ModelCatalog, path)


def load_hardware_catalog(root: str | Path | None = None) -> HardwareCatalog:
    path = _resolve_root(root) / CATALOGS_DIR / _HARDWARE_CATALOG_FILE
    return _load_file_model(HardwareCatalog, path)


def load_pricing_catalog(root: str | Path | None = None) -> PricingCatalog:
    path = _resolve_root(root) / CATALOGS_DIR / _PRICING_CATALOG_FILE
    return _load_file_model(PricingCatalog, path)


def load_catalogs(root: str | Path | None = None) -> CatalogBundle:
    """Load the three versioned catalogs in a deterministic container."""

    resolved = _resolve_root(root)
    return CatalogBundle(
        models=load_models_catalog(resolved),
        hardware=load_hardware_catalog(resolved),
        pricing=load_pricing_catalog(resolved),
    )


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------
def load_constraints(root: str | Path | None = None) -> ConstraintCatalog:
    path = _resolve_root(root) / RULES_DIR / _CONSTRAINTS_FILE
    return _load_file_model(ConstraintCatalog, path)


def load_recommendations(root: str | Path | None = None) -> RecommendationCatalog:
    path = _resolve_root(root) / RULES_DIR / _RECOMMENDATIONS_FILE
    return _load_file_model(RecommendationCatalog, path)


def load_policies(root: str | Path | None = None) -> PolicyCatalog:
    """Load the phase 3 strategy policy catalog (strict, versioned)."""

    path = _resolve_root(root) / RULES_DIR / _POLICIES_FILE
    return _load_file_model(PolicyCatalog, path)


def load_rules(root: str | Path | None = None) -> RulesBundle:
    """Load both rule catalogs and validate id uniqueness across them."""

    resolved = _resolve_root(root)
    try:
        return RulesBundle(
            constraints=load_constraints(resolved),
            recommendations=load_recommendations(resolved),
        )
    except ValidationError as exc:
        raise CatalogLoadError(f"{resolved / RULES_DIR}: rules bundle invalid: {exc}") from exc


def load_rule_catalogs(root: str | Path | None = None) -> RuleCatalogSet:
    """Load constraints, recommendations and policies with unique rule ids."""

    resolved = _resolve_root(root)
    try:
        return RuleCatalogSet(
            constraints=load_constraints(resolved),
            recommendations=load_recommendations(resolved),
            policies=load_policies(resolved),
        )
    except ValidationError as exc:
        raise CatalogLoadError(
            f"{resolved / RULES_DIR}: rule catalog set invalid: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Catalog snapshot
# ---------------------------------------------------------------------------
def snapshot_path(root: str | Path | None = None) -> Path:
    """Return the default committed snapshot path under the project root."""

    return _resolve_root(root) / SNAPSHOT_RELATIVE_PATH


def build_catalog_snapshot(
    root: str | Path | None = None,
    *,
    catalogs: CatalogBundle | None = None,
    snapshot_id: str = DEFAULT_SNAPSHOT_ID,
    created_at: str = DEFAULT_SNAPSHOT_CREATED_AT,
    trace_id: str = DEFAULT_SNAPSHOT_TRACE_ID,
    assumptions: list[str] | tuple[str, ...] = DEFAULT_SNAPSHOT_ASSUMPTIONS,
    confidence: Confidence = Confidence.LOW,
) -> CatalogSnapshot:
    """Deterministically build a snapshot from the three versioned catalogs.

    Every envelope value is caller supplied or a fixed constant; no wall clock,
    randomness or filesystem ordering is consulted. The content digest is
    computed by :meth:`CatalogSnapshot.build`.
    """

    bundle = catalogs if catalogs is not None else load_catalogs(root)
    try:
        return CatalogSnapshot.build(
            catalogs=bundle,
            snapshot_id=snapshot_id,
            created_at=created_at,
            trace_id=trace_id,
            assumptions=assumptions,
            confidence=confidence,
        )
    except (ValidationError, ValueError) as exc:
        raise CatalogLoadError(f"cannot build catalog snapshot: {exc}") from exc


def write_catalog_snapshot(
    root: str | Path | None = None,
    *,
    path: str | Path | None = None,
    catalogs: CatalogBundle | None = None,
    snapshot_id: str = DEFAULT_SNAPSHOT_ID,
    created_at: str = DEFAULT_SNAPSHOT_CREATED_AT,
    trace_id: str = DEFAULT_SNAPSHOT_TRACE_ID,
    assumptions: list[str] | tuple[str, ...] = DEFAULT_SNAPSHOT_ASSUMPTIONS,
    confidence: Confidence = Confidence.LOW,
) -> Path:
    """Build a snapshot and write its canonical JSON (UTF-8, LF) to disk."""

    snapshot = build_catalog_snapshot(
        root,
        catalogs=catalogs,
        snapshot_id=snapshot_id,
        created_at=created_at,
        trace_id=trace_id,
        assumptions=assumptions,
        confidence=confidence,
    )
    target = Path(path) if path is not None else snapshot_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(snapshot_to_json(snapshot).encode("utf-8"))
    return target


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    mapping: dict[str, Any] = {}
    for key, value in pairs:
        if key in mapping:
            raise ValueError(f"duplicate key {key!r}")
        mapping[key] = value
    return mapping


def load_catalog_snapshot_json(
    text: str, *, source: str = "<snapshot json>"
) -> CatalogSnapshot:
    """Parse snapshot JSON strictly and re-verify its content digest."""

    try:
        payload = json.loads(text, object_pairs_hook=_reject_duplicate_json_keys)
    except (json.JSONDecodeError, ValueError) as exc:
        raise CatalogLoadError(f"{source}: invalid snapshot JSON: {exc}") from exc
    try:
        return CatalogSnapshot.model_validate(payload)
    except ValidationError as exc:
        raise CatalogLoadError(f"{source}: snapshot validation failed: {exc}") from exc


def load_catalog_snapshot(
    root: str | Path | None = None, *, path: str | Path | None = None
) -> CatalogSnapshot:
    """Load the committed snapshot (or an explicit path) and verify integrity."""

    target = Path(path) if path is not None else snapshot_path(root)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise CatalogLoadError(f"cannot read snapshot {target}: {exc}") from exc
    return load_catalog_snapshot_json(text, source=str(target))
