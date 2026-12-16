"""Unit tests for the recommendation persistence store.

Covers the recommendations table (idempotent initialization, columns, status
CHECK), deterministic generation/persistence from a saved CompanyProfile
snapshot, idempotent repeat saves, missing/blocked profile handling, trace
persistence and fail-closed reads of corrupt rows.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path

import pytest

from app.db.connection import open_connection
from app.db.init_db import init_db
from app.schemas.company_profile import CompanyProfile
from app.schemas.recommendation import Recommendation
from app.schemas.recommendation_trace import RecommendationTrace
from app.services.case_loader import load_case_bundle
from app.services.profile_store import save_company_profile
from app.services.recommendation_engine import build_recommendation
from app.services.recommendation_store import (
    ProfileBlockedError,
    ProfileNotFoundError,
    RecommendationStoreError,
    generate_and_save_recommendation,
    get_recommendation,
    get_recommendation_trace,
    load_profile_for_recommendation,
)
from app.schemas.input_validation import assess_company_profile

ROOT = Path(__file__).resolve().parents[2]
MINIMAL_PATH = ROOT / "tests" / "fixtures" / "profiles" / "minimal.json"
EGRESS_FIELDS = (
    "raw_documents_egress_allowed",
    "retrieval_chunks_egress_allowed",
    "user_query_egress_allowed",
    "model_output_egress_allowed",
)

EXPECTED_RECOMMENDATION_COLUMNS = [
    ("recommendation_id", "TEXT", 0, 1),
    ("trace_id", "TEXT", 1, 0),
    ("schema_version", "TEXT", 1, 0),
    ("status", "TEXT", 1, 0),
    ("recommendation_json", "TEXT", 1, 0),
    ("trace_json", "TEXT", 1, 0),
    ("created_at", "TEXT", 1, 0),
    ("saved_at", "TEXT", 1, 0),
]


def _case_profile(case_id: str = "case_01_low_risk_low_load_low_budget") -> CompanyProfile:
    return load_case_bundle(case_id).variants[0].input


def _blocked_profile() -> CompanyProfile:
    payload = copy.deepcopy(json.loads(MINIMAL_PATH.read_text(encoding="utf-8")))
    payload["trace_id"] = "fixture-blocked-001"
    payload["deployment"]["deployment_mode"] = "public_model_api"
    for field in EGRESS_FIELDS:
        payload["security"][field] = True
    payload["security"]["external_service_permission"] = "not_allowed"
    profile = CompanyProfile.model_validate(payload)
    assert assess_company_profile(profile).status == "blocked"
    return profile


def _recommendation_columns(db_path: Path) -> list[tuple[str, str, int, int]]:
    with open_connection(db_path) as connection:
        rows = connection.execute("PRAGMA table_info(recommendations)").fetchall()
    return [(row["name"], row["type"], row["notnull"], row["pk"]) for row in rows]


def _recommendation_count(db_path: Path) -> int:
    with open_connection(db_path) as connection:
        return int(
            connection.execute("SELECT COUNT(*) AS n FROM recommendations").fetchone()["n"]
        )


# ---------------------------------------------------------------------------
# Table initialization
# ---------------------------------------------------------------------------
def test_init_db_creates_recommendations_table_idempotently(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    assert _recommendation_columns(tmp_db_path) == EXPECTED_RECOMMENDATION_COLUMNS

    with open_connection(tmp_db_path) as connection:
        connection.execute(
            "INSERT INTO recommendations ("
            "recommendation_id, trace_id, schema_version, status, "
            "recommendation_json, trace_json, created_at, saved_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "rec_keep",
                "trace-keep",
                "1.0.0",
                "recommended",
                "{}",
                "{}",
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:01Z",
            ),
        )

    init_db(tmp_db_path)
    init_db(tmp_db_path)

    with open_connection(tmp_db_path) as connection:
        rows = connection.execute(
            "SELECT recommendation_id, status FROM recommendations"
        ).fetchall()
    assert [(row["recommendation_id"], row["status"]) for row in rows] == [
        ("rec_keep", "recommended")
    ]


def test_recommendation_status_check_constraint(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    with pytest.raises(sqlite3.IntegrityError):
        with open_connection(tmp_db_path) as connection:
            connection.execute(
                "INSERT INTO recommendations ("
                "recommendation_id, trace_id, schema_version, status, "
                "recommendation_json, trace_json, created_at, saved_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("rec_bad", "t", "1.0.0", "unknown", "{}", "{}", "t1", "t2"),
            )


def test_init_db_does_not_break_existing_profile_table(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    init_db(tmp_db_path)
    with open_connection(tmp_db_path) as connection:
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert {"company_profiles", "recommendations"} <= tables


# ---------------------------------------------------------------------------
# Generate / persist / read
# ---------------------------------------------------------------------------
def test_generate_persists_recommendation_and_trace(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    profile = _case_profile()
    save_company_profile(tmp_db_path, profile)

    expected = build_recommendation(profile)
    payload = generate_and_save_recommendation(tmp_db_path, profile.trace_id)

    assert payload == expected.recommendation.model_dump(mode="json")
    assert Recommendation.model_validate(payload).model_dump(mode="json") == payload

    with open_connection(tmp_db_path) as connection:
        row = connection.execute(
            "SELECT * FROM recommendations WHERE recommendation_id = ?",
            (payload["id"],),
        ).fetchone()
    assert row is not None
    assert row["trace_id"] == profile.trace_id == payload["trace_id"]
    assert row["schema_version"] == "1.0.0"
    assert row["status"] == payload["status"]
    assert (
        row["created_at"]
        == payload["created_at"]
        == profile.model_dump(mode="json")["created_at"]
    )
    assert row["saved_at"].endswith("Z")
    assert json.loads(row["recommendation_json"]) == payload
    assert json.loads(row["trace_json"]) == expected.trace.model_dump(mode="json")

    assert get_recommendation(tmp_db_path, payload["id"]) == payload
    trace = get_recommendation_trace(tmp_db_path, payload["id"])
    assert trace == expected.trace.model_dump(mode="json")
    assert RecommendationTrace.model_validate(trace).recommendation_id == payload["id"]
    assert trace["candidates"] and trace["rule_evaluations"] and trace["tier_rules"]


def test_repeat_generation_is_deterministic_and_idempotent(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    profile = _case_profile()
    save_company_profile(tmp_db_path, profile)

    first = generate_and_save_recommendation(tmp_db_path, profile.trace_id)
    with open_connection(tmp_db_path) as connection:
        first_saved_at = connection.execute(
            "SELECT saved_at FROM recommendations WHERE recommendation_id = ?",
            (first["id"],),
        ).fetchone()["saved_at"]

    second = generate_and_save_recommendation(tmp_db_path, profile.trace_id)

    assert second == first
    assert _recommendation_count(tmp_db_path) == 1
    with open_connection(tmp_db_path) as connection:
        row = connection.execute(
            "SELECT saved_at FROM recommendations WHERE recommendation_id = ?",
            (first["id"],),
        ).fetchone()
    assert row["saved_at"] == first_saved_at
    assert get_recommendation(tmp_db_path, first["id"]) == first


def test_get_returns_none_for_unknown_ids(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    assert get_recommendation(tmp_db_path, "rec_missing") is None
    assert get_recommendation_trace(tmp_db_path, "rec_missing") is None


def test_created_at_is_derived_from_input_snapshot(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    profile = _case_profile()
    save_company_profile(tmp_db_path, profile)
    payload = generate_and_save_recommendation(tmp_db_path, profile.trace_id)
    assert payload["created_at"] == profile.model_dump(mode="json")["created_at"]
    assert payload["id"].startswith("rec_")
    assert payload["references"]["input_snapshot_id"].startswith("profile_")
    assert payload["references"]["calculation_snapshot_id"].startswith("calc_")


# ---------------------------------------------------------------------------
# Missing / blocked profile
# ---------------------------------------------------------------------------
def test_missing_profile_raises_not_found(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    with pytest.raises(ProfileNotFoundError):
        load_profile_for_recommendation(tmp_db_path, "no-such-profile")
    with pytest.raises(ProfileNotFoundError):
        generate_and_save_recommendation(tmp_db_path, "no-such-profile")
    assert _recommendation_count(tmp_db_path) == 0


def test_blocked_profile_is_rejected_before_generation(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    profile = _blocked_profile()
    saved = save_company_profile(tmp_db_path, profile)
    assert saved["assessment"]["status"] == "blocked"

    with pytest.raises(ProfileBlockedError) as excinfo:
        load_profile_for_recommendation(tmp_db_path, profile.trace_id)
    assert excinfo.value.trace_id == profile.trace_id
    assert excinfo.value.blocking_conflict_codes
    assert profile.project.project_name not in str(excinfo.value)

    with pytest.raises(ProfileBlockedError):
        generate_and_save_recommendation(tmp_db_path, profile.trace_id)
    assert _recommendation_count(tmp_db_path) == 0


# ---------------------------------------------------------------------------
# Fail-closed reads
# ---------------------------------------------------------------------------
def test_corrupt_stored_recommendation_fails_closed(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    profile = _case_profile()
    save_company_profile(tmp_db_path, profile)
    payload = generate_and_save_recommendation(tmp_db_path, profile.trace_id)

    with open_connection(tmp_db_path) as connection:
        connection.execute(
            "UPDATE recommendations SET recommendation_json = ? "
            "WHERE recommendation_id = ?",
            ("{}", payload["id"]),
        )

    with pytest.raises(RecommendationStoreError):
        get_recommendation(tmp_db_path, payload["id"])
    # Repeat generation detects that the stored row no longer matches.
    with pytest.raises(RecommendationStoreError):
        generate_and_save_recommendation(tmp_db_path, profile.trace_id)


def test_corrupt_stored_trace_fails_closed(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    profile = _case_profile()
    save_company_profile(tmp_db_path, profile)
    payload = generate_and_save_recommendation(tmp_db_path, profile.trace_id)

    with open_connection(tmp_db_path) as connection:
        connection.execute(
            "UPDATE recommendations SET trace_json = ? WHERE recommendation_id = ?",
            ('{"not":"a trace"}', payload["id"]),
        )

    with pytest.raises(RecommendationStoreError):
        get_recommendation_trace(tmp_db_path, payload["id"])
