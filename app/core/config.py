"""Application configuration loaded from environment variables (stdlib only).

Supported environment variables
-------------------------------
``RAG_PLANNER_DB_PATH``
    SQLite database file path. Default: ``data/rag_planner.sqlite3``.
    Relative paths are resolved against the project root (the directory that
    contains ``app/``), never against the current working directory. ``~`` is
    expanded. Empty/whitespace values are treated as unset.
``RAG_PLANNER_LOG_LEVEL``
    One of ``DEBUG``/``INFO``/``WARNING``/``ERROR``/``CRITICAL`` (case
    insensitive, ``WARN`` is accepted as ``WARNING``). Default: ``INFO``.
    Invalid or empty values fall back to ``INFO``.
``RAG_PLANNER_ENV``
    Free-form deployment label, normalized to lower case. Default:
    ``development``. Empty values fall back to ``development``.

Path resolution rules are deterministic so that tests and tooling can compute
the effective database path without consulting the process CWD.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

APP_NAME = "RAG Planner"
APP_VERSION = "0.1.0"
SCHEMA_VERSION = "1.0.0"
DB_SCHEMA_VERSION = "1.0.0"

ENV_DB_PATH = "RAG_PLANNER_DB_PATH"
ENV_LOG_LEVEL = "RAG_PLANNER_LOG_LEVEL"
ENV_ENV_NAME = "RAG_PLANNER_ENV"

DEFAULT_DB_RELATIVE_PATH = Path("data") / "rag_planner.sqlite3"
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_ENV = "development"

VALID_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"})
_LOG_LEVEL_ALIASES = {"WARN": "WARNING"}


def project_root() -> Path:
    """Return the absolute project root (parent of the ``app`` package)."""
    return Path(__file__).resolve().parents[2]


def normalize_log_level(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return DEFAULT_LOG_LEVEL
    level = raw.strip().upper()
    level = _LOG_LEVEL_ALIASES.get(level, level)
    if level not in VALID_LOG_LEVELS:
        return DEFAULT_LOG_LEVEL
    return level


def normalize_env_name(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return DEFAULT_ENV
    return raw.strip().lower()


def _resolve_db_path(raw: object, root: Path) -> Path:
    """Resolve a database path value against ``root``.

    * unset/empty -> ``root / "data/rag_planner.sqlite3"``
    * absolute -> used as-is (normalized, ``..`` collapsed)
    * relative -> ``root / value`` (never the current working directory)
    * ``~`` expanded with ``Path.expanduser``
    """
    root = Path(root).resolve()
    if not isinstance(raw, str) or not raw.strip():
        candidate = root / DEFAULT_DB_RELATIVE_PATH
    else:
        candidate = Path(raw.strip()).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
    return candidate.resolve()


@dataclass(frozen=True)
class Settings:
    """Immutable, validated application settings.

    Values are normalized in ``__post_init__`` so constructing ``Settings``
    directly behaves the same way as loading it from the environment.
    """

    db_path: Path
    log_level: str = DEFAULT_LOG_LEVEL
    env: str = DEFAULT_ENV
    project_root: Path = field(default_factory=project_root)

    def __post_init__(self) -> None:
        root = Path(self.project_root).resolve()
        object.__setattr__(self, "project_root", root)
        object.__setattr__(self, "db_path", _resolve_db_path(str(self.db_path), root))
        object.__setattr__(self, "log_level", normalize_log_level(self.log_level))
        object.__setattr__(self, "env", normalize_env_name(self.env))

    @property
    def app_version(self) -> str:
        return APP_VERSION

    @property
    def schema_version(self) -> str:
        return SCHEMA_VERSION


def load_settings(
    environ: Mapping[str, str] | None = None,
    *,
    root: Path | None = None,
) -> Settings:
    """Load settings from ``environ`` (defaults to ``os.environ``).

    ``root`` overrides the project root, which makes default-path resolution
    and relative-path rules directly testable with temporary directories.
    """
    source: Mapping[str, str] = os.environ if environ is None else environ
    resolved_root = project_root() if root is None else Path(root).resolve()
    return Settings(
        db_path=_resolve_db_path(source.get(ENV_DB_PATH), resolved_root),
        log_level=normalize_log_level(source.get(ENV_LOG_LEVEL)),
        env=normalize_env_name(source.get(ENV_ENV_NAME)),
        project_root=resolved_root,
    )


def get_settings() -> Settings:
    """Return freshly loaded settings from the current process environment."""
    return load_settings()
