"""Persistence and orchestration for deterministic Phase 3 recommendations.

A recommendation is generated from an **already saved** CompanyProfile
snapshot (keyed by its ``trace_id``) and persisted together with its full
deterministic trace:

* a missing profile snapshot raises :class:`ProfileNotFoundError`;
* a profile snapshot saved as ``blocked`` raises :class:`ProfileBlockedError`
  before the recommendation engine runs — no recommendation is generated or
  persisted, and the error carries only safe fields (the profile trace_id and
  the hard-conflict codes, never profile text);
* the deterministic recommendation id, ``created_at`` (equal to the profile's
  ``created_at``) and the trace are derived purely from the input snapshot and
  the rule/architecture/catalog versions by the Phase 3 engine;
* saving is idempotent: re-running the same input snapshot produces the same
  recommendation id and byte-identical JSON, and the existing row (including
  its ``saved_at``) is kept untouched;
* stored JSON is re-validated through the contract models on read, so a
  corrupt/tampered row fails closed instead of being returned unchecked.

All SQL uses ``?`` bound parameters. Connections are opened per operation via
:func:`app.db.connection.open_connection` and always closed. No function logs
profile content, aliases or user text.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from pydantic import ValidationError

from app.db.connection import open_connection
from app.schemas.common import InputAssessment
from app.schemas.company_profile import CompanyProfile
from app.schemas.recommendation import Recommendation
from app.schemas.recommendation_trace import RecommendationTrace
from app.services.recommendation_engine import build_recommendation

__all__ = [
    "ProfileBlockedError",
    "ProfileNotFoundError",
    "RecommendationNotFoundError",
    "RecommendationStoreError",
    "generate_and_save_recommendation",
    "get_recommendation",
    "get_recommendation_trace",
    "load_profile_for_recommendation",
]


class ProfileNotFoundError(LookupError):
    """Raised when no saved CompanyProfile snapshot exists for ``trace_id``."""

    def __init__(self, trace_id: str) -> None:
        self.trace_id = trace_id
        super().__init__(f"company profile snapshot not found for trace_id={trace_id!r}")


class ProfileBlockedError(Exception):
    """Raised when the saved CompanyProfile snapshot is blocked by hard conflicts."""

    def __init__(self, trace_id: str, blocking_conflict_codes: Sequence[str]) -> None:
        self.trace_id = trace_id
        self.blocking_conflict_codes = tuple(blocking_conflict_codes)
        super().__init__(
            "company profile snapshot is blocked by hard conflicts "
            f"for trace_id={trace_id!r}"
        )


class RecommendationNotFoundError(LookupError):
    """Raised when no persisted recommendation exists for ``recommendation_id``."""

    def __init__(self, recommendation_id: str) -> None:
        self.recommendation_id = recommendation_id
        super().__init__(
            f"recommendation not found for recommendation_id={recommendation_id!r}"
        )


class RecommendationStoreError(RuntimeError):
    """Raised when stored data cannot be trusted (corrupt row or conflicting id).

    Messages never include profile content or raw payloads.
    """


_INSERT_RECOMMENDATION_SQL = """
INSERT INTO recommendations (
    recommendation_id,
    trace_id,
    schema_version,
    status,
    recommendation_json,
    trace_json,
    created_at,
    saved_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""

_SELECT_RECOMMENDATION_SQL = """
SELECT recommendation_json, trace_json, saved_at
FROM recommendations
WHERE recommendation_id = ?
"""

_SELECT_RECOMMENDATION_JSON_SQL = """
SELECT recommendation_json
FROM recommendations
WHERE recommendation_id = ?
"""

_SELECT_RECOMMENDATION_TRACE_SQL = """
SELECT trace_json
FROM recommendations
WHERE recommendation_id = ?
"""

_SELECT_PROFILE_SQL = """
SELECT profile_json, assessment_json, validation_status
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


def _is_primary_key_conflict(exc: sqlite3.IntegrityError) -> bool:
    message = str(exc)
    return "recommendations.recommendation_id" in message and (
        "UNIQUE constraint failed" in message
        or "PRIMARY KEY constraint failed" in message
    )


def load_profile_for_recommendation(
    db_path: str | Path,
    trace_id: str,
) -> CompanyProfile:
    """Load and validate the saved CompanyProfile for ``trace_id``.

    Raises :class:`ProfileNotFoundError` when the snapshot does not exist and
    :class:`ProfileBlockedError` when the stored snapshot is blocked (with only
    safe fields in the exception). Stored JSON is re-validated through the
    contract models; corrupt rows fail closed with
    :class:`RecommendationStoreError`.
    """
    if not isinstance(trace_id, str):
        raise TypeError("load_profile_for_recommendation expects a string trace_id")

    with open_connection(db_path) as connection:
        row = connection.execute(_SELECT_PROFILE_SQL, (trace_id,)).fetchone()

    if row is None:
        raise ProfileNotFoundError(trace_id)

    try:
        profile = CompanyProfile.model_validate(json.loads(row["profile_json"]))
        assessment = InputAssessment.model_validate(json.loads(row["assessment_json"]))
    except (TypeError, ValueError, ValidationError) as exc:
        raise RecommendationStoreError(
            "stored company profile snapshot failed contract validation"
        ) from exc

    stored_status = row["validation_status"]
    if stored_status != assessment.status:
        raise RecommendationStoreError(
            "stored company profile validation_status does not match its assessment"
        )

    if stored_status == "blocked" or assessment.status == "blocked":
        codes = tuple(issue.code for issue in assessment.hard_conflicts)
        raise ProfileBlockedError(trace_id, codes)

    return profile


def generate_and_save_recommendation(
    db_path: str | Path,
    trace_id: str,
) -> dict[str, Any]:
    """Generate a recommendation from the saved profile and persist it.

    Returns the normalized Recommendation payload (contract shape). Repeated
    calls for the same input snapshot and catalog versions return the same
    payload and keep the first persisted row (including its ``saved_at``).
    """
    profile = load_profile_for_recommendation(db_path, trace_id)
    result = build_recommendation(profile)
    recommendation = result.recommendation
    trace = result.trace

    normalized_recommendation = recommendation.model_dump(mode="json")
    normalized_trace = trace.model_dump(mode="json")
    recommendation_json = _canonical_json(normalized_recommendation)
    trace_json = _canonical_json(normalized_trace)

    existing = _read_existing_row(db_path, recommendation.id)
    if existing is not None:
        return _verify_and_return_existing(
            existing, recommendation_json, trace_json
        )

    saved_at = _utc_now_iso()
    try:
        with open_connection(db_path) as connection:
            connection.execute(
                _INSERT_RECOMMENDATION_SQL,
                (
                    recommendation.id,
                    profile.trace_id,
                    recommendation.schema_version,
                    recommendation.status.value,
                    recommendation_json,
                    trace_json,
                    normalized_recommendation["created_at"],
                    saved_at,
                ),
            )
    except sqlite3.IntegrityError as exc:
        if not _is_primary_key_conflict(exc):
            raise
        # A concurrent writer inserted the same deterministic id first: treat
        # it as an idempotent repeat and verify the stored payload matches.
        existing = _read_existing_row(db_path, recommendation.id)
        if existing is None:
            raise RecommendationStoreError(
                "recommendation insert conflicted but no row could be read back"
            ) from exc
        return _verify_and_return_existing(existing, recommendation_json, trace_json)

    return normalized_recommendation


def _read_existing_row(
    db_path: str | Path, recommendation_id: str
) -> sqlite3.Row | None:
    with open_connection(db_path) as connection:
        return connection.execute(
            _SELECT_RECOMMENDATION_SQL, (recommendation_id,)
        ).fetchone()


def _verify_and_return_existing(
    row: sqlite3.Row,
    recommendation_json: str,
    trace_json: str,
) -> dict[str, Any]:
    """Return the stored recommendation if it matches; fail closed otherwise."""
    try:
        stored_recommendation = json.loads(row["recommendation_json"])
        stored_trace = json.loads(row["trace_json"])
    except (TypeError, ValueError) as exc:
        raise RecommendationStoreError(
            "stored recommendation row is not valid JSON"
        ) from exc
    if (
        _canonical_json(stored_recommendation) != recommendation_json
        or _canonical_json(stored_trace) != trace_json
    ):
        raise RecommendationStoreError(
            "existing recommendation row does not match the deterministically "
            "computed recommendation for this input snapshot"
        )
    try:
        return Recommendation.model_validate(stored_recommendation).model_dump(
            mode="json"
        )
    except (TypeError, ValueError, ValidationError) as exc:
        raise RecommendationStoreError(
            "stored recommendation failed contract validation"
        ) from exc


def get_recommendation(
    db_path: str | Path,
    recommendation_id: str,
) -> dict[str, Any] | None:
    """Return the persisted Recommendation payload, or ``None`` when absent."""
    if not isinstance(recommendation_id, str):
        raise TypeError("get_recommendation expects a string recommendation_id")

    with open_connection(db_path) as connection:
        row = connection.execute(
            _SELECT_RECOMMENDATION_JSON_SQL, (recommendation_id,)
        ).fetchone()
    if row is None:
        return None

    try:
        return Recommendation.model_validate(
            json.loads(row["recommendation_json"])
        ).model_dump(mode="json")
    except (TypeError, ValueError, ValidationError) as exc:
        raise RecommendationStoreError(
            "stored recommendation failed contract validation"
        ) from exc


def get_recommendation_trace(
    db_path: str | Path,
    recommendation_id: str,
) -> dict[str, Any] | None:
    """Return the persisted RecommendationTrace payload, or ``None`` when absent."""
    if not isinstance(recommendation_id, str):
        raise TypeError("get_recommendation_trace expects a string recommendation_id")

    with open_connection(db_path) as connection:
        row = connection.execute(
            _SELECT_RECOMMENDATION_TRACE_SQL, (recommendation_id,)
        ).fetchone()
    if row is None:
        return None

    try:
        return RecommendationTrace.model_validate(
            json.loads(row["trace_json"])
        ).model_dump(mode="json")
    except (TypeError, ValueError, ValidationError) as exc:
        raise RecommendationStoreError(
            "stored recommendation trace failed contract validation"
        ) from exc
