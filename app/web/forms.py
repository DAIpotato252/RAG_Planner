"""Schema-driven form metadata for the eight-step wizard pages.

The Pydantic profile models (``app.schemas.company_profile``) plus their
``x-ui`` metadata are the single source of truth for controls, options,
conditional visibility, ranges and presets. This module only *derives* a JSON
friendly descriptor tree from them; it never re-declares field rules by hand.
The browser renderer consumes the descriptors returned by
``build_wizard_meta()``.
"""

from __future__ import annotations

import types
import typing
from functools import lru_cache
from typing import Any

from pydantic import BaseModel
from pydantic.fields import FieldInfo

from app.schemas import company_profile
from app.services.wizard_store import GROUP_MODELS, STEP_TO_GROUP
from app.web import labels

_ASSUMPTIONS_MAX_ITEMS = 50
_ASSUMPTIONS_MAX_LENGTH = 500

_CONDITION_KEYS = frozenset({"equals", "in", "contains", "contains_any"})


# ---------------------------------------------------------------------------
# Annotation helpers
# ---------------------------------------------------------------------------
def _unwrap(annotation: Any) -> tuple[Any, list[Any], bool]:
    """Strip Annotated / Optional wrappers.

    Returns ``(core, metadata, optional)`` where ``metadata`` contains the
    constraint objects that applied to the *current* level (outer Annotated
    wrappers only; item constraints are collected by the caller).
    """
    metas: list[Any] = []
    optional = False
    ann = annotation
    while True:
        origin = typing.get_origin(ann)
        if origin is typing.Annotated:
            args = typing.get_args(ann)
            ann = args[0]
            for extra in args[1:]:
                if isinstance(extra, FieldInfo):
                    metas.extend(extra.metadata)
                else:
                    metas.append(extra)
            continue
        if origin in (typing.Union, types.UnionType):
            args = typing.get_args(ann)
            non_none = [a for a in args if a is not type(None)]
            if len(non_none) == 1:
                if len(args) != len(non_none):
                    optional = True
                ann = non_none[0]
                continue
        break
    return ann, metas, optional


def _constraints(metas: list[Any]) -> dict[str, Any]:
    """Extract the constraints relevant to the form renderer."""
    out: dict[str, Any] = {
        "min_length": None,
        "max_length": None,
        "min_value": None,
        "max_value": None,
        "min_exclusive": False,
        "max_exclusive": False,
        "pattern": None,
    }
    for meta in metas:
        if isinstance(meta, FieldInfo):
            nested = _constraints(list(meta.metadata))
            _merge_constraints(out, nested)
            continue
        pattern = getattr(meta, "pattern", None)
        if isinstance(pattern, str) and out["pattern"] is None:
            out["pattern"] = pattern
        min_length = getattr(meta, "min_length", None)
        if isinstance(min_length, int) and not isinstance(min_length, bool):
            if out["min_length"] is None or min_length > out["min_length"]:
                out["min_length"] = min_length
        max_length = getattr(meta, "max_length", None)
        if isinstance(max_length, int) and not isinstance(max_length, bool):
            if out["max_length"] is None or max_length < out["max_length"]:
                out["max_length"] = max_length
        ge = getattr(meta, "ge", None)
        gt = getattr(meta, "gt", None)
        le = getattr(meta, "le", None)
        lt = getattr(meta, "lt", None)
        if isinstance(ge, (int, float)) and not isinstance(ge, bool):
            if out["min_value"] is None or ge > out["min_value"]:
                out["min_value"] = ge
                out["min_exclusive"] = False
        if isinstance(gt, (int, float)) and not isinstance(gt, bool):
            if out["min_value"] is None or gt >= out["min_value"]:
                out["min_value"] = gt
                out["min_exclusive"] = True
        if isinstance(le, (int, float)) and not isinstance(le, bool):
            if out["max_value"] is None or le < out["max_value"]:
                out["max_value"] = le
                out["max_exclusive"] = False
        if isinstance(lt, (int, float)) and not isinstance(lt, bool):
            if out["max_value"] is None or lt <= out["max_value"]:
                out["max_value"] = lt
                out["max_exclusive"] = True
    return out


def _merge_constraints(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key in ("min_length", "max_length"):
        value = source.get(key)
        if value is None:
            continue
        if target[key] is None:
            target[key] = value
        elif key == "min_length":
            target[key] = max(target[key], value)
        else:
            target[key] = min(target[key], value)
    for key in ("min_value", "max_value"):
        value = source.get(key)
        if value is None:
            continue
        if target[key] is None:
            target[key] = value
            target["min_exclusive" if key == "min_value" else "max_exclusive"] = source[
                "min_exclusive" if key == "min_value" else "max_exclusive"
            ]
        elif key == "min_value":
            if value > target[key]:
                target[key] = value
                target["min_exclusive"] = source["min_exclusive"]
        else:
            if value < target[key]:
                target[key] = value
                target["max_exclusive"] = source["max_exclusive"]
    if target["pattern"] is None and source.get("pattern"):
        target["pattern"] = source["pattern"]


def _is_enum_type(core: Any) -> bool:
    import enum

    return isinstance(core, type) and issubclass(core, enum.Enum)


def _is_model_type(core: Any) -> bool:
    """True when ``core`` is a Pydantic model *class* (not an instance)."""
    return isinstance(core, type) and issubclass(core, BaseModel)


def _enum_options(enum_cls: Any) -> list[dict[str, Any]]:
    table = labels.ENUM_LABELS.get(enum_cls.__name__, {})
    options: list[dict[str, Any]] = []
    for member in enum_cls:
        value = member.value
        options.append(
            {
                "value": value,
                "label": table.get(value, str(value)),
                "exclusive": value in labels.EXCLUSIVE_VALUES,
            }
        )
    return options


def _literal_options(core: Any, unit: str | None = None) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    for value in typing.get_args(core):
        label = str(value)
        if unit:
            label = f"{label} {unit}"
        options.append({"value": value, "label": label, "exclusive": False})
    return options


def _unit_of(core: Any, meta: dict[str, Any]) -> str | None:
    unit = meta.get("unit")
    if isinstance(unit, str) and unit:
        return unit
    fields = getattr(core, "model_fields", None)
    if fields and "unit" in fields:
        ann = fields["unit"].annotation
        ann, _, _ = _unwrap(ann)
        args = typing.get_args(ann)
        if args and all(isinstance(a, str) for a in args):
            return args[0]
    return None


def _label(path: str, meta: dict[str, Any], key: str) -> str:
    override = labels.FIELD_LABEL_OVERRIDES.get(path)
    if override:
        return override
    label = meta.get("label")
    if isinstance(label, str) and label:
        return label
    return key.replace("_", " ")


def _default_control(core: Any, is_optional: bool) -> str:
    if _is_enum_type(core):
        return "single_select"
    if core is bool:
        return "boolean"
    if core in (int, float):
        return "numeric"
    if core is str:
        return "text"
    if typing.get_origin(core) is typing.Literal:
        return "single_select"
    return "text"


# ---------------------------------------------------------------------------
# Field descriptor builder
# ---------------------------------------------------------------------------
def _build_field(key: str, field: FieldInfo, path: str) -> dict[str, Any]:
    meta_raw = field.json_schema_extra or {}
    meta: dict[str, Any] = meta_raw.get("x-ui", {}) if isinstance(meta_raw, dict) else {}
    core, metas, _ = _unwrap(field.annotation)
    outer = _constraints(list(field.metadata))
    _merge_constraints(outer, _constraints(metas))

    desc: dict[str, Any] = {
        "key": key,
        "path": path,
        "label": _label(path, meta, key),
        "hint": labels.FIELD_HINTS.get(path),
        "control": meta.get("control"),
        "kind": "scalar",
        "required": bool(field.is_required() or meta.get("required")),
        "show_when": meta.get("show_when"),
        "required_when": meta.get("required_when"),
        "unknown_handling": meta.get("unknown_handling"),
        "normalization": meta.get("normalization"),
        "system_managed": bool(meta.get("system_managed")),
        "unit": None,
        "unit_label": None,
        "allowed_range": meta.get("allowed_range"),
        "presets": meta.get("presets"),
        "supports_custom": bool(meta.get("supports_custom", False)),
        "options": None,
        "default_order": None,
        "fields": None,
        "min_length": None,
        "max_length": None,
        "min_items": None,
        "max_items": None,
        "item_min_length": None,
        "item_max_length": None,
        "min_value": None,
        "max_value": None,
        "min_exclusive": outer["min_exclusive"],
        "max_exclusive": outer["max_exclusive"],
        "integer": None,
        "currency_required": False,
        "pattern": None,
        "quantity": False,
    }

    control = meta.get("control")
    origin = typing.get_origin(core)

    # --- special composite widgets declared by x-ui control -------------
    if control == "priority_rank":
        desc["kind"] = "scalar"
        desc["control"] = "priority_rank"
        desc["default_order"] = list(labels.PRIORITY_DEFAULT_ORDER)
        dims = getattr(company_profile, "PreferenceDimension", None)
        if dims is not None and _is_enum_type(dims):
            desc["options"] = _enum_options(dims)
        return desc

    if control == "range":
        desc["kind"] = "scalar"
        desc["control"] = "range"
        unit = _unit_of(core, meta)
        desc["unit"] = unit
        desc["unit_label"] = labels.UNIT_LABELS.get(unit, unit) if unit else None
        fields = getattr(core, "model_fields", None) or {}
        desc["currency_required"] = "currency" in fields
        desc["options"] = []
        return desc

    if control == "numeric" or (control is None and core in (int, float)):
        if isinstance(core, type) and issubclass(core, BaseModel):
            # ``Quantity`` subclasses ({value_status, value, unit}) carry the
            # "numeric" control but are objects, not bare numbers.
            desc["kind"] = "quantity"
            desc["control"] = "quantity"
            desc["unit"] = _unit_of(core, meta)
            desc["unit_label"] = labels.UNIT_LABELS.get(desc["unit"], desc["unit"]) if desc["unit"] else None
            desc["fields"] = _build_model_fields(core, path)
            desc["quantity"] = True
            return desc
        desc["kind"] = "scalar"
        desc["control"] = "numeric"
        unit = _unit_of(core, meta)
        desc["unit"] = unit
        desc["unit_label"] = labels.UNIT_LABELS.get(unit, unit) if unit else None
        numeric = isinstance(core, type) and issubclass(core, (int, float))
        desc["integer"] = core is int or (isinstance(core, type) and issubclass(core, int))
        if desc["allowed_range"] is None and numeric:
            desc["allowed_range"] = {}
        desc["min_value"] = outer["min_value"]
        desc["max_value"] = outer["max_value"]
        desc["min_exclusive"] = outer["min_exclusive"]
        desc["max_exclusive"] = outer["max_exclusive"]
        return desc

    if control == "time_window" and _is_model_type(core):
        # PeakWindow-like model rendered by the dedicated time-window widget.
        desc["kind"] = "model"
        desc["control"] = "time_window"
        desc["fields"] = _build_model_fields(core, path)
        desc["min_length"] = outer["min_length"]
        desc["max_length"] = outer["max_length"]
        return desc

    if _is_model_type(core):
        desc["kind"] = "model"
        desc["control"] = control or "model"
        desc["fields"] = _build_model_fields(core, path)
        desc["min_length"] = outer["min_length"]
        desc["max_length"] = outer["max_length"]
        return desc

    if origin in (list, tuple):
        args = [a for a in typing.get_args(core) if a is not Ellipsis]
        if not args:
            desc["kind"] = "model_list"
            desc["control"] = control or "list"
            desc["fields"] = []
            return desc
        item_core, item_metas, _ = _unwrap(args[0])
        item_cons = _constraints(item_metas)
        if _is_model_type(item_core):
            desc["kind"] = "model_list"
            desc["control"] = control or "device_group_list"
            desc["fields"] = _build_model_fields(item_core, path + "[]", in_list=True)
            desc["min_items"] = outer["min_length"]
            desc["max_items"] = outer["max_length"]
            return desc
        if _is_enum_type(item_core):
            desc["kind"] = "scalar"
            desc["control"] = control or "multi_select"
            desc["options"] = _enum_options(item_core)
            desc["min_items"] = outer["min_length"]
            desc["max_items"] = outer["max_length"]
            return desc
        # Free-text list (e.g. update_frequency_details).
        desc["kind"] = "scalar"
        desc["control"] = "text_list"
        desc["min_items"] = outer["min_length"]
        desc["max_items"] = outer["max_length"]
        desc["item_min_length"] = item_cons["min_length"]
        desc["item_max_length"] = item_cons["max_length"]
        return desc

    # --- scalar leaves ---------------------------------------------------
    if control is None:
        if _is_enum_type(core):
            control = "single_select"
        elif core is bool:
            control = "boolean"
        elif core is str:
            control = "text"
        else:
            control = "text"
    desc["control"] = control

    if _is_enum_type(core):
        desc["options"] = _enum_options(core)
    elif typing.get_origin(core) is typing.Literal:
        desc["options"] = _literal_options(core)
    elif control == "tri_state":
        desc["options"] = [
            {"value": True, "label": "是", "exclusive": False},
            {"value": False, "label": "否", "exclusive": False},
            {"value": "unknown", "label": "不清楚 / 暂不确定", "exclusive": False},
        ]

    if control in (
        "text",
        "catalog_picker",
        "file_directory_authorization",
        "time_window",
    ):
        desc["min_length"] = outer["min_length"]
        desc["max_length"] = outer["max_length"]
        desc["pattern"] = outer["pattern"]
    if control in ("single_select", "multi_select"):
        if meta.get("unknown_handling") == "value_status":
            desc["value_status"] = True
    if isinstance(core, type) and issubclass(core, bool):
        desc["control"] = "boolean" if control not in ("tri_state",) else "tri_state"
    return desc


def _build_model_fields(model_cls: Any, prefix: str, *, in_list: bool = False) -> list[dict[str, Any]]:
    """Build child descriptors of a Pydantic model.

    ``prefix`` is already the descriptor prefix: for a list item model it ends
    with ``[]`` (e.g. ``deployment.servers[]``); child paths append ``.key``.
    """
    fields: list[dict[str, Any]] = []
    for key, field in model_cls.model_fields.items():
        path = f"{prefix}.{key}"
        fields.append(_build_field(key, field, path))
    if in_list:
        for item in fields:
            item.setdefault("in_list", True)
    return fields


# ---------------------------------------------------------------------------
# Step metadata
# ---------------------------------------------------------------------------
def _collect_index(fields: list[dict[str, Any]], index: dict[str, str]) -> None:
    for field in fields:
        if field["path"] not in index:
            index[field["path"]] = field["label"]
        children = field.get("fields")
        if children:
            _collect_index(children, index)


def build_wizard_meta() -> dict[str, Any]:
    """Return the complete form metadata consumed by the wizard page."""
    steps: list[dict[str, Any]] = []
    field_index: dict[str, str] = {}
    for step in range(1, 8):
        group = STEP_TO_GROUP[step]
        model_cls = GROUP_MODELS[group]
        fields = _build_model_fields(model_cls, group)
        _collect_index(fields, field_index)
        steps.append(
            {
                "step": step,
                "group": group,
                "title": labels.STEP_TITLES[step],
                "icon": labels.STEP_ICONS.get(step, str(step)),
                "fields": fields,
            }
        )
        field_index.setdefault(group, labels.STEP_TITLES[step])
    steps.append(
        {
            "step": 8,
            "group": None,
            "title": labels.STEP_TITLES[8],
            "icon": labels.STEP_ICONS.get(8, "⑧"),
            "fields": [],
        }
    )
    return {
        "steps": steps,
        "field_index": field_index,
        "group_labels": {s["group"]: s["title"] for s in steps if s["group"]},
        "envelope": {
            "assumptions": {
                **labels.ENVELOPE_LABELS["assumptions"],
                "max_items": _ASSUMPTIONS_MAX_ITEMS,
                "max_length": _ASSUMPTIONS_MAX_LENGTH,
            },
            "confidence": dict(labels.ENVELOPE_LABELS["confidence"]),
        },
        "labels": {
            "tier": labels.TIER_LABELS,
            "tier_status": labels.TIER_STATUS_LABELS,
            "severity": labels.SEVERITY_LABELS,
            "recommendation_status": labels.RECOMMENDATION_STATUS_LABELS,
            "validation_status": labels.VALIDATION_STATUS_LABELS,
            "step_status": labels.STEP_STATUS_LABELS,
            "draft_status": labels.DRAFT_STATUS_LABELS,
            "confidence": labels.CONFIDENCE_LABELS,
            "unit": labels.UNIT_LABELS,
            "step_titles": {str(k): v for k, v in labels.STEP_TITLES.items()},
            "envelope": labels.ENVELOPE_LABELS,
        },
    }
@lru_cache(maxsize=1)
def get_form_meta() -> dict[str, Any]:
    """Cached metadata (the profile schema is static at runtime)."""
    return build_wizard_meta()
