#!/usr/bin/env python3
"""Command-line entry point for the stage-5 local document analyzer.

Pure standard library, offline by construction (no networking module is
imported anywhere in the analyzer package). Reads source documents only;
never writes into the source directory or next to input files. Writes one
DocumentProfile JSON file to ``--output`` and prints a small machine-readable
summary on stdout.

Exit codes:
    0  success
    1  unexpected internal error
    2  invalid arguments, configuration, or rejected unsafe path
    3  output could not be written
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from tools.document_analyzer.config import TOOL_VERSION, resolve_config  # noqa: E402
from tools.document_analyzer.errors import OutputError, SafetyError, UsageError  # noqa: E402
from tools.document_analyzer.profile_builder import analyze  # noqa: E402
from tools.document_analyzer.safety import is_link_or_junction  # noqa: E402

_INT_SETTINGS = (
    "seed",
    "max_scan_entries",
    "max_selected_files",
    "max_file_size_bytes",
    "max_total_bytes",
    "max_depth",
    "ooxml_max_uncompressed_bytes",
    "ooxml_max_entries",
    "page_sample_threshold",
    "max_page_samples",
    "chunk_target_chars",
    "chunk_overlap_chars",
    "full_file_count",
    "full_total_bytes",
    "full_pages_min",
    "full_pages_max",
)
_FLOAT_SETTINGS = ("parse_timeout_seconds", "ooxml_max_compression_ratio")
_STR_SETTINGS = (
    "strategy",
    "source_label",
    "representativeness",
    "config_version",
    "chunk_strategy",
    "created_at",
)
SETTING_KEYS = _INT_SETTINGS + _FLOAT_SETTINGS + _STR_SETTINGS


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(
            "invalid_arguments",
            "Command line arguments are invalid.",
            {"detail": str(message)[:300]},
        )


def _flag(setting: str) -> str:
    return "--" + setting.replace("_", "-")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="analyze_documents.py",
        description=(
            "Offline local document analyzer: read-only discovery, reproducible stratified "
            "sampling, format/content detection, fixed trial chunking, extrapolation and "
            "a DocumentProfile JSON output."
        ),
    )
    parser.add_argument("--version", action="version", version=f"document-analyzer {TOOL_VERSION}")
    parser.add_argument("--input", action="append", default=None, metavar="FILE", help="Input file (repeatable); mutually exclusive with --directory.")
    parser.add_argument("--directory", default=None, metavar="DIR", help="Single directory to scan (one level with --max-depth 0, recursive otherwise).")
    parser.add_argument("--output", required=True, metavar="FILE", help="DocumentProfile JSON output file (must be outside the scanned directory).")
    parser.add_argument("--workdir", default=None, metavar="DIR", help="Base directory for relative path arguments (default: current directory).")
    parser.add_argument("--config", default=None, metavar="FILE", help="JSON configuration snapshot to load; explicit CLI flags override it.")
    for key in _INT_SETTINGS:
        parser.add_argument(_flag(key), dest="setting_" + key, type=int, default=None, metavar="N")
    for key in _FLOAT_SETTINGS:
        parser.add_argument(_flag(key), dest="setting_" + key, type=float, default=None, metavar="X")
    for key in _STR_SETTINGS:
        parser.add_argument(_flag(key), dest="setting_" + key, type=str, default=None, metavar="TEXT")
    return parser


def parse_args(argv: list[str] | None) -> tuple[argparse.Namespace, dict[str, Any]]:
    parser = build_parser()
    namespace = parser.parse_args(argv)
    settings: dict[str, Any] = {}
    for key in SETTING_KEYS:
        value = getattr(namespace, "setting_" + key, None)
        if value is not None:
            settings[key] = value
    return namespace, settings


def write_profile(path: Path, profile: dict[str, Any]) -> None:
    """Atomically write the profile JSON; never follow a replaced output link."""
    try:
        if os.path.lexists(str(path)) and is_link_or_junction(path):
            raise OutputError("output_symlink_rejected", "The output path must not be a symlink or junction.")
        parent = path.parent
        os.makedirs(str(parent), exist_ok=True)
        if is_link_or_junction(parent):
            raise OutputError("output_parent_symlink_rejected", "The output directory must not be a symlink or junction.")
        payload = (
            json.dumps(profile, ensure_ascii=False, indent=2, allow_nan=False, sort_keys=False)
            + "\n"
        )
        fd, tmp_name = tempfile.mkstemp(prefix=".document_profile_", suffix=".tmp", dir=str(parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if os.path.lexists(str(path)) and is_link_or_junction(path):
                raise OutputError("output_symlink_rejected", "The output path must not be a symlink or junction.")
            os.replace(tmp_name, str(path))
        except BaseException:
            try:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OutputError:
        raise
    except OSError:
        raise OutputError("output_write_failed", "The DocumentProfile output could not be written.") from None


def _error_payload(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    return {"ok": False, "error": error}


def main(argv: list[str] | None = None) -> int:
    try:
        namespace, settings = parse_args(argv)
        cfg = resolve_config(
            settings,
            workdir_raw=namespace.workdir,
            input_raws=namespace.input,
            directory_raw=namespace.directory,
            output_raw=namespace.output,
            config_raw=namespace.config,
        )
        profile, summary = analyze(cfg)
        write_profile(cfg.output, profile)
    except (UsageError, SafetyError) as exc:
        print(json.dumps(_error_payload(exc.code, exc.message, exc.details), ensure_ascii=False), file=sys.stderr)
        return 2
    except OutputError as exc:
        print(json.dumps(_error_payload(exc.code, exc.message, exc.details), ensure_ascii=False), file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print(json.dumps(_error_payload("interrupted", "The analysis was interrupted."), ensure_ascii=False), file=sys.stderr)
        return 130
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - last-resort machine-readable failure
        print(
            json.dumps(
                _error_payload(
                    "internal_error",
                    "The analysis failed with an unexpected internal error.",
                    {"type": type(exc).__name__},
                ),
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
