"""Idempotent database initialization.

Run explicitly with::

    python -m app.db.init_db

The command prints the resolved database path only (never any stored data).
``init_db`` is also called from the FastAPI lifespan in :mod:`app.main` so the
API can start against a fresh path.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from app.core.config import Settings, get_settings
from app.db.connection import open_connection
from app.services.document_analysis_store import (
    DOCUMENT_ANALYSIS_RECORDS_DDL,
    DOCUMENT_ANALYSIS_RECORDS_INDEX_DDL,
    DOCUMENT_ANALYSIS_RECORDS_IMMUTABLE_DDL,
    DOCUMENT_ANALYSIS_RECORDS_NO_DELETE_DDL,
)
from app.services.benchmark_store import BENCHMARK_DDL_STATEMENTS

__all__ = [
    "BENCHMARK_DDL_STATEMENTS",
    "COMPANY_PROFILES_DDL",
    "DOCUMENT_ANALYSIS_RECORDS_DDL",
    "DOCUMENT_ANALYSIS_RECORDS_INDEX_DDL",
    "DOCUMENT_ANALYSIS_RECORDS_IMMUTABLE_DDL",
    "DOCUMENT_ANALYSIS_RECORDS_NO_DELETE_DDL",
    "RECOMMENDATIONS_DDL",
    "RECOMMENDATIONS_TRACE_INDEX_DDL",
    "REPORTS_DDL",
    "REPORTS_LINEAGE_INDEX_DDL",
    "REPORT_SNAPSHOTS_DDL",
    "WIZARD_DRAFTS_DDL",
    "WIZARD_SNAPSHOTS_DDL",
    "WIZARD_SNAPSHOTS_DRAFT_INDEX_DDL",
    "init_db",
    "main",
]

COMPANY_PROFILES_DDL = """
CREATE TABLE IF NOT EXISTS company_profiles (
    trace_id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL,
    validation_status TEXT NOT NULL CHECK (validation_status IN ('ready', 'blocked')),
    created_at TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    assessment_json TEXT NOT NULL
)
"""

RECOMMENDATIONS_DDL = """
CREATE TABLE IF NOT EXISTS recommendations (
    recommendation_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'recommended',
        'partial',
        'no_suitable_solution',
        'blocked_by_hard_conflict'
    )),
    recommendation_json TEXT NOT NULL,
    trace_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    saved_at TEXT NOT NULL
)
"""

RECOMMENDATIONS_TRACE_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS idx_recommendations_trace_id
ON recommendations (trace_id)
"""

REPORTS_DDL = """
CREATE TABLE IF NOT EXISTS reports (
    report_id TEXT PRIMARY KEY,
    recommendation_id TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    status TEXT NOT NULL,
    input_snapshot_id TEXT NOT NULL,
    input_sha256 TEXT NOT NULL,
    input_lineage TEXT NOT NULL,
    draft_id TEXT,
    report_json TEXT NOT NULL,
    recommendation_json TEXT NOT NULL,
    trace_json TEXT NOT NULL,
    report_digest TEXT NOT NULL,
    created_at TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    stale INTEGER NOT NULL DEFAULT 0 CHECK (stale IN (0, 1)),
    stale_reason TEXT,
    stale_at TEXT
)
"""

REPORTS_LINEAGE_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS idx_reports_lineage
ON reports (input_lineage)
"""

REPORT_SNAPSHOTS_DDL = """
CREATE TABLE IF NOT EXISTS report_snapshots (
    report_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('input', 'rule', 'catalog', 'price', 'formula', 'calculation', 'calibration')),
    snapshot_id TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    content_sha256 TEXT,
    snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (report_id, kind),
    FOREIGN KEY (report_id) REFERENCES reports (report_id)
)
"""

WIZARD_DRAFTS_DDL = """
CREATE TABLE IF NOT EXISTS wizard_drafts (
    draft_id TEXT PRIMARY KEY,
    title TEXT,
    status TEXT NOT NULL CHECK (status IN ('editing', 'submitting', 'submitted')),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    current_step INTEGER NOT NULL CHECK (current_step BETWEEN 1 AND 8),
    draft_data_json TEXT NOT NULL,
    latest_snapshot_trace_id TEXT,
    latest_recommendation_id TEXT,
    submitted_revision INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

WIZARD_SNAPSHOTS_DDL = """
CREATE TABLE IF NOT EXISTS wizard_snapshots (
    trace_id TEXT PRIMARY KEY,
    draft_id TEXT NOT NULL,
    draft_revision INTEGER NOT NULL,
    draft_content_digest TEXT NOT NULL,
    input_snapshot_id TEXT NOT NULL,
    workload_profile_json TEXT NOT NULL,
    formula_registry_version TEXT NOT NULL,
    recommendation_id TEXT,
    stale INTEGER NOT NULL DEFAULT 0 CHECK (stale IN (0, 1)),
    stale_reason TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (trace_id) REFERENCES company_profiles (trace_id),
    FOREIGN KEY (draft_id) REFERENCES wizard_drafts (draft_id)
)
"""

WIZARD_SNAPSHOTS_DRAFT_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS idx_wizard_snapshots_draft_id
ON wizard_snapshots (draft_id)
"""


def init_db(db_path: str | Path | Settings) -> Path:
    """Create the schema if missing and return the resolved database path.

    Safe to call repeatedly: uses ``CREATE TABLE IF NOT EXISTS`` and never
    touches existing rows. Creates missing parent directories.
    """
    if isinstance(db_path, Settings):
        db_path = db_path.db_path
    path = Path(db_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open_connection(path) as connection:
        connection.execute(COMPANY_PROFILES_DDL)
        connection.execute(RECOMMENDATIONS_DDL)
        connection.execute(RECOMMENDATIONS_TRACE_INDEX_DDL)
        connection.execute(WIZARD_DRAFTS_DDL)
        connection.execute(WIZARD_SNAPSHOTS_DDL)
        connection.execute(WIZARD_SNAPSHOTS_DRAFT_INDEX_DDL)
        # Stage-6 reports: additive, idempotent tables (report + snapshots for
        # input, rule, catalog, price, formula and calculation).
        connection.execute(REPORTS_DDL)
        connection.execute(REPORTS_LINEAGE_INDEX_DDL)
        connection.execute(REPORT_SNAPSHOTS_DDL)
        # Existing stage-6 databases created before the explicit price/formula
        # snapshots: rebuild the table to widen the kind CHECK constraint,
        # keeping every stored row.
        snapshots_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' "
            "AND name = 'report_snapshots'"
        ).fetchone()
        if snapshots_sql is not None and "'calibration'" not in (snapshots_sql[0] or ""):
            connection.execute(
                "ALTER TABLE report_snapshots RENAME TO report_snapshots_legacy"
            )
            connection.execute(REPORT_SNAPSHOTS_DDL)
            connection.execute(
                "INSERT INTO report_snapshots (report_id, kind, snapshot_id, "
                "schema_version, content_sha256, snapshot_json, created_at) "
                "SELECT report_id, kind, snapshot_id, schema_version, "
                "content_sha256, snapshot_json, created_at "
                "FROM report_snapshots_legacy"
            )
            connection.execute("DROP TABLE report_snapshots_legacy")
        # Stage-5 document analysis records: additive, idempotent migration
        # for existing databases (append-only table, no changes to old rows).
        connection.execute(DOCUMENT_ANALYSIS_RECORDS_DDL)
        connection.execute(DOCUMENT_ANALYSIS_RECORDS_INDEX_DDL)
        connection.execute(DOCUMENT_ANALYSIS_RECORDS_IMMUTABLE_DDL)
        connection.execute(DOCUMENT_ANALYSIS_RECORDS_NO_DELETE_DDL)
        # Stage-7 benchmark runs: additive, idempotent tables.  Run metadata,
        # raw observations, aggregates, invalid samples and events live in
        # separate tables; observations/aggregates/invalid samples are
        # write-once and terminal runs are immutable at the trigger level.
        for statement in BENCHMARK_DDL_STATEMENTS:
            connection.execute(statement)
    return path


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: initialize the configured database and print its path."""
    parser = argparse.ArgumentParser(
        prog="python -m app.db.init_db",
        description="Initialize the RAG Planner SQLite database (idempotent).",
    )
    parser.parse_args(argv)
    settings = get_settings()
    path = init_db(settings.db_path)
    print(str(path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
