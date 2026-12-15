"""Pytest fixtures for the standard-case (T6) tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.cases.helpers import CaseTree, copy_case_tree


@pytest.fixture()
def case_tree(tmp_path: Path) -> CaseTree:
    """A throw-away copy of the full project data (cases/ + rules/)."""

    return CaseTree(copy_case_tree(tmp_path))
