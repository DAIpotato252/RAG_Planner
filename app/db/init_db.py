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

__all__ = ["COMPANY_PROFILES_DDL", "init_db", "main"]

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
