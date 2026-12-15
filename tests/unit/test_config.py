"""Tests for app.core.config path and value normalization."""

from __future__ import annotations

from pathlib import Path

from app.core.config import (
    APP_VERSION,
    DEFAULT_DB_RELATIVE_PATH,
    DEFAULT_ENV,
    DEFAULT_LOG_LEVEL,
    ENV_DB_PATH,
    ENV_ENV_NAME,
    ENV_LOG_LEVEL,
    SCHEMA_VERSION,
    Settings,
    load_settings,
    normalize_env_name,
    normalize_log_level,
    project_root,
)


def test_defaults_without_environment(tmp_path: Path) -> None:
    settings = load_settings({}, root=tmp_path)
    assert settings.db_path == (tmp_path / DEFAULT_DB_RELATIVE_PATH).resolve()
    assert settings.log_level == DEFAULT_LOG_LEVEL
    assert settings.env == DEFAULT_ENV
    assert settings.project_root == tmp_path.resolve()
    assert settings.app_version == APP_VERSION == "0.1.0"
    assert settings.schema_version == SCHEMA_VERSION == "1.0.0"


def test_default_root_is_project_root() -> None:
    root = project_root()
    assert (root / "app").is_dir()
    settings = load_settings({})
    assert settings.project_root == root.resolve()
    assert settings.db_path == (root / DEFAULT_DB_RELATIVE_PATH).resolve()


def test_relative_db_path_resolves_against_root_not_cwd(
    tmp_path: Path, monkeypatch
) -> None:
    other_cwd = tmp_path / "somewhere_else"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)
    root = tmp_path / "project"
    root.mkdir()

    settings = load_settings({ENV_DB_PATH: "var/test.sqlite3"}, root=root)

    assert settings.db_path == (root / "var" / "test.sqlite3").resolve()
    assert settings.db_path != (other_cwd / "var" / "test.sqlite3").resolve()


def test_absolute_db_path_is_used_as_is(tmp_path: Path) -> None:
    absolute = tmp_path / "elsewhere" / "custom.sqlite3"
    settings = load_settings({ENV_DB_PATH: str(absolute)}, root=tmp_path / "root")
    assert settings.db_path == absolute.resolve()


def test_db_path_with_dot_dot_is_normalized(tmp_path: Path) -> None:
    settings = load_settings(
        {ENV_DB_PATH: "data/../db/./plan.sqlite3"}, root=tmp_path
    )
    assert settings.db_path == (tmp_path / "db" / "plan.sqlite3").resolve()


def test_db_path_supports_home_expansion(tmp_path: Path) -> None:
    settings = load_settings(
        {ENV_DB_PATH: "~/rag_planner_config_test.sqlite3"}, root=tmp_path
    )
    assert settings.db_path == (Path.home() / "rag_planner_config_test.sqlite3").resolve()


def test_empty_or_whitespace_db_path_falls_back_to_default(tmp_path: Path) -> None:
    for raw in ("", "   "):
        settings = load_settings({ENV_DB_PATH: raw}, root=tmp_path)
        assert settings.db_path == (tmp_path / DEFAULT_DB_RELATIVE_PATH).resolve()


def test_log_level_normalization() -> None:
    assert normalize_log_level("debug") == "DEBUG"
    assert normalize_log_level("  warning ") == "WARNING"
    assert normalize_log_level("WARN") == "WARNING"
    assert normalize_log_level("verbose") == DEFAULT_LOG_LEVEL
    assert normalize_log_level("") == DEFAULT_LOG_LEVEL
    assert normalize_log_level(None) == DEFAULT_LOG_LEVEL


def test_env_name_normalization() -> None:
    assert normalize_env_name(" Production ") == "production"
    assert normalize_env_name("") == DEFAULT_ENV
    assert normalize_env_name(None) == DEFAULT_ENV


def test_load_settings_reads_all_three_environment_variables(tmp_path: Path) -> None:
    settings = load_settings(
        {
            ENV_DB_PATH: "custom/db.sqlite3",
            ENV_LOG_LEVEL: "debug",
            ENV_ENV_NAME: "Staging",
        },
        root=tmp_path,
    )
    assert settings.db_path == (tmp_path / "custom" / "db.sqlite3").resolve()
    assert settings.log_level == "DEBUG"
    assert settings.env == "staging"


def test_settings_constructor_normalizes_values(tmp_path: Path) -> None:
    settings = Settings(
        db_path=Path("nested") / "x.sqlite3",  # type: ignore[arg-type]
        log_level="warn",
        env=" QA ",
        project_root=tmp_path,
    )
    assert settings.db_path == (tmp_path / "nested" / "x.sqlite3").resolve()
    assert settings.log_level == "WARNING"
    assert settings.env == "qa"
