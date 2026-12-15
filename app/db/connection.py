"""SQLite connection helpers (standard library ``sqlite3`` only).

All SQL executed by the application MUST use ``?`` placeholders with bound
parameters; never interpolate user values into SQL text.

Parent directories are created by :mod:`app.db.init_db`, not here, so a
misconfigured path fails loudly instead of silently creating directories.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

__all__ = ["connect", "open_connection"]


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a SQLite connection with the project's standard settings."""
    connection = sqlite3.connect(str(Path(db_path)), timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def open_connection(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Context manager: commit on success, roll back on error, always close."""
    connection = connect(db_path)
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()
