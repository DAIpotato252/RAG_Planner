"""Immutable persistence for imported stage-5 document analysis records.

The store only ever INSERTs and SELECTs rows. A record keeps the original
(sanitized) DocumentProfile JSON, the mapped measured summary, the sanitized
source descriptor, schema/tool versions and the analyzer trace id. It is bound
to a draft, never to a submitted CompanyProfile snapshot: snapshots stay
immutable and simply become stale when a draft gains a new input revision.

This module deliberately performs no validation of profile contents (see
``app.services.document_analysis``) and never touches wizard draft rows.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

DOCUMENT_ANALYSIS_RECORDS_DDL = """
CREATE TABLE IF NOT EXISTS document_analysis_records (
    draft_id TEXT NOT NULL,
    analysis_id TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    tool_version TEXT NOT NULL,
    source_label TEXT NOT NULL,
    source_mode TEXT NOT NULL,
    representativeness TEXT NOT NULL,
    selection_method TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    draft_revision INTEGER NOT NULL CHECK (draft_revision >= 1),
    completion_status TEXT NOT NULL
        CHECK (completion_status IN ('complete', 'partial_failure', 'failed')),
    confidence TEXT NOT NULL CHECK (confidence IN ('low', 'medium', 'high')),
    status_json TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    PRIMARY KEY (draft_id, analysis_id),
    FOREIGN KEY (draft_id) REFERENCES wizard_drafts(draft_id)
)
"""

DOCUMENT_ANALYSIS_RECORDS_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_document_analysis_draft "
    "ON document_analysis_records (draft_id, imported_at DESC)"
)

#: Records are append-only: UPDATE and DELETE are rejected at the database level.
DOCUMENT_ANALYSIS_RECORDS_IMMUTABLE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_document_analysis_no_update "
    "BEFORE UPDATE ON document_analysis_records "
    "BEGIN SELECT RAISE(ABORT, 'document analysis records are immutable'); END"
)

DOCUMENT_ANALYSIS_RECORDS_NO_DELETE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_document_analysis_no_delete "
    "BEFORE DELETE ON document_analysis_records "
    "BEGIN SELECT RAISE(ABORT, 'document analysis records are immutable'); END"
)

_SELECT_COLUMNS = (
    "draft_id, analysis_id, trace_id, schema_version, tool_version, "
    "source_label, source_mode, representativeness, selection_method, "
    "imported_at, draft_revision, completion_status, confidence, "
    "status_json, summary_json, profile_json"
)

_ORDER_BY = "ORDER BY imported_at DESC, rowid DESC"


def _row_to_record(row: sqlite3.Row, *, include_profile: bool) -> dict[str, Any]:
    record: dict[str, Any] = {
        "draft_id": row["draft_id"],
        "analysis_id": row["analysis_id"],
        "trace_id": row["trace_id"],
        "schema_version": row["schema_version"],
        "tool_version": row["tool_version"],
        "source_label": row["source_label"],
        "source_mode": row["source_mode"],
        "representativeness": row["representativeness"],
        "selection_method": row["selection_method"],
        "imported_at": row["imported_at"],
        "draft_revision": row["draft_revision"],
        "completion_status": row["completion_status"],
        "confidence": row["confidence"],
        "completion": json.loads(row["status_json"]),
        "summary": json.loads(row["summary_json"]),
    }
    if include_profile:
        record["profile"] = json.loads(row["profile_json"])
    return record


def insert_analysis_record(
    connection: sqlite3.Connection,
    *,
    draft_id: str,
    analysis_id: str,
    trace_id: str,
    schema_version: str,
    tool_version: str,
    source_label: str,
    source_mode: str,
    representativeness: str,
    selection_method: str,
    imported_at: str,
    draft_revision: int,
    completion_status: str,
    confidence: str,
    status: dict[str, Any],
    summary: dict[str, Any],
    profile: dict[str, Any],
) -> None:
    """Append one immutable analysis record inside the caller's transaction."""

    connection.execute(
        """
        INSERT INTO document_analysis_records (
            draft_id, analysis_id, trace_id, schema_version, tool_version,
            source_label, source_mode, representativeness, selection_method,
            imported_at, draft_revision, completion_status, confidence,
            status_json, summary_json, profile_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            draft_id,
            analysis_id,
            trace_id,
            schema_version,
            tool_version,
            source_label,
            source_mode,
            representativeness,
            selection_method,
            imported_at,
            draft_revision,
            completion_status,
            confidence,
            json.dumps(status, ensure_ascii=False, separators=(",", ":")),
            json.dumps(summary, ensure_ascii=False, separators=(",", ":")),
            json.dumps(profile, ensure_ascii=False, separators=(",", ":")),
        ),
    )


def record_exists(
    connection: sqlite3.Connection, *, draft_id: str, analysis_id: str
) -> bool:
    row = connection.execute(
        "SELECT 1 FROM document_analysis_records WHERE draft_id = ? AND analysis_id = ?",
        (draft_id, analysis_id),
    ).fetchone()
    return row is not None


def list_analysis_records(
    connection: sqlite3.Connection, draft_id: str
) -> list[dict[str, Any]]:
    """List records for a draft, newest first (summary only, no full profile)."""

    rows = connection.execute(
        f"SELECT {_SELECT_COLUMNS} FROM document_analysis_records "
        f"WHERE draft_id = ? {_ORDER_BY}",
        (draft_id,),
    ).fetchall()
    return [_row_to_record(row, include_profile=False) for row in rows]


def get_analysis_record(
    connection: sqlite3.Connection, *, draft_id: str, analysis_id: str
) -> dict[str, Any] | None:
    row = connection.execute(
        f"SELECT {_SELECT_COLUMNS} FROM document_analysis_records "
        "WHERE draft_id = ? AND analysis_id = ?",
        (draft_id, analysis_id),
    ).fetchone()
    if row is None:
        return None
    return _row_to_record(row, include_profile=True)


def get_latest_analysis_record(
    connection: sqlite3.Connection, draft_id: str
) -> dict[str, Any] | None:
    row = connection.execute(
        f"SELECT {_SELECT_COLUMNS} FROM document_analysis_records "
        f"WHERE draft_id = ? {_ORDER_BY} LIMIT 1",
        (draft_id,),
    ).fetchone()
    if row is None:
        return None
    return _row_to_record(row, include_profile=True)
