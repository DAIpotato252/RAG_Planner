"""Tests for the SQLite layer: init_db idempotency, schema and CLI."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.config import project_root
from app.db.connection import connect, open_connection
from app.db.init_db import init_db

EXPECTED_COLUMNS = [
    ("trace_id", "TEXT", 0, 1),
    ("schema_version", "TEXT", 1, 0),
    ("validation_status", "TEXT", 1, 0),
    ("created_at", "TEXT", 1, 0),
    ("saved_at", "TEXT", 1, 0),
    ("profile_json", "TEXT", 1, 0),
    ("assessment_json", "TEXT", 1, 0),
]


def _table_columns(db_path: Path) -> list[tuple[str, str, int, int]]:
    with open_connection(db_path) as connection:
        rows = connection.execute("PRAGMA table_info(company_profiles)").fetchall()
    return [(row["name"], row["type"], row["notnull"], row["pk"]) for row in rows]


def test_init_db_creates_parent_directories_and_table(tmp_db_path: Path) -> None:
    assert not tmp_db_path.parent.exists()
    resolved = init_db(tmp_db_path)
    assert resolved == tmp_db_path.resolve()
    assert tmp_db_path.is_file()
    assert _table_columns(tmp_db_path) == EXPECTED_COLUMNS


def test_init_db_is_idempotent_and_preserves_rows(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    with open_connection(tmp_db_path) as connection:
        connection.execute(
            "INSERT INTO company_profiles ("
            "trace_id, schema_version, validation_status, created_at, saved_at, "
            "profile_json, assessment_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "trace-keep-1",
                "1.0.0",
                "ready",
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:01Z",
                '{"trace_id": "trace-keep-1"}',
                '{"validation_status": "ready"}',
            ),
        )

    init_db(tmp_db_path)
    init_db(tmp_db_path)

    with open_connection(tmp_db_path) as connection:
        rows = connection.execute(
            "SELECT trace_id, validation_status FROM company_profiles"
        ).fetchall()
    assert [(row["trace_id"], row["validation_status"]) for row in rows] == [
        ("trace-keep-1", "ready")
    ]


def test_init_db_adds_stage5_document_analysis_schema_to_existing_db(
    tmp_db_path: Path,
) -> None:
    """A pre-stage-5 database gains the additive analysis table on next boot.

    Existing rows (here a saved CompanyProfile) survive, and the new table
    carries its index plus the no-update/no-delete immutability triggers.
    """
    init_db(tmp_db_path)
    with open_connection(tmp_db_path) as connection:
        connection.execute(
            "INSERT INTO company_profiles ("
            "trace_id, schema_version, validation_status, created_at, saved_at, "
            "profile_json, assessment_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "trace-old-db",
                "1.0.0",
                "ready",
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:01Z",
                '{"trace_id": "trace-old-db"}',
                '{"validation_status": "ready"}',
            ),
        )
        # Simulate a stage-4 database that predates the stage-5 migration.
        connection.execute("DROP TABLE document_analysis_records")

    init_db(tmp_db_path)
    init_db(tmp_db_path)

    with open_connection(tmp_db_path) as connection:
        objects = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'index', 'trigger')"
            ).fetchall()
        }
        old_rows = connection.execute(
            "SELECT trace_id FROM company_profiles"
        ).fetchall()
    assert "document_analysis_records" in objects
    assert "idx_document_analysis_draft" in objects
    assert "trg_document_analysis_no_update" in objects
    assert "trg_document_analysis_no_delete" in objects
    assert [row["trace_id"] for row in old_rows] == ["trace-old-db"]


def test_validation_status_check_constraint(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    base = (
        "trace-invalid",
        "1.0.0",
        "unknown",  # not allowed by CHECK
        "2026-01-01T00:00:00Z",
        "2026-01-01T00:00:01Z",
        "{}",
        "{}",
    )
    with pytest.raises(sqlite3.IntegrityError):
        with open_connection(tmp_db_path) as connection:
            connection.execute(
                "INSERT INTO company_profiles ("
                "trace_id, schema_version, validation_status, created_at, saved_at, "
                "profile_json, assessment_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                base,
            )


def test_open_connection_commits_and_closes(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    with open_connection(tmp_db_path) as connection:
        connection.execute(
            "INSERT INTO company_profiles VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("trace-c", "1.0.0", "blocked", "t1", "t2", "{}", "{}"),
        )
    with open_connection(tmp_db_path) as connection:
        count = connection.execute(
            "SELECT COUNT(*) AS n FROM company_profiles WHERE trace_id = ?",
            ("trace-c",),
        ).fetchone()["n"]
    assert count == 1


def test_open_connection_rolls_back_on_error(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    with pytest.raises(RuntimeError):
        with open_connection(tmp_db_path) as connection:
            connection.execute(
                "INSERT INTO company_profiles VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("trace-rb", "1.0.0", "ready", "t1", "t2", "{}", "{}"),
            )
            raise RuntimeError("force rollback")
    with open_connection(tmp_db_path) as connection:
        count = connection.execute(
            "SELECT COUNT(*) AS n FROM company_profiles WHERE trace_id = ?",
            ("trace-rb",),
        ).fetchone()["n"]
    assert count == 0


def test_connect_enables_foreign_keys_and_row_factory(tmp_db_path: Path) -> None:
    init_db(tmp_db_path)
    connection = connect(tmp_db_path)
    try:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.row_factory is sqlite3.Row
    finally:
        connection.close()


def test_init_db_cli_creates_database_and_prints_path_only(tmp_path: Path) -> None:
    db_path = tmp_path / "cli" / "nested" / "rag.sqlite3"
    env = os.environ.copy()
    env["RAG_PLANNER_DB_PATH"] = str(db_path)

    completed = subprocess.run(
        [sys.executable, "-m", "app.db.init_db"],
        cwd=project_root(),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip().splitlines() == [str(db_path.resolve())]
    assert db_path.is_file()
    assert _table_columns(db_path) == EXPECTED_COLUMNS
