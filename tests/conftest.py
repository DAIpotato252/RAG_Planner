"""Shared pytest fixtures for T1 platform tests.

Every test uses a temporary database path under pytest's ``tmp_path``; the
real ``data/`` directory is never touched by the suite.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings


@pytest.fixture
def tmp_db_path(tmp_path: Path) -> Path:
    """A nested temporary database path whose parent does not exist yet."""
    return tmp_path / "data" / "rag_planner_test.sqlite3"


@pytest.fixture
def tmp_settings(tmp_path: Path, tmp_db_path: Path) -> Settings:
    """Settings pointing at the temporary database and project root."""
    return Settings(
        db_path=tmp_db_path,
        log_level="INFO",
        env="test",
        project_root=tmp_path,
    )
