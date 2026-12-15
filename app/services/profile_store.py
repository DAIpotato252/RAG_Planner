"""Persistence service for saved CompanyProfile snapshots.

A saved profile is an **immutable snapshot** keyed by ``trace_id``:

* structural validation happens before this module is called (the HTTP layer
  receives a validated :class:`~app.schemas.company_profile.CompanyProfile`);
* semantic assessment via ``assess_company_profile`` decides the stored
  ``validation_status`` (``ready`` / ``blocked``); blocked drafts are stored
  with their hard conflicts intact;
* the normalized profile JSON and the normalized assessment JSON are generated
  from the contract models, so what is returned on save is exactly what is
  read back later;
* duplicate ``trace_id`` inserts are rejected without touching the existing
  row — snapshots are never updated in place.

All SQL uses ``?`` bound parameters. Connections are opened per operation via
:func:`app.db.connection.open_connection` and always closed. Neither function
logs profile content, aliases or user text.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.db.connection import open_connection
from app.schemas.common import InputAssessment
from app.schemas.company_profile import CompanyProfile
from app.schemas.input_validation import assess_company_profile

__all__ = [
    "DuplicateProfileError",
    "get_company_profile",
    "save_company_profile",
]


class DuplicateProfileError(Exception):
    """Raised when a snapshot with the same ``trace_id`` already exists."""

    def __init__(self, trace_id: str) -> None:
        self.trace_id = trace_id
        super().__init__(
            f"company profile snapshot already exists for trace_id={trace_id!r}"
        )


_INSERT_PROFILE_SQL = """
INSERT INTO company_profiles (
    trace_id,
    schema_version,
    validation_status,
    created_at,
    saved_at,
    profile_json,
    assessment_json
) VALUES (?, ?, ?, ?, ?, ?, ?)
"""

_SELECT_PROFILE_SQL = """
SELECT profile_json, assessment_json, saved_at
FROM company_profiles
WHERE trace_id = ?
"""


def _utc_now_iso() -> str:
    """Current UTC time as a timezone-aware ISO8601 string (``Z`` suffix)."""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _canonical_json(value: Any) -> str:
    """Serialize contract data deterministically (UTF-8 friendly JSON text)."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _is_trace_id_uniqueness_error(exc: sqlite3.IntegrityError) -> bool:
    message = str(exc)
    return "company_profiles.trace_id" in message and (
        "UNIQUE constraint failed" in message
        or "PRIMARY KEY constraint failed" in message
    )


def save_company_profile(
    db_path: str | Path,
    profile: CompanyProfile,
) -> dict[str, Any]:
    """Assess and persist an immutable snapshot, returning the API payload.

    The returned mapping has exactly the response shape
    ``{"profile": ..., "assessment": ..., "saved_at": ...}``. The assessment
    is computed before the insert; a blocked assessment is still a valid
    draft and is stored with ``validation_status='blocked'``.
    """
    if not isinstance(profile, CompanyProfile):
        raise TypeError("save_company_profile expects a validated CompanyProfile")

    assessment = assess_company_profile(profile)
    normalized_profile = profile.model_dump(mode="json")
    normalized_assessment = assessment.model_dump(mode="json")
    saved_at = _utc_now_iso()

    profile_json = _canonical_json(normalized_profile)
    assessment_json = _canonical_json(normalized_assessment)

    try:
        with open_connection(db_path) as connection:
            connection.execute(
                _INSERT_PROFILE_SQL,
                (
                    profile.trace_id,
                    profile.schema_version,
                    assessment.status,
                    normalized_profile["created_at"],
                    saved_at,
                    profile_json,
                    assessment_json,
                ),
            )
    except sqlite3.IntegrityError as exc:
        if _is_trace_id_uniqueness_error(exc):
            raise DuplicateProfileError(profile.trace_id) from exc
        raise

    return {
        "profile": normalized_profile,
        "assessment": normalized_assessment,
        "saved_at": saved_at,
    }


def get_company_profile(
    db_path: str | Path,
    trace_id: str,
) -> dict[str, Any] | None:
    """Return the saved snapshot payload for ``trace_id``, or ``None``.

    Stored JSON is re-validated through the contract models on read so the
    response is always the normalized contract shape and a tampered/corrupt
    row fails closed instead of being returned unchecked.
    """
    if not isinstance(trace_id, str):
        raise TypeError("get_company_profile expects a string trace_id")

    with open_connection(db_path) as connection:
        row = connection.execute(_SELECT_PROFILE_SQL, (trace_id,)).fetchone()
        if row is None:
            return None
        profile_json = row["profile_json"]
        assessment_json = row["assessment_json"]
        saved_at = row["saved_at"]

    normalized_profile = CompanyProfile.model_validate(
        json.loads(profile_json)
    ).model_dump(mode="json")
    normalized_assessment = InputAssessment.model_validate(
        json.loads(assessment_json)
    ).model_dump(mode="json")
    return {
        "profile": normalized_profile,
        "assessment": normalized_assessment,
        "saved_at": saved_at,
    }
