"""Draft persistence and snapshot/recommendation orchestration for the 8-step wizard.

Two different things are deliberately kept apart:

* a **wizard draft** (``wizard_drafts``) is a mutable, resumable editing state:
  it stores partial per-group input, a revision counter, the current step and
  the binding to the latest submission. Every save bumps the revision and a
  content change marks the previously generated recommendation as stale;
* a **company profile snapshot** (``company_profiles``, written through the
  existing :mod:`app.services.profile_store`) is immutable: it is only created
  by ``submit_draft`` after the complete draft passes structural validation
  and ``assess_company_profile`` reports ``ready``. A blocked draft never
  produces a snapshot or a formal recommendation.

The derived workload/document-size numbers come from the pure workload
service (:func:`app.services.workload_profiling.profile_company_profile`);
this module never re-implements a formula. The normalized result is stored in
``wizard_snapshots`` keyed by the immutable snapshot ``trace_id`` so the
recommendation binding stays traceable to its input snapshot, the formula
registry version and the rule/catalog/architecture versions.

All SQL uses ``?`` bound parameters. Connections are opened per operation via
:func:`app.db.connection.open_connection` and always closed. No function logs
profile content or user text.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Mapping

from pydantic import AfterValidator, Field, TypeAdapter, ValidationError

from app.db.connection import open_connection
from app.schemas.common import (
    CONTRACT_SCHEMA_VERSION,
    Confidence,
    canonical_json_digest,
    ensure_unique,
    non_blank_text,
)
from app.schemas.company_profile import (
    BudgetPreferences,
    CompanyProfile,
    Deployment,
    Documents,
    Project,
    Sample,
    Security,
    Workload,
    assess_company_profile,
)
from app.schemas.field_specs import STEP_TITLES as _BASE_STEP_TITLES
from app.schemas.workload_profile import WorkloadProfileResult
from app.services.profile_store import (
    DuplicateProfileError,
    get_company_profile,
    save_company_profile,
)
from app.services.recommendation_store import (
    generate_and_save_recommendation,
    get_recommendation,
    get_recommendation_trace,
)
from app.services.document_analysis import build_document_analysis_input
from app.services.document_analysis_store import get_latest_analysis_record
from app.services.workload_profiling import (
    WorkloadProfilingError,
    profile_company_profile,
)

__all__ = [
    "DRAFT_DATA_UNSET",
    "DRAFT_GROUPS",
    "DRAFT_SCHEMA_VERSION",
    "GROUP_TO_STEP",
    "STEP_TO_GROUP",
    "STEP_TITLES",
    "WizardAlreadySubmittedError",
    "WizardDraftBlockedError",
    "WizardDraftIncompleteError",
    "WizardDraftInvalidError",
    "WizardDraftNotFoundError",
    "WizardNotSubmittedError",
    "WizardRecommendationNotFoundError",
    "WizardRecommendationStaleError",
    "WizardRevisionConflictError",
    "WizardSnapshotMismatchError",
    "WizardSnapshotNotFoundError",
    "WizardStateConflictError",
    "WizardStoreError",
    "create_draft",
    "get_current_recommendation",
    "get_draft",
    "get_snapshot",
    "request_current_recommendation",
    "save_draft",
    "steps_metadata",
    "submit_draft",
    "update_draft",
    "validate_final",
    "validate_step",
]

DRAFT_SCHEMA_VERSION = "1.0.0"
DRAFT_ID_PREFIX = "wizd_"
STEP_COUNT = 8
WIZARD_ROUTER_PREFIX = "/api/v1/wizard"

STEP_TO_GROUP: dict[int, str] = {
    1: "project",
    2: "documents",
    3: "workload",
    4: "security",
    5: "deployment",
    6: "budget_preferences",
    7: "sample",
}
GROUP_TO_STEP: dict[str, int] = {group: step for step, group in STEP_TO_GROUP.items()}
DRAFT_GROUPS: tuple[str, ...] = tuple(
    STEP_TO_GROUP[step] for step in sorted(STEP_TO_GROUP)
)
ENVELOPE_KEYS: tuple[str, ...] = ("confidence", "assumptions")
ALLOWED_DRAFT_KEYS: frozenset[str] = frozenset(DRAFT_GROUPS + ENVELOPE_KEYS)
STEP_TITLES: dict[int, str] = {**_BASE_STEP_TITLES, 8: "确认输入并生成"}

GROUP_MODELS: dict[str, type] = {
    "project": Project,
    "documents": Documents,
    "workload": Workload,
    "security": Security,
    "deployment": Deployment,
    "budget_preferences": BudgetPreferences,
    "sample": Sample,
}

_AssumptionText = non_blank_text(500)
_Assumptions = Annotated[
    list[_AssumptionText],
    Field(min_length=0, max_length=50),
    AfterValidator(ensure_unique),
]
_ASSUMPTIONS_ADAPTER = TypeAdapter(_Assumptions)
_CONFIDENCE_ADAPTER = TypeAdapter(Confidence)
_TITLE_ADAPTER = TypeAdapter(non_blank_text(200))

_UNSET: Any = object()
DRAFT_DATA_UNSET = _UNSET
_MAX_FIELD_LENGTH = 200
_MAX_MESSAGE_LENGTH = 500
_MAX_TYPE_LENGTH = 200

_MISSING = object()
_STALE_REASON_DRAFT_MODIFIED = "draft_modified"
_STALE_REASON_NOT_SUBMITTED = "draft_not_submitted"


# ---------------------------------------------------------------------------
# Exceptions (safe fields only; never profile text or raw payloads)
# ---------------------------------------------------------------------------
class WizardStoreError(RuntimeError):
    """Raised when stored wizard state cannot be trusted or an operation fails."""


class WizardDraftNotFoundError(LookupError):
    def __init__(self, draft_id: str) -> None:
        self.draft_id = draft_id
        super().__init__(f"wizard draft not found for draft_id={draft_id!r}")


class WizardDraftInvalidError(Exception):
    """Field-level invalid draft input (422): list of ``{field,message,type}``."""

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        self.errors = tuple(errors)
        super().__init__("wizard draft input failed validation")


class WizardRevisionConflictError(Exception):
    def __init__(self, draft_id: str, current_revision: int) -> None:
        self.draft_id = draft_id
        self.current_revision = current_revision
        super().__init__(
            f"wizard draft revision conflict for draft_id={draft_id!r} "
            f"(current_revision={current_revision})"
        )


class WizardStateConflictError(Exception):
    def __init__(self, draft_id: str, status: str) -> None:
        self.draft_id = draft_id
        self.status = status
        super().__init__(
            f"wizard draft is not editable in status={status!r} for draft_id={draft_id!r}"
        )


class WizardAlreadySubmittedError(Exception):
    def __init__(
        self,
        draft_id: str,
        revision: int,
        snapshot_trace_id: str | None,
        recommendation_id: str | None,
    ) -> None:
        self.draft_id = draft_id
        self.revision = revision
        self.snapshot_trace_id = snapshot_trace_id
        self.recommendation_id = recommendation_id
        super().__init__(
            f"wizard draft already submitted for draft_id={draft_id!r} revision={revision}"
        )


class WizardDraftIncompleteError(Exception):
    def __init__(self, result: Mapping[str, Any]) -> None:
        self.result = dict(result)
        super().__init__("wizard draft is incomplete or structurally invalid")


class WizardDraftBlockedError(Exception):
    def __init__(
        self,
        draft_id: str,
        revision: int,
        snapshot_trace_id: str,
        assessment: Mapping[str, Any],
    ) -> None:
        self.draft_id = draft_id
        self.revision = revision
        self.snapshot_trace_id = snapshot_trace_id
        self.assessment = dict(assessment)
        super().__init__(
            f"wizard draft is blocked by hard conflicts for draft_id={draft_id!r}"
        )


class WizardNotSubmittedError(Exception):
    def __init__(self, draft_id: str) -> None:
        self.draft_id = draft_id
        super().__init__(f"wizard draft has no submitted snapshot for draft_id={draft_id!r}")


class WizardRecommendationNotFoundError(LookupError):
    def __init__(self, draft_id: str) -> None:
        self.draft_id = draft_id
        super().__init__(
            f"no current recommendation exists for wizard draft_id={draft_id!r}"
        )


class WizardRecommendationStaleError(Exception):
    def __init__(
        self, draft_id: str, snapshot_trace_id: str | None, recommendation_id: str | None
    ) -> None:
        self.draft_id = draft_id
        self.snapshot_trace_id = snapshot_trace_id
        self.recommendation_id = recommendation_id
        super().__init__(
            f"recommendation is stale for wizard draft_id={draft_id!r} after input changes"
        )


class WizardSnapshotNotFoundError(LookupError):
    def __init__(self, draft_id: str) -> None:
        self.draft_id = draft_id
        super().__init__(f"wizard snapshot not found for draft_id={draft_id!r}")


class WizardSnapshotMismatchError(Exception):
    """A referenced snapshot does not belong to this draft."""

    def __init__(self, draft_id: str) -> None:
        self.draft_id = draft_id
        super().__init__(
            f"snapshot is not bound to wizard draft_id={draft_id!r}"
        )


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------
_INSERT_DRAFT_SQL = """
INSERT INTO wizard_drafts (
    draft_id, title, status, revision, current_step, draft_data_json,
    latest_snapshot_trace_id, latest_recommendation_id, submitted_revision,
    created_at, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_SELECT_DRAFT_SQL = """
SELECT draft_id, title, status, revision, current_step, draft_data_json,
       latest_snapshot_trace_id, latest_recommendation_id, submitted_revision,
       created_at, updated_at
FROM wizard_drafts
WHERE draft_id = ?
"""

_INSERT_SNAPSHOT_SQL = """
INSERT INTO wizard_snapshots (
    trace_id, draft_id, draft_revision, draft_content_digest, input_snapshot_id,
    workload_profile_json, formula_registry_version, recommendation_id,
    stale, stale_reason, created_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_SELECT_SNAPSHOT_SQL = """
SELECT trace_id, draft_id, draft_revision, draft_content_digest, input_snapshot_id,
       workload_profile_json, formula_registry_version, recommendation_id,
       stale, stale_reason, created_at
FROM wizard_snapshots
WHERE trace_id = ?
"""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _new_draft_id() -> str:
    return DRAFT_ID_PREFIX + secrets.token_hex(16)


def _snapshot_trace_id(draft_id: str, revision: int) -> str:
    body = draft_id[len(DRAFT_ID_PREFIX):] if draft_id.startswith(DRAFT_ID_PREFIX) else draft_id
    return f"wiz_{body}_r{revision}"


def _field_path(loc: Any) -> str:
    parts: list[str] = []
    for part in loc:
        if isinstance(part, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{part}]"
            else:
                parts.append(f"[{part}]")
        else:
            parts.append(str(part))
    return ".".join(parts)


def _path_with_prefix(group: str, loc: Any) -> str:
    inner = _field_path(loc)
    return f"{group}.{inner}" if inner else group


def _issue(field: str, message: Any, issue_type: Any) -> dict[str, str]:
    return {
        "field": str(field)[:_MAX_FIELD_LENGTH],
        "message": str(message)[:_MAX_MESSAGE_LENGTH],
        "type": str(issue_type)[:_MAX_TYPE_LENGTH],
    }


def _convert_errors(exc: ValidationError, prefix: str = "") -> list[dict[str, str]]:
    details: list[dict[str, str]] = []
    for item in exc.errors():
        loc = item.get("loc") or ()
        inner = _field_path(loc)
        if prefix and inner:
            field = f"{prefix}.{inner}"
        elif prefix:
            field = prefix
        else:
            field = inner or "value"
        details.append(
            _issue(
                field,
                item.get("msg", "Invalid value."),
                item.get("type", "value_error"),
            )
        )
    return details


def _require_step(value: Any, field: str = "current_step") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= STEP_COUNT:
        raise WizardDraftInvalidError(
            [_issue(field, "Input should be an integer between 1 and 8", "value_error")]
        )
    return value


def _require_title(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return _TITLE_ADAPTER.validate_python(value)
    except ValidationError as exc:
        raise WizardDraftInvalidError(_convert_errors(exc, "title")) from None


# ---------------------------------------------------------------------------
# Draft content validation
# ---------------------------------------------------------------------------
def _validate_group_field_errors(group: str, value: Any) -> list[dict[str, str]]:
    """Reject field-level invalid values; missing fields and cross-field
    constraints are allowed while a draft is still being edited."""
    model_cls = GROUP_MODELS[group]
    if not isinstance(value, dict):
        return [_issue(group, "Input should be a valid object", "model_type")]
    try:
        model_cls.model_validate(value)
    except ValidationError as exc:
        invalid: list[dict[str, str]] = []
        for item in exc.errors():
            loc = item.get("loc") or ()
            issue_type = str(item.get("type", "value_error"))
            if issue_type == "missing":
                continue
            if len(loc) == 0 and issue_type == "value_error":
                continue
            invalid.append(
                _issue(
                    _path_with_prefix(group, loc),
                    item.get("msg", "Invalid value."),
                    issue_type,
                )
            )
        return invalid
    return []


def _validate_draft_data(draft_data: Any) -> dict[str, Any]:
    if not isinstance(draft_data, dict):
        raise WizardDraftInvalidError(
            [_issue("draft_data", "Input should be a valid object", "model_type")]
        )
    errors: list[dict[str, str]] = []
    for key in draft_data:
        if key not in ALLOWED_DRAFT_KEYS:
            errors.append(
                _issue(
                    f"draft_data.{key}",
                    "Extra inputs are not permitted",
                    "extra_forbidden",
                )
            )
    if errors:
        raise WizardDraftInvalidError(errors)

    validated: dict[str, Any] = {}
    for key, value in draft_data.items():
        if key in GROUP_MODELS:
            group_errors = _validate_group_field_errors(key, value)
            if group_errors:
                errors.extend(group_errors)
            else:
                validated[key] = value
        elif key == "confidence":
            try:
                validated[key] = _CONFIDENCE_ADAPTER.validate_python(value).value
            except ValidationError as exc:
                errors.extend(_convert_errors(exc, "confidence"))
        else:  # assumptions
            try:
                validated[key] = _ASSUMPTIONS_ADAPTER.validate_python(value)
            except ValidationError as exc:
                errors.extend(_convert_errors(exc, "assumptions"))
    if errors:
        raise WizardDraftInvalidError(errors)
    try:
        _canonical_json(validated)
    except (TypeError, ValueError):
        raise WizardDraftInvalidError(
            [_issue("draft_data", "Input contains non-finite numbers or unsupported values", "value_error")]
        ) from None
    return validated


def _inspect_group(group: str, value: Any) -> dict[str, Any]:
    if value is _MISSING:
        return {
            "status": "incomplete",
            "missing_fields": [group],
            "errors": [],
            "issues": [],
        }
    if not isinstance(value, dict):
        return {
            "status": "invalid",
            "missing_fields": [],
            "errors": [_issue(group, "Input should be a valid object", "model_type")],
            "issues": [],
        }
    model_cls = GROUP_MODELS[group]
    try:
        model_cls.model_validate(value)
        return {
            "status": "complete",
            "missing_fields": [],
            "errors": [],
            "issues": [],
        }
    except ValidationError as exc:
        missing: list[str] = []
        errors: list[dict[str, str]] = []
        issues: list[dict[str, str]] = []
        for item in exc.errors():
            loc = item.get("loc") or ()
            issue_type = str(item.get("type", "value_error"))
            message = item.get("msg", "Invalid value.")
            if issue_type == "missing":
                path = _path_with_prefix(group, loc)
                if path not in missing:
                    missing.append(path)
            elif len(loc) == 0 and issue_type == "value_error":
                issues.append(_issue(group, message, issue_type))
            else:
                errors.append(
                    _issue(_path_with_prefix(group, loc), message, issue_type)
                )
        return {
            "status": "invalid" if errors else "incomplete",
            "missing_fields": missing,
            "errors": errors,
            "issues": issues,
        }


def _step_results(draft_data: Mapping[str, Any]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for step in sorted(STEP_TO_GROUP):
        group = STEP_TO_GROUP[step]
        value = draft_data.get(group, _MISSING)
        info = _inspect_group(group, value)
        steps.append(
            {
                "step": step,
                "group": group,
                "title": STEP_TITLES[step],
                **info,
            }
        )
    all_complete = all(item["status"] == "complete" for item in steps)
    steps.append(
        {
            "step": 8,
            "group": None,
            "title": STEP_TITLES[8],
            "status": "complete" if all_complete else "incomplete",
            "missing_fields": [],
            "errors": [],
            "issues": [],
        }
    )
    return steps


def _envelope(draft_id: str, revision: int, created_at: str, draft_data: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": CONTRACT_SCHEMA_VERSION,
        "created_at": created_at,
        "source_versions": {
            "contract": CONTRACT_SCHEMA_VERSION,
            "wizard": DRAFT_SCHEMA_VERSION,
        },
        "assumptions": draft_data.get("assumptions", []),
        "confidence": draft_data.get("confidence", Confidence.MEDIUM.value),
        "trace_id": _snapshot_trace_id(draft_id, revision),
    }


def _profile_payload(
    draft_id: str,
    revision: int,
    created_at: str,
    draft_data: Mapping[str, Any],
) -> dict[str, Any]:
    payload = _envelope(draft_id, revision, created_at, draft_data)
    for group in DRAFT_GROUPS:
        if group in draft_data:
            payload[group] = draft_data[group]
    return payload


def _input_snapshot_id(profile: CompanyProfile) -> str:
    digest = canonical_json_digest(profile.model_dump(mode="json"))
    return "profile_" + digest.split(":", 1)[1][:32]


def _analysis_input_for_connection(
    connection: sqlite3.Connection, draft_id: str
) -> Any | None:
    """Build the sanitized stage-5 analysis input from the newest record."""
    record = get_latest_analysis_record(connection, draft_id)
    if record is None:
        return None
    try:
        return build_document_analysis_input(record["profile"])
    except Exception as exc:
        raise WizardStoreError(
            "stored document analysis profile failed contract validation"
        ) from exc


def _analysis_input_for_draft(db_path: str | Path, draft_id: str) -> Any | None:
    with open_connection(db_path) as connection:
        return _analysis_input_for_connection(connection, draft_id)


def _workload_for_profile(
    profile: CompanyProfile, analysis_input: Any | None = None
) -> dict[str, Any]:
    try:
        result = profile_company_profile(
            profile,
            snapshot_id=_input_snapshot_id(profile),
            trace_id=profile.trace_id,
            document_analysis=analysis_input,
        )
    except (WorkloadProfilingError, ValidationError, TypeError, ValueError) as exc:
        raise WizardStoreError("workload profiling failed for a structurally valid profile") from exc
    return WorkloadProfileResult.model_validate(result.model_dump(mode="json")).model_dump(
        mode="json"
    )


# ---------------------------------------------------------------------------
# Row loading / payloads
# ---------------------------------------------------------------------------
def _load_draft_row(connection: sqlite3.Connection, draft_id: str) -> sqlite3.Row:
    row = connection.execute(_SELECT_DRAFT_SQL, (draft_id,)).fetchone()
    if row is None:
        raise WizardDraftNotFoundError(draft_id)
    return row


def _load_latest_snapshot(
    connection: sqlite3.Connection, draft_row: sqlite3.Row
) -> sqlite3.Row | None:
    trace_id = draft_row["latest_snapshot_trace_id"]
    if trace_id is None:
        return None
    snapshot = connection.execute(_SELECT_SNAPSHOT_SQL, (trace_id,)).fetchone()
    if snapshot is None:
        raise WizardStoreError("wizard draft references a missing snapshot row")
    return snapshot


def _parse_draft_data(draft_row: sqlite3.Row) -> dict[str, Any]:
    try:
        data = json.loads(draft_row["draft_data_json"])
    except (TypeError, ValueError) as exc:
        raise WizardStoreError("stored wizard draft data is not valid JSON") from exc
    if not isinstance(data, dict):
        raise WizardStoreError("stored wizard draft data is not an object")
    return data


def _snapshot_is_stale(
    snapshot_row: sqlite3.Row, draft_row: sqlite3.Row
) -> tuple[bool, str | None]:
    if int(snapshot_row["stale"]):
        return True, snapshot_row["stale_reason"] or _STALE_REASON_DRAFT_MODIFIED
    current_data = _parse_draft_data(draft_row)
    if snapshot_row["draft_content_digest"] != canonical_json_digest(current_data):
        return True, _STALE_REASON_DRAFT_MODIFIED
    if draft_row["status"] != "submitted":
        return True, _STALE_REASON_NOT_SUBMITTED
    return False, None


def _build_draft_payload(
    draft_row: sqlite3.Row, snapshot_row: sqlite3.Row | None
) -> dict[str, Any]:
    data = _parse_draft_data(draft_row)
    steps = _step_results(data)
    submission: dict[str, Any] | None = None
    if snapshot_row is not None:
        stale, stale_reason = _snapshot_is_stale(snapshot_row, draft_row)
        submission = {
            "snapshot_trace_id": snapshot_row["trace_id"],
            "input_snapshot_id": snapshot_row["input_snapshot_id"],
            "draft_revision": snapshot_row["draft_revision"],
            "recommendation_id": snapshot_row["recommendation_id"],
            "stale": stale,
            "stale_reason": stale_reason,
            "submitted_at": snapshot_row["created_at"],
        }
    return {
        "draft_id": draft_row["draft_id"],
        "title": draft_row["title"],
        "status": draft_row["status"],
        "revision": draft_row["revision"],
        "current_step": draft_row["current_step"],
        "draft_data": data,
        "steps": steps,
        "submission": submission,
        "submitted_revision": draft_row["submitted_revision"],
        "created_at": draft_row["created_at"],
        "updated_at": draft_row["updated_at"],
    }


# ---------------------------------------------------------------------------
# Public draft operations
# ---------------------------------------------------------------------------
def create_draft(
    db_path: str | Path,
    *,
    title: str | None = None,
    draft_data: Any = None,
    current_step: int = 1,
) -> dict[str, Any]:
    """Create a new editable draft and return its API payload."""
    validated_step = _require_step(current_step)
    validated_title = _require_title(title)
    validated_data = _validate_draft_data({} if draft_data is None else draft_data)
    draft_id = _new_draft_id()
    now = _utc_now_iso()
    with open_connection(db_path) as connection:
        connection.execute(
            _INSERT_DRAFT_SQL,
            (
                draft_id,
                validated_title,
                "editing",
                1,
                validated_step,
                _canonical_json(validated_data),
                None,
                None,
                None,
                now,
                now,
            ),
        )
        row = connection.execute(_SELECT_DRAFT_SQL, (draft_id,)).fetchone()
        if row is None:  # pragma: no cover - defensive
            raise WizardStoreError("wizard draft could not be read back after insert")
        return _build_draft_payload(row, None)


def get_draft(db_path: str | Path, draft_id: str) -> dict[str, Any]:
    """Return the editable draft payload (never throws away partial data)."""
    if not isinstance(draft_id, str):
        raise TypeError("get_draft expects a string draft_id")
    with open_connection(db_path) as connection:
        row = _load_draft_row(connection, draft_id)
        snapshot = _load_latest_snapshot(connection, row)
        return _build_draft_payload(row, snapshot)


def update_draft(
    db_path: str | Path,
    draft_id: str,
    *,
    draft_data: Any = _UNSET,
    current_step: Any = _UNSET,
    expected_revision: int | None = None,
    merge: bool = False,
) -> dict[str, Any]:
    """Update a draft.

    ``merge=True`` replaces the provided top-level keys (group-level merge);
    ``merge=False`` replaces ``draft_data`` as a whole. Every real change bumps
    the revision. A content change on a submitted draft flips it back to
    ``editing`` and marks the previous snapshot/recommendation stale.
    """
    if not isinstance(draft_id, str):
        raise TypeError("update_draft expects a string draft_id")
    if expected_revision is not None and (
        isinstance(expected_revision, bool) or not isinstance(expected_revision, int)
    ):
        raise WizardDraftInvalidError(
            [_issue("expected_revision", "Input should be an integer", "int_type")]
        )

    validated_new: dict[str, Any] | None = None
    if draft_data is not _UNSET:
        validated_new = _validate_draft_data(draft_data)
    validated_step: int | None = None
    if current_step is not _UNSET:
        validated_step = _require_step(current_step)

    with open_connection(db_path) as connection:
        row = _load_draft_row(connection, draft_id)
        status = row["status"]
        if status == "submitting":
            raise WizardStateConflictError(draft_id, status)
        current_revision = int(row["revision"])
        if expected_revision is not None and expected_revision != current_revision:
            raise WizardRevisionConflictError(draft_id, current_revision)

        existing = _parse_draft_data(row)
        if validated_new is None:
            new_data = existing
        elif merge:
            merged = dict(existing)
            merged.update(validated_new)
            new_data = _validate_draft_data(merged)
        else:
            new_data = validated_new

        new_step = validated_step if validated_step is not None else int(row["current_step"])
        data_changed = canonical_json_digest(existing) != canonical_json_digest(new_data)
        step_changed = new_step != int(row["current_step"])
        if not data_changed and not step_changed:
            snapshot = _load_latest_snapshot(connection, row)
            return _build_draft_payload(row, snapshot)

        new_status = "editing" if data_changed else status
        now = _utc_now_iso()
        cursor = connection.execute(
            """
            UPDATE wizard_drafts
            SET draft_data_json = ?, current_step = ?, revision = revision + 1,
                status = ?, updated_at = ?
            WHERE draft_id = ? AND revision = ? AND status IN ('editing', 'submitted')
            """,
            (
                _canonical_json(new_data),
                new_step,
                new_status,
                now,
                draft_id,
                current_revision,
            ),
        )
        if cursor.rowcount != 1:
            fresh = _load_draft_row(connection, draft_id)
            if fresh["status"] == "submitting":
                raise WizardStateConflictError(draft_id, fresh["status"])
            raise WizardRevisionConflictError(draft_id, int(fresh["revision"]))

        if data_changed and row["latest_snapshot_trace_id"] is not None:
            connection.execute(
                """
                UPDATE wizard_snapshots
                SET stale = 1, stale_reason = ?
                WHERE draft_id = ? AND stale = 0
                """,
                (_STALE_REASON_DRAFT_MODIFIED, draft_id),
            )

        fresh = _load_draft_row(connection, draft_id)
        snapshot = _load_latest_snapshot(connection, fresh)
        return _build_draft_payload(fresh, snapshot)


def save_draft(
    db_path: str | Path,
    draft_id: str,
    *,
    draft_data: Any = _UNSET,
    current_step: Any = _UNSET,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    """Explicit "save draft" entry point: whole-draft replace semantics."""
    return update_draft(
        db_path,
        draft_id,
        draft_data=draft_data,
        current_step=current_step,
        expected_revision=expected_revision,
        merge=False,
    )


def _draft_for_validation(
    connection: sqlite3.Connection, draft_id: str, override: Any
) -> tuple[sqlite3.Row, dict[str, Any]]:
    row = _load_draft_row(connection, draft_id)
    if override is _UNSET or override is None:
        return row, _parse_draft_data(row)
    return row, _validate_draft_data(override)


def _final_validation(
    draft_id: str,
    revision: int,
    created_at: str,
    draft_data: Mapping[str, Any],
    analysis_input: Any | None = None,
) -> dict[str, Any]:
    trace_id = _snapshot_trace_id(draft_id, revision)
    step_results = _step_results(draft_data)
    missing: list[str] = []
    errors: list[dict[str, str]] = []
    profile: CompanyProfile | None = None
    payload = _profile_payload(draft_id, revision, created_at, draft_data)
    try:
        profile = CompanyProfile.model_validate(payload)
    except ValidationError as exc:
        for item in exc.errors():
            loc = item.get("loc") or ()
            issue_type = str(item.get("type", "value_error"))
            message = item.get("msg", "Invalid value.")
            if issue_type == "missing":
                path = _field_path(loc) or "profile"
                if path not in missing:
                    missing.append(path)
            else:
                errors.append(
                    _issue(_field_path(loc) or "profile", message, issue_type)
                )

    assessment_payload: dict[str, Any] | None = None
    workload_payload: dict[str, Any] | None = None
    if missing or errors or profile is None:
        status = "invalid" if errors else "incomplete"
        complete = False
    else:
        assessment = assess_company_profile(profile)
        assessment_payload = assessment.model_dump(mode="json")
        workload_payload = _workload_for_profile(profile, analysis_input)
        status = assessment.status
        complete = True

    # Step 8 reflects the complete structural validation.
    step8 = step_results[-1]
    if missing and not errors:
        step8["status"] = "incomplete"
    elif errors:
        step8["status"] = "invalid"
    else:
        step8["status"] = "complete"

    return {
        "draft_id": draft_id,
        "revision": revision,
        "snapshot_trace_id": trace_id,
        "status": status,
        "complete": complete,
        "can_submit": complete and status == "ready",
        "missing_fields": missing,
        "errors": errors,
        "step_results": step_results,
        "assessment": assessment_payload,
        "workload_profile": workload_payload,
    }


def validate_step(
    db_path: str | Path,
    draft_id: str,
    step: int,
    *,
    draft_data: Any = _UNSET,
) -> dict[str, Any]:
    """Validate one wizard step (1..7 = one input group, 8 = full validation)."""
    if not isinstance(draft_id, str):
        raise TypeError("validate_step expects a string draft_id")
    validated_step = _require_step(step, "step")
    with open_connection(db_path) as connection:
        row, data = _draft_for_validation(connection, draft_id, draft_data)
        revision = int(row["revision"])
        created_at = row["created_at"]
        analysis_input = (
            _analysis_input_for_connection(connection, draft_id)
            if validated_step == STEP_COUNT
            else None
        )

    if validated_step == STEP_COUNT:
        result = _final_validation(
            draft_id, revision, created_at, data, analysis_input
        )
        result["step"] = STEP_COUNT
        result["group"] = None
        result["title"] = STEP_TITLES[STEP_COUNT]
        return result

    group = STEP_TO_GROUP[validated_step]
    info = _inspect_group(group, data.get(group, _MISSING))
    return {
        "draft_id": draft_id,
        "revision": revision,
        "step": validated_step,
        "group": group,
        "title": STEP_TITLES[validated_step],
        "status": info["status"],
        "complete": info["status"] == "complete",
        "missing_fields": info["missing_fields"],
        "errors": info["errors"],
        "issues": info["issues"],
        "assessment": None,
        "workload_profile": None,
        "snapshot_trace_id": _snapshot_trace_id(draft_id, revision),
    }


def validate_final(
    db_path: str | Path,
    draft_id: str,
    *,
    draft_data: Any = _UNSET,
) -> dict[str, Any]:
    """Run the complete structural + semantic validation on the draft."""
    if not isinstance(draft_id, str):
        raise TypeError("validate_final expects a string draft_id")
    with open_connection(db_path) as connection:
        row, data = _draft_for_validation(connection, draft_id, draft_data)
        revision = int(row["revision"])
        created_at = row["created_at"]
        analysis_input = _analysis_input_for_connection(connection, draft_id)
    return _final_validation(draft_id, revision, created_at, data, analysis_input)


# ---------------------------------------------------------------------------
# Submission / recommendation
# ---------------------------------------------------------------------------
def _release_reservation(db_path: str | Path, draft_id: str, revision: int) -> None:
    try:
        with open_connection(db_path) as connection:
            connection.execute(
                """
                UPDATE wizard_drafts
                SET status = 'editing', updated_at = ?
                WHERE draft_id = ? AND revision = ? AND status = 'submitting'
                """,
                (_utc_now_iso(), draft_id, revision),
            )
    except sqlite3.Error:  # pragma: no cover - best effort cleanup
        pass


def _read_snapshot_row(db_path: str | Path, trace_id: str) -> sqlite3.Row | None:
    with open_connection(db_path) as connection:
        return connection.execute(_SELECT_SNAPSHOT_SQL, (trace_id,)).fetchone()


def _binding(
    draft_row: sqlite3.Row,
    snapshot_row: sqlite3.Row,
    recommendation: Mapping[str, Any],
    trace: Mapping[str, Any],
    workload: Mapping[str, Any],
    stale: bool,
    stale_reason: str | None,
) -> dict[str, Any]:
    references = recommendation.get("references") or {}
    return {
        "draft_id": draft_row["draft_id"],
        "draft_revision": draft_row["revision"],
        "snapshot_draft_revision": snapshot_row["draft_revision"],
        "draft_content_digest": snapshot_row["draft_content_digest"],
        "snapshot_trace_id": snapshot_row["trace_id"],
        "input_snapshot_id": snapshot_row["input_snapshot_id"],
        "recommendation_id": recommendation.get("id"),
        "trace_id": recommendation.get("trace_id"),
        "input_trace_id": references.get("input_trace_id"),
        "input_reference_snapshot_id": references.get("input_snapshot_id"),
        "rule_set_id": references.get("rule_set_id"),
        "rule_set_version": references.get("rule_set_version"),
        "rule_snapshot_id": references.get("rule_snapshot_id"),
        "catalog_snapshot_id": references.get("catalog_snapshot_id"),
        "calculation_snapshot_id": references.get("calculation_snapshot_id"),
        "rule_versions": trace.get("rule_versions"),
        "catalog_versions": trace.get("catalog_versions"),
        "architecture_versions": trace.get("architecture_versions"),
        "workload_formula_registry_version": snapshot_row["formula_registry_version"],
        "workload_snapshot_id": workload.get("snapshot_id"),
        "workload_trace_id": workload.get("trace_id"),
        "document_analysis_id": (
            (workload.get("document_analysis") or {}).get("analysis_id")
            if isinstance(workload.get("document_analysis"), Mapping)
            else None
        ),
        "document_analysis_trace_id": (
            (workload.get("document_analysis") or {}).get("analysis_trace_id")
            if isinstance(workload.get("document_analysis"), Mapping)
            else None
        ),
        "document_analysis_confidence": (
            (workload.get("document_analysis") or {}).get("confidence")
            if isinstance(workload.get("document_analysis"), Mapping)
            else None
        ),
        "document_analysis_completion_status": (
            (workload.get("document_analysis") or {}).get("completion_status")
            if isinstance(workload.get("document_analysis"), Mapping)
            else None
        ),
        "stale": stale,
        "stale_reason": stale_reason,
    }


def _load_workload(snapshot_row: sqlite3.Row) -> dict[str, Any]:
    try:
        parsed = json.loads(snapshot_row["workload_profile_json"])
        return WorkloadProfileResult.model_validate(parsed).model_dump(mode="json")
    except (TypeError, ValueError, ValidationError) as exc:
        raise WizardStoreError("stored workload profile failed contract validation") from exc


def _snapshot_payload(
    db_path: str | Path,
    draft_row: sqlite3.Row,
    snapshot_row: sqlite3.Row,
) -> dict[str, Any]:
    trace_id = snapshot_row["trace_id"]
    profile_payload = get_company_profile(db_path, trace_id)
    if profile_payload is None:
        raise WizardStoreError("wizard snapshot references a missing company profile")
    recommendation_id = snapshot_row["recommendation_id"]
    if recommendation_id is None:
        raise WizardStoreError("wizard snapshot has no bound recommendation")
    recommendation = get_recommendation(db_path, recommendation_id)
    if recommendation is None:
        raise WizardStoreError("wizard snapshot references a missing recommendation")
    trace = get_recommendation_trace(db_path, recommendation_id) or {}
    workload = _load_workload(snapshot_row)
    stale, stale_reason = _snapshot_is_stale(snapshot_row, draft_row)
    return {
        "draft_id": draft_row["draft_id"],
        "draft_revision": draft_row["revision"],
        "state": "stale" if stale else "current",
        "stale": stale,
        "stale_reason": stale_reason,
        "snapshot_trace_id": trace_id,
        "snapshot_input_id": snapshot_row["input_snapshot_id"],
        "snapshot_draft_revision": snapshot_row["draft_revision"],
        "recommendation_id": recommendation_id,
        "binding": _binding(
            draft_row,
            snapshot_row,
            recommendation,
            trace,
            workload,
            stale,
            stale_reason,
        ),
        "snapshot": {
            "trace_id": trace_id,
            "input_snapshot_id": snapshot_row["input_snapshot_id"],
            "created_at": profile_payload["profile"]["created_at"],
            "saved_at": profile_payload["saved_at"],
            "profile": profile_payload["profile"],
            "assessment": profile_payload["assessment"],
        },
        "workload_profile": workload,
        "recommendation": recommendation,
    }


def _submission_payload(
    db_path: str | Path,
    draft_row: sqlite3.Row,
    snapshot_row: sqlite3.Row,
) -> dict[str, Any]:
    payload = _snapshot_payload(db_path, draft_row, snapshot_row)
    payload["status"] = draft_row["status"]
    return payload


def _finalize_submission(
    db_path: str | Path,
    draft_id: str,
    revision: int,
    snapshot_row: sqlite3.Row | None,
    *,
    trace_id: str,
    input_snapshot_id: str,
    workload: Mapping[str, Any],
    draft_data: Mapping[str, Any],
    recommendation_id: str,
    created_at: str,
) -> dict[str, Any]:
    now = _utc_now_iso()
    with open_connection(db_path) as connection:
        if snapshot_row is None:
            connection.execute(
                _INSERT_SNAPSHOT_SQL,
                (
                    trace_id,
                    draft_id,
                    revision,
                    canonical_json_digest(draft_data),
                    input_snapshot_id,
                    _canonical_json(workload),
                    str(workload.get("formula_registry_version")),
                    recommendation_id,
                    0,
                    None,
                    now,
                ),
            )
        cursor = connection.execute(
            """
            UPDATE wizard_drafts
            SET status = 'submitted', latest_snapshot_trace_id = ?,
                latest_recommendation_id = ?, submitted_revision = ?, updated_at = ?
            WHERE draft_id = ? AND status = 'submitting' AND revision = ?
            """,
            (trace_id, recommendation_id, revision, now, draft_id, revision),
        )
        if cursor.rowcount != 1:
            raise WizardStoreError(
                "wizard draft submission reservation was lost before finalization"
            )
        draft_row = _load_draft_row(connection, draft_id)
        snapshot = connection.execute(_SELECT_SNAPSHOT_SQL, (trace_id,)).fetchone()
        if snapshot is None:  # pragma: no cover - defensive
            raise WizardStoreError("wizard snapshot could not be read back")
    return _submission_payload(db_path, draft_row, snapshot)


def _complete_submission(db_path: str | Path, draft_row: sqlite3.Row) -> dict[str, Any]:
    draft_id = draft_row["draft_id"]
    revision = int(draft_row["revision"])
    created_at = draft_row["created_at"]
    draft_data = _parse_draft_data(draft_row)
    trace_id = _snapshot_trace_id(draft_id, revision)
    analysis_input = _analysis_input_for_draft(db_path, draft_id)

    validation = _final_validation(
        draft_id, revision, created_at, draft_data, analysis_input
    )
    if validation["missing_fields"] or validation["errors"]:
        raise WizardDraftIncompleteError(validation)
    if validation["status"] == "blocked":
        raise WizardDraftBlockedError(
            draft_id, revision, trace_id, validation["assessment"] or {}
        )
    if validation["status"] != "ready":
        raise WizardDraftIncompleteError(validation)

    payload = _profile_payload(draft_id, revision, created_at, draft_data)
    profile = CompanyProfile.model_validate(payload)
    normalized_profile = profile.model_dump(mode="json")
    input_snapshot_id = _input_snapshot_id(profile)

    existing_snapshot = _read_snapshot_row(db_path, trace_id)
    if existing_snapshot is not None:
        if (
            existing_snapshot["draft_id"] != draft_id
            or int(existing_snapshot["draft_revision"]) != revision
        ):
            raise WizardStoreError("snapshot trace_id collision for wizard draft")
        existing_profile = get_company_profile(db_path, trace_id)
        if existing_profile is None:
            raise WizardStoreError("existing wizard snapshot has no company profile row")
        if _canonical_json(existing_profile["profile"]) != _canonical_json(normalized_profile):
            raise WizardStoreError(
                "existing company profile snapshot does not match the current draft revision"
            )
        workload = _load_workload(existing_snapshot)
    else:
        try:
            save_company_profile(db_path, profile)
        except DuplicateProfileError:
            existing_profile = get_company_profile(db_path, trace_id)
            if existing_profile is None or _canonical_json(
                existing_profile["profile"]
            ) != _canonical_json(normalized_profile):
                raise WizardStoreError(
                    "existing company profile snapshot does not match the current draft revision"
                ) from None
        workload = _workload_for_profile(profile, analysis_input)

    recommendation = generate_and_save_recommendation(db_path, trace_id)
    recommendation_id = recommendation["id"]
    return _finalize_submission(
        db_path,
        draft_id,
        revision,
        existing_snapshot,
        trace_id=trace_id,
        input_snapshot_id=input_snapshot_id,
        workload=workload,
        draft_data=draft_data,
        recommendation_id=recommendation_id,
        created_at=created_at,
    )


def submit_draft(
    db_path: str | Path,
    draft_id: str,
    *,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    """Validate the complete draft, create an immutable snapshot and recommend.

    Blocked drafts are rejected with :class:`WizardDraftBlockedError` (hard
    conflicts) before any snapshot or formal recommendation is generated.
    Repeated submission of an unchanged draft is rejected with
    :class:`WizardAlreadySubmittedError`.
    """
    if not isinstance(draft_id, str):
        raise TypeError("submit_draft expects a string draft_id")
    if expected_revision is not None and (
        isinstance(expected_revision, bool) or not isinstance(expected_revision, int)
    ):
        raise WizardDraftInvalidError(
            [_issue("expected_revision", "Input should be an integer", "int_type")]
        )

    now = _utc_now_iso()
    with open_connection(db_path) as connection:
        row = _load_draft_row(connection, draft_id)
        status = row["status"]
        if status == "submitted":
            raise WizardAlreadySubmittedError(
                draft_id,
                int(row["revision"]),
                row["latest_snapshot_trace_id"],
                row["latest_recommendation_id"],
            )
        if status == "submitting":
            raise WizardStateConflictError(draft_id, status)
        if status != "editing":
            raise WizardStateConflictError(draft_id, status)
        revision = int(row["revision"])
        if expected_revision is not None and expected_revision != revision:
            raise WizardRevisionConflictError(draft_id, revision)
        cursor = connection.execute(
            """
            UPDATE wizard_drafts
            SET status = 'submitting', updated_at = ?
            WHERE draft_id = ? AND revision = ? AND status = 'editing'
            """,
            (now, draft_id, revision),
        )
        if cursor.rowcount != 1:
            fresh = _load_draft_row(connection, draft_id)
            if fresh["status"] == "submitted":
                raise WizardAlreadySubmittedError(
                    draft_id,
                    int(fresh["revision"]),
                    fresh["latest_snapshot_trace_id"],
                    fresh["latest_recommendation_id"],
                )
            raise WizardStateConflictError(draft_id, fresh["status"])
        reserved = _load_draft_row(connection, draft_id)

    try:
        return _complete_submission(db_path, reserved)
    except BaseException:
        _release_reservation(db_path, draft_id, revision)
        raise


def get_current_recommendation(
    db_path: str | Path,
    draft_id: str,
    *,
    snapshot_trace_id: str | None = None,
) -> dict[str, Any]:
    """Read the binding/current recommendation (stale ones stay readable and
    are explicitly marked ``state=stale``)."""
    if not isinstance(draft_id, str):
        raise TypeError("get_current_recommendation expects a string draft_id")
    with open_connection(db_path) as connection:
        draft_row = _load_draft_row(connection, draft_id)
        snapshot_row = _load_latest_snapshot(connection, draft_row)
        if snapshot_row is None:
            raise WizardRecommendationNotFoundError(draft_id)
        if snapshot_trace_id is not None and snapshot_trace_id != snapshot_row["trace_id"]:
            raise WizardSnapshotMismatchError(draft_id)
    return _snapshot_payload(db_path, draft_row, snapshot_row)


def request_current_recommendation(
    db_path: str | Path,
    draft_id: str,
    *,
    snapshot_trace_id: str | None = None,
) -> dict[str, Any]:
    """Return the current recommendation for the draft's latest snapshot.

    Fails with :class:`WizardNotSubmittedError` when nothing was submitted,
    :class:`WizardRecommendationStaleError` after the input changed, and
    :class:`WizardSnapshotMismatchError` when a foreign snapshot id is given.
    The underlying recommendation generation is idempotent.
    """
    if not isinstance(draft_id, str):
        raise TypeError("request_current_recommendation expects a string draft_id")
    with open_connection(db_path) as connection:
        draft_row = _load_draft_row(connection, draft_id)
        snapshot_row = _load_latest_snapshot(connection, draft_row)
        if snapshot_row is None:
            raise WizardNotSubmittedError(draft_id)
        if snapshot_trace_id is not None and snapshot_trace_id != snapshot_row["trace_id"]:
            raise WizardSnapshotMismatchError(draft_id)
        stale, _ = _snapshot_is_stale(snapshot_row, draft_row)
        if stale or draft_row["status"] != "submitted":
            raise WizardRecommendationStaleError(
                draft_id,
                snapshot_row["trace_id"],
                snapshot_row["recommendation_id"],
            )
        trace_id = snapshot_row["trace_id"]
        stored_recommendation_id = snapshot_row["recommendation_id"]
        if stored_recommendation_id is None:
            raise WizardStoreError("wizard snapshot has no bound recommendation")

    recommendation = generate_and_save_recommendation(db_path, trace_id)
    if recommendation["id"] != stored_recommendation_id:
        raise WizardStoreError(
            "recomputed recommendation id does not match the stored binding"
        )
    return _snapshot_payload(db_path, draft_row, snapshot_row)


def get_snapshot(
    db_path: str | Path,
    draft_id: str,
    *,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """Read a snapshot bound to this draft (default: the latest submission)."""
    if not isinstance(draft_id, str):
        raise TypeError("get_snapshot expects a string draft_id")
    with open_connection(db_path) as connection:
        draft_row = _load_draft_row(connection, draft_id)
        if trace_id is None:
            snapshot_row = _load_latest_snapshot(connection, draft_row)
            if snapshot_row is None:
                raise WizardSnapshotNotFoundError(draft_id)
        else:
            snapshot_row = connection.execute(
                _SELECT_SNAPSHOT_SQL, (trace_id,)
            ).fetchone()
            if snapshot_row is None:
                raise WizardSnapshotNotFoundError(draft_id)
            if snapshot_row["draft_id"] != draft_id:
                raise WizardSnapshotMismatchError(draft_id)
    return _snapshot_payload(db_path, draft_row, snapshot_row)


def steps_metadata() -> list[dict[str, Any]]:
    """Static step metadata for the wizard UI (no user data)."""
    steps: list[dict[str, Any]] = [
        {"step": step, "group": STEP_TO_GROUP[step], "title": STEP_TITLES[step]}
        for step in sorted(STEP_TO_GROUP)
    ]
    steps.append({"step": 8, "group": None, "title": STEP_TITLES[8]})
    return steps
