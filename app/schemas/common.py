"""Reusable contract primitives shared by input and output schemas.

This module is the single home for structures that T3/T4/T6 import:
``Confidence``, ``ValueStatus``, ``SourceVersions``, ``TriState``,
``UtcDatetime``, ``TraceId``, normalised range/quantity bases, ``CurrencySpec``,
``Issue`` and ``InputAssessment``.

Strictness policy
-----------------
* No model coerces strings to numbers or numbers to strings; ``"true"`` /
  ``"yes"`` / ``1`` are rejected for boolean fields and ``"unknown"`` is the
  only string accepted by :data:`TriState`.
* Every model forbids unknown fields (``extra="forbid"``).
* Numeric values must be finite (no ``NaN`` / ``Infinity``).
* ``None`` never silently means zero/empty/false; explicit status fields carry
  unknown-ness where the domain allows it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    RootModel,
    StringConstraints,
    WithJsonSchema,
    JsonValue,
    field_validator,
    model_validator,
)

__all__ = [
    "ArtifactId",
    "CONTRACT_ID_PATTERN",
    "CONTRACT_SCHEMA_VERSION",
    "Confidence",
    "CurrencyCode",
    "CurrencySpec",
    "DIGEST_PATTERN",
    "Digest",
    "FIELD_PATH_PATTERN",
    "FiniteNumber",
    "FormulaReference",
    "ISSUE_CODE_PATTERN",
    "ISSUE_SEVERITY",
    "Issue",
    "IssueSeverity",
    "ISO8601_TZ_PATTERN",
    "InputAssessment",
    "JsonObject",
    "JsonValue",
    "MoneyRange",
    "NON_BLANK_SINGLE_LINE_PATTERN",
    "NonEmptyText",
    "NormalizedRange",
    "Quantity",
    "RuleReference",
    "SOURCE_KEY_PATTERN",
    "SOURCE_VERSION_PATTERN",
    "SourceVersions",
    "StrictBool",
    "StrictInt",
    "StrictModel",
    "TRI_STATE_UNKNOWN",
    "TRACE_ID_PATTERN",
    "TraceId",
    "TriState",
    "UtcDatetime",
    "ValueStatus",
    "VersionString",
    "canonical_json_digest",
    "ensure_finite_json_value",
    "ensure_unique",
    "non_blank_text",
    "stripped_text",
    "tristate_is_false",
    "tristate_is_true",
    "tristate_is_unknown",
]

CONTRACT_SCHEMA_VERSION = "1.0.0"

# ---------------------------------------------------------------------------
# Validation patterns
# ---------------------------------------------------------------------------
TRACE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
ISSUE_CODE_PATTERN = r"^[a-z][a-z0-9_]{0,127}$"
FIELD_PATH_PATTERN = r"^[a-z][a-z0-9_]*(\[\d*\])?(\.[a-z][a-z0-9_]*(\[\d*\])?)*$"
SOURCE_KEY_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
SOURCE_VERSION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,127}$"
NON_BLANK_SINGLE_LINE_PATTERN = r"^[^\r\n]*\S[^\r\n]*$"
ISO8601_TZ_PATTERN = (
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})$"
)
CONTRACT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
DIGEST_PATTERN = r"^sha256:[0-9a-f]{64}$"

ISSUE_SEVERITY = ("low", "medium", "high", "blocker")


class StrictModel(BaseModel):
    """Base model: forbid unknown fields, never accept extra payload."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------
class ValueStatus(str, Enum):
    """Explicit known/unknown marker for non-tristate fields."""

    KNOWN = "known"
    UNKNOWN = "unknown"


class Confidence(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class CurrencyCode(str, Enum):
    CNY = "CNY"
    USD = "USD"
    OTHER = "OTHER"


class IssueSeverity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    BLOCKER = "blocker"


# ---------------------------------------------------------------------------
# Strict scalar types
# ---------------------------------------------------------------------------
def _strict_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("must be a JSON integer")
    return value


def _strict_number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("must be a JSON number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("must be a finite number")
    return number


def _strict_bool(value: Any) -> bool:
    if type(value) is not bool:
        raise ValueError("must be a JSON boolean")
    return value


StrictInt = Annotated[int, BeforeValidator(_strict_int)]
# NOTE: keep this alias free of ``Field(...)`` metadata.  A ``FieldInfo``
# instance inside an ``Annotated`` alias is shared by every field that uses the
# alias, and Pydantic 2.10 mutates it when a field adds a default (for example
# ``latency_base_ms: FiniteNumber = 20.0``), which would leak that default and
# strip constraints onto unrelated fields.  Skips/NaN/Infinity are rejected by
# the strict validator below at runtime.
FiniteNumber = Annotated[float, BeforeValidator(_strict_number)]
StrictBool = Annotated[bool, BeforeValidator(_strict_bool)]

# ---------------------------------------------------------------------------
# Tri-state (true / false / "unknown")
# ---------------------------------------------------------------------------
TRI_STATE_UNKNOWN = "unknown"


def _validate_tristate(value: Any) -> bool | str:
    if type(value) is bool:
        return value
    if isinstance(value, str) and value == TRI_STATE_UNKNOWN:
        return value
    raise ValueError(
        "TriState must be a JSON boolean (true/false) or the exact string 'unknown'"
    )


TriState = Annotated[
    bool | Literal["unknown"],
    BeforeValidator(_validate_tristate),
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "boolean"},
                {"const": "unknown", "type": "string"},
            ]
        }
    ),
]


def tristate_is_unknown(value: bool | str) -> bool:
    return value == TRI_STATE_UNKNOWN


def tristate_is_true(value: bool | str) -> bool:
    return value is True


def tristate_is_false(value: bool | str) -> bool:
    return value is False


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------
def non_blank_text(max_length: int):
    """Single-line string, 1..max_length chars, at least one non-space char.

    The value is stored verbatim (no trimming, no HTML escaping): user text is
    data only.  Whitespace-only strings are rejected by the pattern.
    """
    return Annotated[
        str,
        Field(
            min_length=1,
            max_length=max_length,
            pattern=NON_BLANK_SINGLE_LINE_PATTERN,
        ),
    ]


def stripped_text(max_length: int):
    """Text whose leading/trailing whitespace is removed before validation."""

    def _strip(value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    return Annotated[
        str,
        BeforeValidator(_strip),
        Field(
            min_length=1,
            max_length=max_length,
            pattern=NON_BLANK_SINGLE_LINE_PATTERN,
        ),
    ]


NonEmptyText = non_blank_text(500)
TraceId = Annotated[
    str,
    StringConstraints(pattern=TRACE_ID_PATTERN, min_length=1, max_length=128),
]

FieldPath = Annotated[str, StringConstraints(pattern=FIELD_PATH_PATTERN)]

# Stable identifiers for derived output contracts (recommendation ids, snapshot
# ids, component/template ids, formula ids ...).  Values are opaque to the
# schema but must be URL/JSON-key safe and non-empty.
ArtifactId = Annotated[
    str, StringConstraints(pattern=CONTRACT_ID_PATTERN, min_length=1, max_length=128)
]
# Version strings (semver, dates, content versions) - same policy as
# SourceVersions values, exposed as a named type for output contracts.
VersionString = Annotated[
    str, StringConstraints(pattern=SOURCE_VERSION_PATTERN, min_length=1, max_length=128)
]
# SHA-256 content digest in the canonical form ``sha256:<64 lowercase hex>``.
Digest = Annotated[str, StringConstraints(pattern=DIGEST_PATTERN)]
JsonObject = dict[str, JsonValue]


def ensure_finite_json_value(value: Any) -> Any:
    """Reject NaN/Infinity anywhere inside a JSON-like value tree.

    ``pydantic.JsonValue`` accepts Python floats; JSON does not allow NaN or
    Infinity, so every output contract that carries an opaque JSON payload
    (rule/catalog snapshots, component configuration, calculation parameters)
    runs this check.  Returns the value unchanged for convenient chaining.
    """

    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON values must not contain NaN or Infinity")
    elif isinstance(value, dict):
        for item in value.values():
            ensure_finite_json_value(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            ensure_finite_json_value(item)
    return value


def canonical_json_digest(value: Any) -> str:
    """Return ``sha256:<hex>`` of the canonical JSON serialisation of *value*.

    Canonical form (shared with T4 catalog snapshots and T6 case loaders):
    UTF-8, keys sorted, ``","``/``":"`` separators without extra whitespace,
    non-ASCII characters kept literal (``ensure_ascii=False``), no NaN/Inf.
    The digest covers the payload object itself, not surrounding envelope
    metadata.
    """

    ensure_finite_json_value(value)
    text = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def ensure_unique(values: list[Any]) -> list[Any]:
    """Reject duplicate list items while preserving order."""
    if len(values) != len(set(values)):
        raise ValueError("duplicate items are not allowed")
    return values


# ---------------------------------------------------------------------------
# Timezone-aware ISO8601 datetime, normalised to UTC
# ---------------------------------------------------------------------------
def _parse_utc_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:  # pragma: no cover - message asserted in tests
            raise ValueError(
                "must be an ISO8601 datetime string with a timezone offset"
            ) from exc
    else:
        raise ValueError("must be an ISO8601 datetime string with a timezone offset")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("datetime must include an explicit timezone offset")
    return parsed.astimezone(timezone.utc)


def _serialize_utc_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


UtcDatetime = Annotated[
    datetime,
    BeforeValidator(_parse_utc_datetime),
    PlainSerializer(_serialize_utc_datetime, return_type=str, when_used="json"),
    WithJsonSchema(
        {
            "type": "string",
            "format": "date-time",
            "pattern": ISO8601_TZ_PATTERN,
        }
    ),
]


# ---------------------------------------------------------------------------
# Source versions
# ---------------------------------------------------------------------------
class SourceVersions(RootModel[dict[str, str]]):
    """Version map of the sources/options that produced a snapshot.

    Keys: lower_snake identifiers (``profile_schema``, ``option_set``,
    ``catalog_snapshot`` ...).  Values: non-empty version strings such as
    ``"1.0.0"`` or ``"2026-12-15"``.  Must contain at least one entry.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "type": "object",
            "minProperties": 1,
            "maxProperties": 50,
            "propertyNames": {"pattern": SOURCE_KEY_PATTERN},
            "additionalProperties": {"type": "string", "pattern": SOURCE_VERSION_PATTERN},
        }
    )

    @field_validator("root")
    @classmethod
    def _validate_versions(cls, value: dict[str, str]) -> dict[str, str]:
        if not value:
            raise ValueError("source_versions must not be empty")
        if len(value) > 50:
            raise ValueError("source_versions must not contain more than 50 entries")
        for key, version in value.items():
            if not isinstance(key, str) or not re.fullmatch(SOURCE_KEY_PATTERN, key):
                raise ValueError(f"invalid source_versions key: {key!r}")
            if not isinstance(version, str) or not re.fullmatch(
                SOURCE_VERSION_PATTERN, version
            ):
                raise ValueError(f"invalid source_versions value for {key!r}")
        return value


# ---------------------------------------------------------------------------
# Currency
# ---------------------------------------------------------------------------
class CurrencySpec(StrictModel):
    """Currency selector: CNY, USD or OTHER with required free-text code."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: CurrencyCode
    other_text: non_blank_text(20) | None = None

    @model_validator(mode="after")
    def _check_other(self) -> "CurrencySpec":
        if self.code is CurrencyCode.OTHER:
            if self.other_text is None:
                raise ValueError("other_text is required when currency code is OTHER")
        elif self.other_text is not None:
            raise ValueError("other_text must be null unless currency code is OTHER")
        return self


# ---------------------------------------------------------------------------
# Normalised range and quantity primitives
# ---------------------------------------------------------------------------
class NormalizedRange(StrictModel):
    """Base for normalised numeric ranges.

    Subclasses pin ``unit`` (Literal), optionally override ``lower``/``upper``
    with integer types, and set ``PRESETS`` / ``MAX_VALUE`` / ``ALLOW_ZERO``.

    Contract:
    * ``value_status="unknown"`` -> ``preset``, ``lower``, ``upper`` are null
      and both inclusive flags are false.
    * ``value_status="known"`` -> either a ``preset`` (whose canonical bounds
      are filled in; any supplied bound must match the preset) or custom
      ``lower``/``upper`` bounds of which at least one is non-null.
    * Bounds are non-negative, finite, ordered (``lower <= upper``) and must
      not describe an empty interval.  Zero is rejected unless the field
      declares ``ALLOW_ZERO = True``; for fields that require positive values,
      ``lower = 0`` is only accepted with ``lower_inclusive = false``.
    * A null bound implies ``*_inclusive = false``.
    """

    value_status: ValueStatus
    preset: str | None = None
    lower: FiniteNumber | None = None
    upper: FiniteNumber | None = None
    lower_inclusive: StrictBool = True
    upper_inclusive: StrictBool = True
    unit: str

    PRESETS: ClassVar[dict[str, dict[str, Any]]] = {}
    MAX_VALUE: ClassVar[float | None] = None
    ALLOW_ZERO: ClassVar[bool] = True

    @model_validator(mode="before")
    @classmethod
    def _normalize_bounds(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        status = raw.get("value_status")
        status_value = status.value if isinstance(status, ValueStatus) else status
        preset = raw.get("preset")
        if status_value == "unknown":
            if preset is not None:
                raise ValueError("an unknown range must not declare a preset")
            if raw.get("lower") is not None or raw.get("upper") is not None:
                raise ValueError("an unknown range must not declare bounds")
            for key in ("lower_inclusive", "upper_inclusive"):
                if raw.get(key) is True:
                    raise ValueError(f"an unknown range must not declare {key}=true")
                raw[key] = False
            raw["preset"] = None
            return raw
        if status_value == "known":
            if preset is not None:
                if not isinstance(preset, str) or preset not in cls.PRESETS:
                    raise ValueError(f"unknown preset {preset!r}")
                spec = cls.PRESETS[preset]
                for key in ("lower", "upper", "lower_inclusive", "upper_inclusive"):
                    if key in raw and raw[key] is not None:
                        if raw[key] != spec[key]:
                            raise ValueError(
                                f"preset {preset!r} requires {key}={spec[key]!r}, "
                                f"got {raw[key]!r}"
                            )
                    raw[key] = spec[key]
                return raw
            for bound_key, inclusive_key in (
                ("lower", "lower_inclusive"),
                ("upper", "upper_inclusive"),
            ):
                bound = raw.get(bound_key)
                inclusive = raw.get(inclusive_key)
                if bound is None:
                    if inclusive is True:
                        raise ValueError(
                            f"{inclusive_key} must be false when {bound_key} is null"
                        )
                    raw[inclusive_key] = False
                elif inclusive is None:
                    raw[inclusive_key] = True
            return raw
        return raw

    @model_validator(mode="after")
    def _validate_bounds(self) -> "NormalizedRange":
        if self.value_status is ValueStatus.UNKNOWN:
            if (
                self.preset is not None
                or self.lower is not None
                or self.upper is not None
                or self.lower_inclusive
                or self.upper_inclusive
            ):
                raise ValueError(
                    "an unknown range must not carry preset, bounds or inclusive flags"
                )
            return self
        if self.lower is None and self.upper is None:
            raise ValueError("a known range must have at least one bound")
        for name, value, inclusive in (
            ("lower", self.lower, self.lower_inclusive),
            ("upper", self.upper, self.upper_inclusive),
        ):
            if value is None:
                if inclusive:
                    raise ValueError(
                        f"{name}_inclusive must be false when {name} is null"
                    )
                continue
            if value < 0:
                raise ValueError(f"{name} must not be negative")
            if value == 0 and not self.ALLOW_ZERO:
                if not (name == "lower" and not inclusive):
                    raise ValueError(f"{name} must be greater than 0")
            if self.MAX_VALUE is not None and value > self.MAX_VALUE:
                raise ValueError(f"{name} must not exceed {self.MAX_VALUE}")
        if self.lower is not None and self.upper is not None:
            if self.lower > self.upper:
                raise ValueError("lower must not exceed upper")
            if self.lower == self.upper and not (
                self.lower_inclusive and self.upper_inclusive
            ):
                raise ValueError("range bounds describe an empty interval")
        return self


class Quantity(StrictModel):
    """Single scalar quantity with explicit known/unknown status."""

    value_status: ValueStatus
    value: FiniteNumber | None = None
    unit: str

    MAX_VALUE: ClassVar[float | None] = None
    ALLOW_ZERO: ClassVar[bool] = True

    @model_validator(mode="before")
    @classmethod
    def _normalize_quantity(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        status = raw.get("value_status")
        status_value = status.value if isinstance(status, ValueStatus) else status
        if status_value == "unknown":
            if raw.get("value") is not None:
                raise ValueError("an unknown quantity must have value=null")
            raw["value"] = None
        return raw

    @model_validator(mode="after")
    def _validate_quantity(self) -> "Quantity":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.value is not None:
                raise ValueError("an unknown quantity must have value=null")
            return self
        if self.value is None:
            raise ValueError("a known quantity requires a value")
        if self.value < 0:
            raise ValueError("value must not be negative")
        if self.value == 0 and not self.ALLOW_ZERO:
            raise ValueError("value must be greater than 0")
        if self.MAX_VALUE is not None and self.value > self.MAX_VALUE:
            raise ValueError(f"value must not exceed {self.MAX_VALUE}")
        return self


class MoneyRange(NormalizedRange):
    """Monetary range in the major currency unit with an explicit currency.

    Reusable by cost estimates: ``value_status="unknown"`` keeps ``lower`` and
    ``upper`` null; known ranges carry non-negative finite bounds in the major
    unit of ``currency`` (CNY -> 元, USD -> 美元), never in 万.
    """

    currency: CurrencySpec
    unit: Literal["major"]
    ALLOW_ZERO = True
    MAX_VALUE = 1_000_000_000_000.0


# ---------------------------------------------------------------------------
# Traceability references shared by output contracts
# ---------------------------------------------------------------------------
class RuleReference(StrictModel):
    """A rule must always be referenced by both id and version."""

    rule_id: ArtifactId
    rule_version: VersionString


class FormulaReference(StrictModel):
    """A calculation formula must always be referenced by id and version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    formula_id: ArtifactId
    formula_version: VersionString


# ---------------------------------------------------------------------------
# Issues and the input assessment
# ---------------------------------------------------------------------------
class Issue(StrictModel):
    """Stable, machine-readable finding used by conflicts/confirmations/warnings."""

    code: Annotated[str, StringConstraints(pattern=ISSUE_CODE_PATTERN)]
    message: non_blank_text(500)
    field_paths: Annotated[
        list[FieldPath],
        Field(default_factory=list, max_length=50),
        AfterValidator(ensure_unique),
    ] = Field(default_factory=list)
    suggestion: non_blank_text(500) | None = None
    severity: IssueSeverity | None = None


class InputAssessment(StrictModel):
    """Result of :func:`app.schemas.company_profile.assess_company_profile`.

    ``status`` is ``blocked`` if and only if ``hard_conflicts`` is non-empty.
    ``unknown`` is never equal to ``false`` or ``true``: unknown safety fields
    are listed in ``unknown_fields`` and, where confirmation is necessary, in
    ``required_confirmations`` without producing a hard conflict.
    """

    assessment_version: Literal["1.0.0"] = "1.0.0"
    status: Literal["ready", "blocked"]
    hard_conflicts: list[Issue] = Field(default_factory=list)
    required_confirmations: list[Issue] = Field(default_factory=list)
    unknown_fields: Annotated[
        list[FieldPath], AfterValidator(ensure_unique)
    ] = Field(default_factory=list)
    warnings: list[Issue] = Field(default_factory=list)

    @model_validator(mode="after")
    def _status_matches_conflicts(self) -> "InputAssessment":
        if self.status == "blocked" and not self.hard_conflicts:
            raise ValueError("status=blocked requires at least one hard conflict")
        if self.status == "ready" and self.hard_conflicts:
            raise ValueError("status=ready must not carry hard conflicts")
        return self
