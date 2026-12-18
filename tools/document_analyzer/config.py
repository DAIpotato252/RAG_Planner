"""Configuration, strict config-file loading and path resolution.

All settings are bounded.  Paths supplied on the command line are resolved
against ``--workdir``; ``..`` segments are rejected outright, symlinked /
junctioned input roots and output files are refused, and the output may never
be written inside the scanned directory or over an input file.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import OutputError, SafetyError, UsageError
from .safety import is_link_or_junction

TOOL_VERSION = "0.1.0"
DEFAULT_SEED = 20261215
DEFAULT_CONFIG_VERSION = "1.0.0"
CONFIG_FILE_MAX_BYTES = 256 * 1024
MAX_SELECTED_FILES_LIMIT = 500

SEED_MAX = 2_147_483_647
MAX_COUNT = 10**12
MAX_FILE_SIZE_LIMIT = 10**15

STRATEGIES = ("full", "stratified")
REPRESENTATIVENESS_VALUES = (
    "covers_main_types",
    "partial_types",
    "temporary_sample",
    "unknown",
)
CHUNK_STRATEGIES = ("fixed_chars", "paragraph", "recursive_chars", "structure_aware")

VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,127}$")
SOURCE_LABEL_RE = re.compile(r'^[^\s/\\:*?"<>|][^/\\:*?"<>|\r\n\t]{0,63}$')
_SECRET_LIKE_RE = re.compile(
    r"(?i)(api[_ -]?key|secret|password|passwd|token|sk-[a-z0-9]{8,}|bearer)"
)

#: Defaults for every configurable setting (CLI flags override config files).
SETTING_DEFAULTS: dict[str, Any] = {
    "seed": DEFAULT_SEED,
    "strategy": "stratified",
    "source_label": "selected_documents",
    "representativeness": None,
    "config_version": DEFAULT_CONFIG_VERSION,
    "max_scan_entries": 10_000,
    "max_selected_files": 100,
    "max_file_size_bytes": 50 * 1024 * 1024,
    "max_total_bytes": 500 * 1024 * 1024,
    "max_depth": 8,
    "parse_timeout_seconds": 30.0,
    "ooxml_max_uncompressed_bytes": 200 * 1024 * 1024,
    "ooxml_max_compression_ratio": 100.0,
    "ooxml_max_entries": 10_000,
    "page_sample_threshold": 20,
    "max_page_samples": 12,
    "chunk_strategy": "fixed_chars",
    "chunk_target_chars": 800,
    "chunk_overlap_chars": 100,
    "full_file_count": None,
    "full_total_bytes": None,
    "full_pages_min": None,
    "full_pages_max": None,
    "created_at": None,
}

#: Setting name -> loose JSON kind accepted in a config file.
SETTING_KINDS: dict[str, str] = {
    "seed": "int",
    "strategy": "str",
    "source_label": "str",
    "representativeness": "str?",
    "config_version": "str",
    "max_scan_entries": "int",
    "max_selected_files": "int",
    "max_file_size_bytes": "int",
    "max_total_bytes": "int",
    "max_depth": "int",
    "parse_timeout_seconds": "number",
    "ooxml_max_uncompressed_bytes": "int",
    "ooxml_max_compression_ratio": "number",
    "ooxml_max_entries": "int",
    "page_sample_threshold": "int",
    "max_page_samples": "int",
    "chunk_strategy": "str",
    "chunk_target_chars": "int",
    "chunk_overlap_chars": "int",
    "full_file_count": "int?",
    "full_total_bytes": "int?",
    "full_pages_min": "int?",
    "full_pages_max": "int?",
    "created_at": "str?",
}


@dataclass(frozen=True)
class AnalyzerConfig:
    """Fully resolved, validated configuration for one analysis run."""

    workdir: Path
    output: Path
    inputs: tuple[Path, ...] = ()
    directory: Path | None = None
    source_mode: str = "files"
    seed: int = DEFAULT_SEED
    strategy: str = "stratified"
    source_label: str = "selected_documents"
    representativeness: str | None = None
    config_version: str = DEFAULT_CONFIG_VERSION
    max_scan_entries: int = 10_000
    max_selected_files: int = 100
    max_file_size_bytes: int = 50 * 1024 * 1024
    max_total_bytes: int = 500 * 1024 * 1024
    max_depth: int = 8
    parse_timeout_seconds: float = 30.0
    ooxml_max_uncompressed_bytes: int = 200 * 1024 * 1024
    ooxml_max_compression_ratio: float = 100.0
    ooxml_max_entries: int = 10_000
    page_sample_threshold: int = 20
    max_page_samples: int = 12
    chunk_strategy: str = "fixed_chars"
    chunk_target_chars: int = 800
    chunk_overlap_chars: int = 100
    full_file_count: int | None = None
    full_total_bytes: int | None = None
    full_pages_min: int | None = None
    full_pages_max: int | None = None
    created_at: str | None = None

    @property
    def include_subdirectories(self) -> bool:
        return self.source_mode == "directory" and self.max_depth >= 1

    @property
    def resolved_representativeness(self) -> str:
        if self.representativeness is not None:
            return self.representativeness
        if self.source_mode == "directory":
            return "partial_types"
        return "temporary_sample"


def _reject_constant(token: str) -> Any:
    raise ValueError("non-finite number")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _matches_kind(value: Any, kind: str) -> bool:
    if kind.endswith("?"):
        if value is None:
            return True
        kind = kind[:-1]
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "str":
        return isinstance(value, str)
    return False


def load_config_file(path: Path) -> dict[str, Any]:
    """Read a strict JSON config file (unknown keys and bad types rejected)."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(CONFIG_FILE_MAX_BYTES + 1)
    except OSError:
        raise UsageError(
            "config_not_readable",
            "The configuration file could not be read.",
            {"argument": "--config"},
        ) from None
    if len(raw) > CONFIG_FILE_MAX_BYTES:
        raise UsageError(
            "config_too_large",
            "The configuration file exceeds the supported size limit.",
            {"argument": "--config"},
        )
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_constant,
            object_pairs_hook=_no_duplicate_keys,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise UsageError(
            "invalid_config",
            "The configuration file must contain a strict JSON object.",
            {"argument": "--config"},
        ) from None
    if not isinstance(payload, dict):
        raise UsageError(
            "invalid_config",
            "The configuration file must contain a strict JSON object.",
            {"argument": "--config"},
        )
    for key, value in payload.items():
        if key not in SETTING_KINDS:
            raise UsageError(
                "unknown_config_setting",
                "The configuration file contains an unsupported setting.",
                {"setting": str(key)[:64]},
            )
        if not _matches_kind(value, SETTING_KINDS[key]):
            raise UsageError(
                "invalid_config_type",
                "A configuration setting has the wrong type.",
                {"setting": key},
            )
    return payload


def validate_source_label(value: str) -> str:
    if (
        not isinstance(value, str)
        or not SOURCE_LABEL_RE.match(value)
        or ".." in value
        or not value.strip(". ")
        or _SECRET_LIKE_RE.search(value)
    ):
        raise UsageError(
            "invalid_source_label",
            "source_label must be a short, path-free, non-secret label.",
            {"setting": "source_label"},
        )
    return value


def normalize_created_at(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise UsageError(
            "invalid_created_at",
            "created_at must be an ISO8601 datetime with an explicit timezone offset.",
            {"setting": "created_at"},
        ) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise UsageError(
            "invalid_created_at",
            "created_at must be an ISO8601 datetime with an explicit timezone offset.",
            {"setting": "created_at"},
        )
    utc = parsed.astimezone(timezone.utc).replace(microsecond=0)
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _int_in(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def validate_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Range-check every setting; return a normalized copy."""
    s = dict(settings)
    for key, default in SETTING_DEFAULTS.items():
        s.setdefault(key, default)
    for key in SETTING_DEFAULTS:
        if key not in s:
            s[key] = SETTING_DEFAULTS[key]
        value = s[key]
        kind = SETTING_KINDS[key]
        if not _matches_kind(value, kind):
            raise UsageError(
                "invalid_setting",
                "A configuration setting has the wrong type.",
                {"setting": key},
            )

    def fail(setting: str, code: str = "invalid_setting") -> None:
        raise UsageError(code, "A configuration setting is outside the allowed bounds.", {"setting": setting})

    if not _int_in(s["seed"], 0, SEED_MAX):
        fail("seed")
    if s["strategy"] not in STRATEGIES:
        fail("strategy")
    validate_source_label(s["source_label"])
    if s["representativeness"] is not None and s["representativeness"] not in REPRESENTATIVENESS_VALUES:
        fail("representativeness")
    if not isinstance(s["config_version"], str) or not VERSION_RE.match(s["config_version"]):
        fail("config_version")
    if not _int_in(s["max_scan_entries"], 1, 10_000_000):
        fail("max_scan_entries")
    if not _int_in(s["max_selected_files"], 1, MAX_SELECTED_FILES_LIMIT):
        fail("max_selected_files")
    if not _int_in(s["max_file_size_bytes"], 1, MAX_FILE_SIZE_LIMIT):
        fail("max_file_size_bytes")
    if not _int_in(s["max_total_bytes"], 1, MAX_FILE_SIZE_LIMIT):
        fail("max_total_bytes")
    if not _int_in(s["max_depth"], 0, 64):
        fail("max_depth")
    if not isinstance(s["parse_timeout_seconds"], (int, float)) or isinstance(s["parse_timeout_seconds"], bool):
        fail("parse_timeout_seconds")
    s["parse_timeout_seconds"] = float(s["parse_timeout_seconds"])
    if not (0.0 <= s["parse_timeout_seconds"] <= 3600.0):
        fail("parse_timeout_seconds")
    if not _int_in(s["ooxml_max_uncompressed_bytes"], 1, 2_000_000_000):
        fail("ooxml_max_uncompressed_bytes")
    if not isinstance(s["ooxml_max_compression_ratio"], (int, float)) or isinstance(
        s["ooxml_max_compression_ratio"], bool
    ):
        fail("ooxml_max_compression_ratio")
    s["ooxml_max_compression_ratio"] = float(s["ooxml_max_compression_ratio"])
    if not (1.0 <= s["ooxml_max_compression_ratio"] <= 10_000.0):
        fail("ooxml_max_compression_ratio")
    if not _int_in(s["ooxml_max_entries"], 1, 100_000):
        fail("ooxml_max_entries")
    if not _int_in(s["page_sample_threshold"], 1, 50):
        fail("page_sample_threshold")
    if not _int_in(s["max_page_samples"], 1, 50):
        fail("max_page_samples")
    if s["chunk_strategy"] not in CHUNK_STRATEGIES:
        fail("chunk_strategy")
    if not _int_in(s["chunk_target_chars"], 1, 1_000_000):
        fail("chunk_target_chars")
    if not _int_in(s["chunk_overlap_chars"], 0, 999_999):
        fail("chunk_overlap_chars")
    if s["chunk_overlap_chars"] >= s["chunk_target_chars"]:
        fail("chunk_overlap_chars", "invalid_chunk_parameters")
    for key in ("full_file_count", "full_total_bytes", "full_pages_min", "full_pages_max"):
        if s[key] is not None and not _int_in(s[key], 0, MAX_COUNT):
            fail(key)
    if (s["full_pages_min"] is None) != (s["full_pages_max"] is None):
        raise UsageError(
            "full_pages_range_incomplete",
            "full_pages_min and full_pages_max must be provided together.",
            {"setting": "full_pages_min/full_pages_max"},
        )
    if (
        s["full_pages_min"] is not None
        and s["full_pages_max"] is not None
        and s["full_pages_min"] > s["full_pages_max"]
    ):
        fail("full_pages_min", "full_pages_range_invalid")
    s["created_at"] = normalize_created_at(s["created_at"])
    return s


def _resolve_workdir(raw: str | None) -> Path:
    base = Path(raw) if raw else Path.cwd()
    try:
        absolute = os.path.abspath(str(base))
    except OSError:
        raise UsageError("invalid_workdir", "The working directory could not be resolved.") from None
    if not os.path.isdir(absolute):
        raise UsageError("workdir_not_found", "The working directory does not exist or is not a directory.")
    return Path(os.path.realpath(absolute))


def _user_path(workdir: Path, raw: str, argument: str) -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise UsageError("invalid_path", "A path argument is empty or contains invalid characters.", {"argument": argument})
    candidate = Path(raw)
    if any(part == ".." for part in candidate.parts):
        raise UsageError(
            "path_traversal_rejected",
            "Path arguments must not contain parent-directory ('..') segments.",
            {"argument": argument},
        )
    if candidate.is_absolute():
        absolute = os.path.abspath(str(candidate))
    else:
        absolute = os.path.abspath(str(workdir / candidate))
    return Path(absolute)


def _same_or_inside(child: Path, parent: Path) -> bool:
    child_n = os.path.normcase(os.path.normpath(str(child)))
    parent_n = os.path.normcase(os.path.normpath(str(parent)))
    if child_n == parent_n:
        return True
    prefix = parent_n if parent_n.endswith(os.sep) else parent_n + os.sep
    return child_n.startswith(prefix)


def _file_identity(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def resolve_config(
    settings: dict[str, Any],
    *,
    workdir_raw: str | None,
    input_raws: list[str] | None,
    directory_raw: str | None,
    output_raw: str,
    config_raw: str | None,
) -> AnalyzerConfig:
    """Validate paths and build the immutable :class:`AnalyzerConfig`."""
    workdir = _resolve_workdir(workdir_raw)

    if config_raw is not None:
        config_path = _user_path(workdir, config_raw, "--config")
        file_settings = load_config_file(config_path)
        merged = dict(SETTING_DEFAULTS)
        merged.update(file_settings)
        # Explicit CLI values (already merged by the caller) win over the file.
        explicit = {k: v for k, v in settings.items() if v is not None or k in ("representativeness", "created_at")}
        merged.update(explicit)
        settings = merged
    validated = validate_settings(settings)

    inputs_raw = list(input_raws or [])
    if bool(inputs_raw) == bool(directory_raw):
        raise UsageError(
            "invalid_input_mode",
            "Provide either --input (one or more files) or --directory (exactly one directory).",
        )

    output = _user_path(workdir, output_raw, "--output")
    if os.path.lexists(str(output)) and is_link_or_junction(output):
        raise SafetyError("output_symlink_rejected", "The output path must not be a symlink or junction.")
    if os.path.isdir(output):
        raise OutputError("output_is_directory", "The output path refers to a directory.")
    output_real = Path(os.path.realpath(str(output)))

    directory: Path | None = None
    inputs: list[Path] = []
    if directory_raw is not None:
        raw_dir = _user_path(workdir, directory_raw, "--directory")
        if is_link_or_junction(raw_dir):
            raise SafetyError(
                "symlink_directory_rejected",
                "The selected directory must not be a symlink, junction or mount reparse point.",
            )
        if not os.path.exists(raw_dir):
            raise UsageError("directory_not_found", "The selected directory does not exist.")
        if not os.path.isdir(raw_dir):
            raise UsageError("directory_not_directory", "The selected --directory path is not a directory.")
        directory = Path(os.path.realpath(str(raw_dir)))
        if _same_or_inside(output_real, directory):
            raise SafetyError(
                "output_inside_input_directory",
                "The output file must not be written inside the scanned directory.",
            )
        source_mode = "directory"
    else:
        seen: set[str] = set()
        for raw in inputs_raw:
            path = _user_path(workdir, raw, "--input")
            if is_link_or_junction(path):
                raise SafetyError(
                    "symlink_input_rejected",
                    "Input files must not be symlinks or junctions.",
                )
            if not os.path.exists(path):
                raise UsageError("input_not_found", "An input file does not exist.", {"argument": "--input"})
            if not os.path.isfile(path):
                raise UsageError("input_not_file", "An input path is not a regular file.", {"argument": "--input"})
            real = Path(os.path.realpath(str(path)))
            identity = _file_identity(real)
            if identity in seen:
                continue
            seen.add(identity)
            inputs.append(real)
            if _file_identity(output_real) == identity:
                raise SafetyError(
                    "output_overlaps_input_file",
                    "The output file must not overwrite an input file.",
                )
        if len(inputs) > validated["max_scan_entries"]:
            raise UsageError(
                "too_many_input_files",
                "The number of input files exceeds max_scan_entries.",
                {"setting": "max_scan_entries"},
            )
        source_mode = "files"

    return AnalyzerConfig(
        workdir=workdir,
        output=output,
        inputs=tuple(inputs),
        directory=directory,
        source_mode=source_mode,
        seed=validated["seed"],
        strategy=validated["strategy"],
        source_label=validated["source_label"],
        representativeness=validated["representativeness"],
        config_version=validated["config_version"],
        max_scan_entries=validated["max_scan_entries"],
        max_selected_files=validated["max_selected_files"],
        max_file_size_bytes=validated["max_file_size_bytes"],
        max_total_bytes=validated["max_total_bytes"],
        max_depth=validated["max_depth"],
        parse_timeout_seconds=validated["parse_timeout_seconds"],
        ooxml_max_uncompressed_bytes=validated["ooxml_max_uncompressed_bytes"],
        ooxml_max_compression_ratio=validated["ooxml_max_compression_ratio"],
        ooxml_max_entries=validated["ooxml_max_entries"],
        page_sample_threshold=validated["page_sample_threshold"],
        max_page_samples=validated["max_page_samples"],
        chunk_strategy=validated["chunk_strategy"],
        chunk_target_chars=validated["chunk_target_chars"],
        chunk_overlap_chars=validated["chunk_overlap_chars"],
        full_file_count=validated["full_file_count"],
        full_total_bytes=validated["full_total_bytes"],
        full_pages_min=validated["full_pages_min"],
        full_pages_max=validated["full_pages_max"],
        created_at=validated["created_at"],
    )
