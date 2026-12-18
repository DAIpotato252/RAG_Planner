"""Strict, bounded import/validation for DocumentProfile JSON.

Used by the stage-5 import path (wizard step 7) and by the contract tests.  The
module is defensive against hostile JSON:

* size: at most :data:`DOCUMENT_PROFILE_MAX_BYTES` UTF-8 bytes;
* nesting depth: at most :data:`DOCUMENT_PROFILE_MAX_DEPTH` container levels;
* errors: at most :data:`DOCUMENT_PROFILE_MAX_ERRORS` issues are reported;
* NaN / Infinity literals and duplicate object keys are rejected while parsing;
* validation runs both the exported JSON Schema (Draft 2020-12) and the
  runtime Pydantic model in :mod:`app.schemas.document_profile`.

Issues contain a field path and a fixed, value-independent message.  They
never echo document content, rejected values, or filesystem paths.  Pydantic
messages are additionally flattened to a single line and truncated.

No network or filesystem access happens in :func:`validate_document_profile`
or :func:`parse_document_profile_json`; only :func:`load_document_profile`
reads a bounded local file.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from app.schemas.document_profile import (
    DocumentProfile,
    export_document_profile_schema,
)

__all__ = [
    "DOCUMENT_PROFILE_MAX_BYTES",
    "DOCUMENT_PROFILE_MAX_DEPTH",
    "DOCUMENT_PROFILE_MAX_ERRORS",
    "DocumentProfileValidationError",
    "ProfileValidationIssue",
    "json_nesting_depth",
    "load_document_profile",
    "parse_document_profile_json",
    "serialize_document_profile",
    "validate_document_profile",
]

#: Maximum accepted UTF-8 payload size (1 MB, matching the wizard body cap).
DOCUMENT_PROFILE_MAX_BYTES = 1_000_000
#: Maximum container nesting depth (objects/arrays).
DOCUMENT_PROFILE_MAX_DEPTH = 16
#: Maximum reported issues (larger payloads are truncated).
DOCUMENT_PROFILE_MAX_ERRORS = 50
#: Maximum length of a single sanitized issue message.
_MAX_MESSAGE_CHARS = 300

_INVALID_JSON_MESSAGE = "payload is not valid JSON"
_NON_FINITE_MESSAGE = "NaN and Infinity are not allowed"
_DUPLICATE_KEY_MESSAGE = "duplicate JSON object keys are not allowed"
_DEPTH_MESSAGE = "JSON nesting exceeds the supported depth"
_TOO_LARGE_MESSAGE = "payload exceeds the DocumentProfile size limit"
_ENCODING_MESSAGE = "payload must be valid UTF-8"
_NOT_READABLE_MESSAGE = "profile file could not be read"


@dataclass(frozen=True)
class ProfileValidationIssue:
    """One sanitized validation issue (path + fixed message, no raw value)."""

    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"field": self.field, "message": self.message}


class DocumentProfileValidationError(ValueError):
    """Raised when a DocumentProfile payload violates the contract or limits."""

    def __init__(self, issues: Iterable[ProfileValidationIssue]):
        self.issues: list[ProfileValidationIssue] = list(issues)[
            :DOCUMENT_PROFILE_MAX_ERRORS
        ]
        super().__init__(
            f"DocumentProfile validation failed ({len(self.issues)} issue(s))"
        )

    def to_dict(self) -> dict[str, Any]:
        """Structured, non-sensitive details for an API error response."""
        return {
            "errors": [issue.to_dict() for issue in self.issues],
            "error_count": len(self.issues),
        }


def json_nesting_depth(value: Any) -> int:
    """Return the container nesting depth of a decoded JSON value.

    Scalars count as 0; each enclosing object or array adds 1.  Iterative
    traversal keeps the check safe for deeply nested input; shared/cyclic
    containers (not produced by ``json.loads``) are visited once.
    """
    max_depth = 0
    seen: set[int] = set()
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        if isinstance(current, dict):
            marker = id(current)
            if marker in seen:
                continue
            seen.add(marker)
            next_depth = depth + 1
            if next_depth > max_depth:
                max_depth = next_depth
            stack.extend((item, next_depth) for item in current.values())
        elif isinstance(current, list):
            marker = id(current)
            if marker in seen:
                continue
            seen.add(marker)
            next_depth = depth + 1
            if next_depth > max_depth:
                max_depth = next_depth
            stack.extend((item, next_depth) for item in current)
    return max_depth


def _format_path(parts: Iterable[Any]) -> str:
    """Render a schema path like ``$.files[0].metrics.page_count``."""
    rendered = "$"
    for part in parts:
        if isinstance(part, bool):
            # ``bool`` is an ``int`` subclass; it never appears in JSON Schema paths.
            rendered += f".{str(part).lower()}"
        elif isinstance(part, int):
            rendered += f"[{part}]"
        elif isinstance(part, str):
            rendered += f".{part}"
    return rendered


def _sanitize_message(message: str) -> str:
    cleaned = " ".join(message.replace("\r", " ").replace("\n", " ").split())
    if cleaned.startswith("Value error, "):
        cleaned = cleaned[len("Value error, ") :]
    if not cleaned:
        cleaned = "failed validation"
    if len(cleaned) > _MAX_MESSAGE_CHARS:
        cleaned = cleaned[: _MAX_MESSAGE_CHARS - 1] + "…"
    return cleaned


@lru_cache(maxsize=1)
def _profile_schema_validator() -> Draft202012Validator:
    schema = export_document_profile_schema()
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _schema_issue(error: Any) -> ProfileValidationIssue:
    """Map a jsonschema error to a value-independent issue."""
    validator = error.validator
    path_parts = list(error.absolute_path)
    message: str
    if validator == "required":
        instance = error.instance
        missing = [
            name
            for name in error.validator_value
            if isinstance(name, str)
            and not (isinstance(instance, dict) and name in instance)
        ]
        if missing:
            path_parts.append(missing[0])
        message = "is required"
    elif validator == "additionalProperties":
        message = "unknown field is not allowed"
    elif validator == "type":
        message = "must be of the expected type"
    elif validator == "enum":
        message = "must be one of the allowed enum values"
    elif validator == "const":
        message = "must equal the fixed allowed value"
    elif validator == "pattern":
        message = "does not match the required format"
    elif validator in ("minLength", "maxLength"):
        message = "string length is outside the allowed bounds"
    elif validator in (
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
    ):
        message = "number is outside the allowed bounds"
    elif validator in ("minItems", "maxItems"):
        message = "array length is outside the allowed bounds"
    elif validator == "uniqueItems":
        message = "array items must be unique"
    elif validator in ("anyOf", "oneOf"):
        message = "does not match any allowed shape"
    else:
        message = "failed schema validation"
    return ProfileValidationIssue(field=_format_path(path_parts), message=message)


def _pydantic_issue(error: dict[str, Any]) -> ProfileValidationIssue:
    location = [
        part
        for part in error.get("loc", ())
        if isinstance(part, (str, int)) and not isinstance(part, bool)
    ]
    return ProfileValidationIssue(
        field=_format_path(location),
        message=_sanitize_message(str(error.get("msg", "failed validation"))),
    )


def validate_document_profile(payload: Any) -> DocumentProfile:
    """Validate a decoded JSON value and return the runtime model.

    Checks, in order: object depth, the exported JSON Schema, then the
    Pydantic model (which adds cross-field invariants).  A ``DocumentProfile``
    instance is returned unchanged.
    """
    if isinstance(payload, DocumentProfile):
        return payload
    if json_nesting_depth(payload) > DOCUMENT_PROFILE_MAX_DEPTH:
        raise DocumentProfileValidationError(
            [ProfileValidationIssue(field="$", message=_DEPTH_MESSAGE)]
        )

    issues: list[ProfileValidationIssue] = []
    for error in _profile_schema_validator().iter_errors(payload):
        issues.append(_schema_issue(error))
        if len(issues) >= DOCUMENT_PROFILE_MAX_ERRORS:
            break
    if issues:
        raise DocumentProfileValidationError(issues)

    try:
        return DocumentProfile.model_validate(payload)
    except ValidationError as exc:
        pydantic_issues = [_pydantic_issue(item) for item in exc.errors()]
        raise DocumentProfileValidationError(
            pydantic_issues[:DOCUMENT_PROFILE_MAX_ERRORS]
        ) from None


def parse_document_profile_json(
    raw: str | bytes | bytearray,
    *,
    max_bytes: int = DOCUMENT_PROFILE_MAX_BYTES,
    max_depth: int = DOCUMENT_PROFILE_MAX_DEPTH,
) -> DocumentProfile:
    """Parse and validate raw JSON text/bytes under strict limits."""
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    if max_depth < 0:
        raise ValueError("max_depth must not be negative")

    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > max_bytes:
            raise DocumentProfileValidationError(
                [ProfileValidationIssue(field="$", message=_TOO_LARGE_MESSAGE)]
            )
        try:
            text = bytes(raw).decode("utf-8")
        except UnicodeDecodeError:
            raise DocumentProfileValidationError(
                [ProfileValidationIssue(field="$", message=_ENCODING_MESSAGE)]
            ) from None
    elif isinstance(raw, str):
        if len(raw) > max_bytes:
            raise DocumentProfileValidationError(
                [ProfileValidationIssue(field="$", message=_TOO_LARGE_MESSAGE)]
            )
        try:
            encoded_size = len(raw.encode("utf-8"))
        except UnicodeEncodeError:
            raise DocumentProfileValidationError(
                [ProfileValidationIssue(field="$", message=_ENCODING_MESSAGE)]
            ) from None
        if encoded_size > max_bytes:
            raise DocumentProfileValidationError(
                [ProfileValidationIssue(field="$", message=_TOO_LARGE_MESSAGE)]
            )
        text = raw
    else:
        raise TypeError("raw must be str, bytes or bytearray")

    try:
        payload = json.loads(
            text,
            parse_constant=_reject_non_finite,
            object_pairs_hook=_no_duplicate_keys,
        )
    except DocumentProfileValidationError:
        raise
    except json.JSONDecodeError:
        raise DocumentProfileValidationError(
            [ProfileValidationIssue(field="$", message=_INVALID_JSON_MESSAGE)]
        ) from None
    except RecursionError:
        raise DocumentProfileValidationError(
            [ProfileValidationIssue(field="$", message=_DEPTH_MESSAGE)]
        ) from None

    if json_nesting_depth(payload) > max_depth:
        raise DocumentProfileValidationError(
            [ProfileValidationIssue(field="$", message=_DEPTH_MESSAGE)]
        )
    return validate_document_profile(payload)


def _reject_non_finite(token: str) -> Any:
    raise DocumentProfileValidationError(
        [ProfileValidationIssue(field="$", message=_NON_FINITE_MESSAGE)]
    )


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DocumentProfileValidationError(
                [ProfileValidationIssue(field="$", message=_DUPLICATE_KEY_MESSAGE)]
            )
        result[key] = value
    return result


def load_document_profile(
    path: str | Path, *, max_bytes: int = DOCUMENT_PROFILE_MAX_BYTES
) -> DocumentProfile:
    """Read at most ``max_bytes`` from a local file and validate it."""
    target = Path(path)
    try:
        with target.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError:
        raise DocumentProfileValidationError(
            [ProfileValidationIssue(field="$", message=_NOT_READABLE_MESSAGE)]
        ) from None
    if len(data) > max_bytes:
        raise DocumentProfileValidationError(
            [ProfileValidationIssue(field="$", message=_TOO_LARGE_MESSAGE)]
        )
    return parse_document_profile_json(data, max_bytes=max_bytes)


def serialize_document_profile(
    profile: DocumentProfile, *, indent: int | None = 2
) -> str:
    """Serialize a validated profile deterministically (UTF-8 text, LF)."""
    if not isinstance(profile, DocumentProfile):
        raise TypeError("profile must be a DocumentProfile")
    payload = profile.model_dump(mode="json")
    text = json.dumps(
        payload,
        ensure_ascii=False,
        indent=indent,
        allow_nan=False,
    )
    return text + "\n"
