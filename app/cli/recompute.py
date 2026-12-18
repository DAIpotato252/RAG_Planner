"""Fixed CLI entry point for deterministic report recomputation.

Usage::

    python -m app.cli.recompute --report-id <report_id> [--db-path <sqlite>]

The database path defaults to ``RAG_PLANNER_DB_PATH`` (same resolution as the
API, see :mod:`app.core.config`).  The command only uses the snapshots saved
with the report; it never falls back to the current catalog, price or rule
files, and never reads the wall clock while recomputing.

Output (stdout) is machine-readable JSON:

* success: the ``RecomputeComparison`` contract JSON (status ``matched`` or
  ``mismatched``); exit code ``0`` for matched and ``1`` for mismatched.
* failure: a JSON object ``{"error": {"code", "message", "report_id"}}`` on
  stderr (stdout stays empty); exit code ``2``.  Missing report, missing
  snapshots, invalid snapshots, an unavailable/unreadable database
  (``storage_error``) and storage I/O failures (``io_error``) are explicit
  errors, never silent success.

Exit codes: ``0`` matched, ``1`` mismatched, ``2`` recompute error/usage.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Sequence

from app.core.config import load_settings
from app.services.recompute import RecomputeError, comparison_to_json, recompute_report
from app.services.report_store import (
    ReportNotFoundError,
    ReportSnapshotMissingError,
    ReportStoreError,
)

__all__ = ["main", "build_parser"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.recompute",
        description=(
            "Recompute a persisted RAG Planner report from its saved snapshots "
            "and print the RecomputeComparison JSON."
        ),
    )
    parser.add_argument(
        "--report-id",
        required=True,
        help="Identifier of the persisted report to recompute.",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help=(
            "SQLite database path. Defaults to RAG_PLANNER_DB_PATH / the "
            "configured default database."
        ),
    )
    return parser


def _error_payload(code: str, message: str, report_id: Any) -> str:
    return json.dumps(
        {
            "error": {
                "code": code,
                "message": message,
                "report_id": report_id if isinstance(report_id, str) else None,
            }
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse already printed usage
        return int(exc.code) if isinstance(exc.code, int) else 2

    if not str(args.report_id).strip():
        print(
            _error_payload(
                "invalid_arguments", "report_id must not be empty.", args.report_id
            ),
            file=sys.stderr,
        )
        return 2
    if args.db_path is not None and not str(args.db_path).strip():
        print(
            _error_payload(
                "invalid_arguments", "db_path must not be empty.", args.report_id
            ),
            file=sys.stderr,
        )
        return 2

    if args.db_path is not None:
        db_path = Path(args.db_path).expanduser().resolve()
    else:
        db_path = load_settings().db_path

    try:
        comparison = recompute_report(db_path, args.report_id)
    except ReportNotFoundError:
        print(
            _error_payload(
                "report_not_found",
                "The report does not exist in the database.",
                args.report_id,
            ),
            file=sys.stderr,
        )
        return 2
    except ReportSnapshotMissingError as exc:
        print(
            _error_payload(
                "snapshot_missing",
                "Saved report snapshots are missing (" + ", ".join(exc.missing_kinds) + ").",
                args.report_id,
            ),
            file=sys.stderr,
        )
        return 2
    except ReportStoreError:
        print(
            _error_payload(
                "snapshot_invalid",
                "Saved report snapshots are incomplete or failed validation.",
                args.report_id,
            ),
            file=sys.stderr,
        )
        return 2
    except RecomputeError:
        print(
            _error_payload(
                "recompute_failed",
                "The report could not be recomputed from its saved snapshots.",
                args.report_id,
            ),
            file=sys.stderr,
        )
        return 2
    except sqlite3.Error:
        print(
            _error_payload(
                "storage_error",
                "The database could not be read.",
                args.report_id,
            ),
            file=sys.stderr,
        )
        return 2
    except OSError:
        print(
            _error_payload(
                "io_error",
                "The database or snapshot storage could not be accessed.",
                args.report_id,
            ),
            file=sys.stderr,
        )
        return 2

    print(comparison_to_json(comparison))
    return 0 if comparison.status == "matched" else 1


if __name__ == "__main__":
    sys.exit(main())
