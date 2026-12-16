"""Independent stage-5 acceptance and security regression tests (T5).

These tests exercise the real CLI against a freshly built corpus in a temporary
directory and cover the acceptance contract:

* CLI output is a DocumentProfile that validates against the JSON Schema and
  the runtime Pydantic model, and can be reloaded after serialization;
* source files are never modified (content and mtime unchanged);
* the analyzer makes zero network calls and imports only the standard library;
* sampling is reproducible and the seed influences stratified selection;
* failures (encrypted, corrupt, permission denied, disappearing, unknown) are
  classified explicitly and never counted as zero-content files;
* oversize files, directory/symlink/junction escapes, path traversal and
  hostile HTML/OOXML payloads are handled safely;
* HTML/OOXML content is never executed and external resources are not fetched;
* hostile/tampered DocumentProfile JSON is rejected without echoing values.
"""

from __future__ import annotations

import ast
import builtins
import copy
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.document_profile_validation import (  # noqa: E402
    DocumentProfileValidationError,
    parse_document_profile_json,
    serialize_document_profile,
    validate_document_profile,
)
from tests.fixtures.stage5.corpus import (  # noqa: E402
    OUTSIDE_SENTINELS,
    build_malicious_corpus,
    build_real_corpus,
    snapshot_tree,
)
from tools.analyze_documents import main  # noqa: E402
from tools.document_analyzer import extract as extract_module  # noqa: E402
from tools.document_analyzer.config import resolve_config  # noqa: E402
from tools.document_analyzer.profile_builder import analyze  # noqa: E402

CLI = ROOT / "tools" / "analyze_documents.py"
SCHEMA = json.loads(
    (ROOT / "contracts" / "document_profile.schema.json").read_text(encoding="utf-8")
)

NETWORK_MODULES = {
    "socket",
    "ssl",
    "http",
    "urllib",
    "ftplib",
    "poplib",
    "imaplib",
    "smtplib",
    "telnetlib",
    "xmlrpc",
    "requests",
    "httpx",
    "aiohttp",
    "webbrowser",
}

_FULL_SCALE_ARGS = [
    "--full-file-count",
    "500",
    "--full-total-bytes",
    "5000000",
    "--full-pages-min",
    "1000",
    "--full-pages-max",
    "2000",
    "--created-at",
    "2026-12-15T00:00:00Z",
]


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _run_cli(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(cwd or ROOT),
        capture_output=True,
        env=_env(),
    )


def _assert_contract(profile_bytes: bytes) -> dict[str, Any]:
    payload = json.loads(profile_bytes.decode("utf-8"))
    Draft202012Validator.check_schema(SCHEMA)
    validator = Draft202012Validator(SCHEMA)
    errors = sorted(validator.iter_errors(payload), key=lambda error: list(error.path))
    assert errors == [], [f"{list(e.path)}: {e.message}" for e in errors]
    model = parse_document_profile_json(profile_bytes)
    assert model is not None
    return payload


def _params(profile: dict[str, Any]) -> dict[str, float]:
    return {entry["name"]: float(entry["value"]) for entry in profile["extrapolation"]["parameters"]}


def _records(profile: dict[str, Any]) -> list[dict[str, Any]]:
    return profile["files"]


def _record_with_size(profile: dict[str, Any], size: int) -> dict[str, Any]:
    matches = [record for record in _records(profile) if record["size_bytes"] == size]
    assert len(matches) == 1, matches
    return matches[0]


@pytest.fixture(scope="module")
def real_run(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    workdir = tmp_path_factory.mktemp("stage5_real")
    manifest = build_real_corpus(workdir)
    before = {
        "corpus": snapshot_tree(manifest["corpus"]),
        "outside": snapshot_tree(manifest["outside"]),
    }
    output = workdir / "out" / "profile.json"
    args = [
        "--directory",
        "corpus",
        "--output",
        "out/profile.json",
        "--workdir",
        str(workdir),
        "--seed",
        "7",
        "--strategy",
        "full",
        "--max-selected-files",
        "100",
        "--source-label",
        "验收样本 v1",
        *_FULL_SCALE_ARGS,
    ]
    completed = _run_cli(args)
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    raw = output.read_bytes()
    after = {
        "corpus": snapshot_tree(manifest["corpus"]),
        "outside": snapshot_tree(manifest["outside"]),
    }
    return {
        "workdir": workdir,
        "manifest": manifest,
        "output": output,
        "raw": raw,
        "args": args,
        "stdout": completed.stdout.decode("utf-8"),
        "stderr": completed.stderr.decode("utf-8"),
        "before": before,
        "after": after,
    }


@pytest.fixture(scope="module")
def malicious_run(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    workdir = tmp_path_factory.mktemp("stage5_malicious")
    manifest = build_malicious_corpus(workdir)
    before = snapshot_tree(manifest["root"])
    output = workdir / "out" / "malicious_profile.json"
    completed = _run_cli(
        [
            "--directory",
            str(manifest["root"]),
            "--output",
            str(output),
            "--seed",
            "3",
            "--strategy",
            "full",
            "--max-selected-files",
            "100",
            "--source-label",
            "hostile_sample",
            "--created-at",
            "2026-12-15T00:00:00Z",
        ]
    )
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    raw = output.read_bytes()
    after = snapshot_tree(manifest["root"])
    return {
        "workdir": workdir,
        "manifest": manifest,
        "output": output,
        "raw": raw,
        "stdout": completed.stdout.decode("utf-8"),
        "before": before,
        "after": after,
    }


# ---------------------------------------------------------------------------
# Static guarantees: standard library only, no networking modules.
# ---------------------------------------------------------------------------


def test_analyzer_imports_only_stdlib_and_no_network_modules() -> None:
    files = [CLI, *sorted((ROOT / "tools" / "document_analyzer").glob("*.py"))]
    assert len(files) > 1
    for path in files:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    continue
                imported = [(node.module or "").split(".")[0]]
            else:
                continue
            for name in imported:
                assert name not in NETWORK_MODULES, f"{path.name} imports {name}"
                if name != "tools":
                    assert name in sys.stdlib_module_names, f"{path.name} imports {name}"
            for alias in getattr(node, "names", []):
                assert alias.name not in ("urlopen", "create_connection"), (path.name, alias.name)
        assert "__import__(" not in source, f"{path.name} uses dynamic import"


def test_in_process_analysis_makes_zero_network_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    corpus = tmp_path / "corpus"
    (corpus / "nested").mkdir(parents=True)
    (corpus / "a.txt").write_text("中文内容 with English words", encoding="utf-8")
    (corpus / "nested" / "b.md").write_text("# Title\n\nBody text.\n", encoding="utf-8")
    attempts: list[Any] = []

    class _GuardedSocket(socket.socket):
        def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: D401
            attempts.append(("socket", args, kwargs))
            raise AssertionError("network socket creation attempted")

    def _deny(*args: Any, **kwargs: Any) -> Any:
        attempts.append(args)
        raise AssertionError("network call attempted")

    with monkeypatch.context() as patch:
        patch.setattr(socket, "socket", _GuardedSocket)
        patch.setattr(socket, "create_connection", _deny)
        patch.setattr(socket, "getaddrinfo", _deny)
        rc = main(
            [
                "--directory",
                "corpus",
                "--output",
                "out/profile.json",
                "--workdir",
                str(tmp_path),
                "--seed",
                "5",
                "--created-at",
                "2026-12-15T00:00:00Z",
            ]
        )
    captured = capsys.readouterr()
    assert rc == 0, captured.err
    assert attempts == []
    summary = json.loads(captured.out)
    assert summary["ok"] is True
    profile_bytes = (tmp_path / "out" / "profile.json").read_bytes()
    profile = _assert_contract(profile_bytes)
    assert profile["envelope"]["config_snapshot"]["offline"] is True
    assert profile["envelope"]["config_snapshot"]["external_calls_enabled"] is False
    assert profile["counts"] == {
        "discovered": 2,
        "selected": 2,
        "succeeded": 2,
        "failed": 0,
        "skipped": 0,
    }


# ---------------------------------------------------------------------------
# DocumentProfile contract, reload and contract-level hostile input.
# ---------------------------------------------------------------------------


def test_cli_output_validates_against_schema_and_runtime_model(real_run: dict[str, Any]) -> None:
    raw = real_run["raw"]
    profile = _assert_contract(raw)
    assert profile["envelope"]["schema_version"] == "1.0.0"
    assert profile["counts"]["selected"] == 16
    model = parse_document_profile_json(raw)
    reserialized = serialize_document_profile(model)
    reparsed = parse_document_profile_json(reserialized.encode("utf-8"))
    assert reparsed == model
    assert validate_document_profile(json.loads(raw.decode("utf-8"))) == model
    stdout = json.loads(real_run["stdout"])
    assert stdout["ok"] is True
    assert stdout["analysis_id"] == profile["envelope"]["analysis_id"]
    assert stdout["trace_id"] == profile["envelope"]["trace_id"]
    assert real_run["stderr"] == ""


@pytest.mark.parametrize(
    "payload",
    [
        b'{"x": NaN}',
        b'{"x": Infinity}',
        b'{"counts": 1, "counts": 2}',
        b"[" * 80 + b"]" * 80,
        b'{"a":' * 80 + b"1" + b"}" * 80,
        b"[1, 2, 3]",
        b"null",
        b"not json at all",
        b'{"x":"SECRET_MARKER_VALUE_123456"}',
        b"\xff\xfe\x00",
    ],
)
def test_hostile_profile_json_is_rejected_without_echoing_values(payload: bytes) -> None:
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        parse_document_profile_json(payload)
    message = str(excinfo.value)
    assert "SECRET_MARKER_VALUE_123456" not in message
    assert "NaN" not in message
    assert "Infinity" not in message
    assert len(message) < 2000
    details = json.dumps(excinfo.value.to_dict(), ensure_ascii=False)
    assert "SECRET_MARKER_VALUE_123456" not in details
    assert "not json at all" not in details


def test_oversize_profile_json_is_rejected() -> None:
    payload = b'{"x":"' + b"a" * 1_000_001 + b'"}'
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        parse_document_profile_json(payload)
    message = str(excinfo.value)
    assert message == "DocumentProfile validation failed (1 issue(s))"
    assert "a" * 100 not in message
    assert "size limit" in excinfo.value.issues[0].message.lower()


def test_tampered_profile_is_rejected_by_runtime_validation(real_run: dict[str, Any]) -> None:
    profile = json.loads(real_run["raw"].decode("utf-8"))
    tampered = copy.deepcopy(profile)
    tampered["envelope"]["schema_version"] = "SECRET_SCHEMA_MARKER"
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        validate_document_profile(tampered)
    message = str(excinfo.value)
    assert "SECRET_SCHEMA_MARKER" not in message
    details = json.dumps(excinfo.value.to_dict(), ensure_ascii=False)
    assert "SECRET_SCHEMA_MARKER" not in details
    assert any("schema_version" in issue.field for issue in excinfo.value.issues)
    Draft202012Validator.check_schema(SCHEMA)
    errors = list(Draft202012Validator(SCHEMA).iter_errors(tampered))
    assert errors, "JSON Schema must also reject the tampered schema_version"


# ---------------------------------------------------------------------------
# Read-only guarantee: source content and timestamps never change.
# ---------------------------------------------------------------------------


def test_source_tree_content_and_timestamps_are_unchanged(real_run: dict[str, Any]) -> None:
    assert real_run["after"] == real_run["before"]
    assert real_run["after"]["corpus"] == real_run["before"]["corpus"]
    assert real_run["after"]["outside"] == real_run["before"]["outside"]
    before_corpus = real_run["before"]["corpus"]
    assert "text/中文说明.txt" in before_corpus
    assert "pdf/text_layer.pdf" in before_corpus
    assert "office/deck.pptx" in before_corpus
    for rel, (content, mtime_ns) in real_run["after"]["corpus"].items():
        original, original_mtime = before_corpus[rel]
        assert content == original, rel
        assert mtime_ns == original_mtime, rel


def test_malicious_source_tree_is_unchanged(malicious_run: dict[str, Any]) -> None:
    assert malicious_run["after"] == malicious_run["before"]


def test_real_profile_does_not_leak_paths_or_source_content(real_run: dict[str, Any]) -> None:
    text = real_run["raw"].decode("utf-8")
    workdir = real_run["workdir"]
    forbidden = [
        str(workdir),
        str(workdir / "corpus"),
        str(workdir / "outside"),
        "OUTSIDE_SECRET",
        *OUTSIDE_SENTINELS,
        "Annual leave policy",
        "Knowledge Portal",
        "季度运营报告",
        "月度预算",
        "<html",
        "<script",
        "SCRIPT_TOKEN_MUST_NOT_APPEAR",
        "NOSCRIPT_TOKEN_MUST_NOT_APPEAR",
    ]
    for token in forbidden:
        assert token not in text, f"profile leaked {token!r}"
    profile = json.loads(text)
    assert profile["sample"]["source_label"] == "验收样本 v1"
    assert profile["sample"]["read_only"] is True
    for record in _records(profile):
        assert set(record) == {
            "extension",
            "detected_format",
            "size_bytes",
            "read_status",
            "failure_reason",
            "metrics",
            "page_sample",
        }
        assert not any(
            isinstance(value, str) and ("\\" in value or "/" in value)
            for value in record.values()
        )


# ---------------------------------------------------------------------------
# Real corpus: accounting, sampling, measurements, chunk trial, extrapolation.
# ---------------------------------------------------------------------------


def test_real_corpus_accounting_and_reproducible_run(real_run: dict[str, Any]) -> None:
    profile = json.loads(real_run["raw"].decode("utf-8"))
    counts = profile["counts"]
    assert counts == {
        "discovered": 18,
        "selected": 16,
        "succeeded": 14,
        "failed": 2,
        "skipped": 0,
    }
    assert len(_records(profile)) == counts["selected"]
    assert sum(1 for r in _records(profile) if r["read_status"] == "parsed") == counts["succeeded"]
    assert sum(1 for r in _records(profile) if r["read_status"] == "failed") == counts["failed"]
    assert sum(1 for r in _records(profile) if r["read_status"] == "skipped") == counts["skipped"]

    distribution = profile["format_distribution"]
    assert [(e["format"], e["file_count"]) for e in distribution] == [
        ("pdf", 4),
        ("word", 2),
        ("ppt", 1),
        ("excel", 1),
        ("txt_markdown", 6),
        ("html", 1),
        ("image_scan", 1),
    ]
    assert sum(e["file_count"] for e in distribution) == counts["selected"]
    assert sum(e["total_bytes"] for e in distribution) == sum(
        r["size_bytes"] for r in _records(profile)
    )

    sampling = profile["sampling"]
    assert sampling["candidate_total"] == 18
    assert sampling["sampled_total"] == 16
    assert sampling["not_sampled_total"] == 2
    assert sampling["not_sampled_reasons"] == ["unsupported_format"]
    assert sampling["stratification_keys"] == ["detected_format", "size_bucket"]
    assert sampling["seed"] == 7
    assert len(sampling["strata"]) == 8
    assert sum(s["candidate_count"] for s in sampling["strata"]) == 18
    assert sum(s["sampled_count"] for s in sampling["strata"]) == 16
    for stratum in sampling["strata"]:
        assert stratum["sampled_count"] <= stratum["candidate_count"]
        assert stratum["candidate_count"] - stratum["sampled_count"] == stratum["not_sampled_count"]

    assert profile["sample"]["selection_method"] == "full_small_directory"
    assert profile["sample"]["representativeness"] == "partial_types"
    assert profile["sample"]["source_mode"] == "directory"
    assert profile["sample"]["include_subdirectories"] is True
    snapshot = profile["envelope"]["config_snapshot"]
    assert snapshot == {
        "config_version": "1.0.0",
        "seed": 7,
        "max_scan_entries": 10000,
        "max_selected_files": 100,
        "max_file_size_bytes": 52428800,
        "follow_symlinks": False,
        "offline": True,
        "external_calls_enabled": False,
    }

    # Same arguments produce byte-identical output (fixed seed + created_at).
    second_output = real_run["workdir"] / "out" / "profile_again.json"
    args = list(real_run["args"])
    args[args.index("out/profile.json")] = "out/profile_again.json"
    completed = _run_cli(args)
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    assert second_output.read_bytes() == real_run["raw"]


def test_real_corpus_failures_are_classified_and_never_zero(real_run: dict[str, Any]) -> None:
    profile = json.loads(real_run["raw"].decode("utf-8"))
    failed = [r for r in _records(profile) if r["read_status"] == "failed"]
    assert len(failed) == 2
    assert sorted(r["failure_reason"] for r in failed) == ["corrupt", "encrypted"]
    for record in failed:
        assert record["metrics"] is None
        assert record["detected_format"] == "pdf"
        assert record["read_status"] == "failed"

    parsed = [r for r in _records(profile) if r["read_status"] == "parsed"]
    assert len(parsed) == 14
    for record in parsed:
        assert record["failure_reason"] is None
        assert record["metrics"] is not None

    # Empty file is parsed with measured zero text, unlike a failure.
    empty = _record_with_size(profile, 0)
    assert empty["read_status"] == "parsed"
    assert empty["metrics"]["text_chars_basis"] == "measured"
    assert empty["metrics"]["text_chars"] == 0
    assert empty["metrics"]["text_chars"] is not None

    # Unknown/legacy formats are never selected and never counted as zero.
    for record in _records(profile):
        assert record["extension"] not in {"doc", "xyz"}
    assert any("unsupported_format" in str(w.get("message", "")) for w in profile["warnings"]) or (
        profile["sampling"]["not_sampled_reasons"] == ["unsupported_format"]
    )

    warning_codes = {w["code"] for w in profile["warnings"]}
    limitation_codes = {w["code"] for w in profile["limitations"]}
    assert "file_analysis_failures" in warning_codes
    assert "excluded_rule_files" in warning_codes
    assert "links_skipped" in warning_codes
    assert "macros_detected_not_executed" in warning_codes
    assert {"scanned_text_unknown", "page_sampled_documents", "chunk_trial_inferred"} <= limitation_codes


def test_real_corpus_metrics_cover_text_scans_tables_pages_and_languages(real_run: dict[str, Any]) -> None:
    profile = json.loads(real_run["raw"].decode("utf-8"))
    records = _records(profile)

    scanned = [r for r in records if r["detected_format"] == "image_scan"]
    assert len(scanned) == 1
    scan_image = scanned[0]
    assert scan_image["read_status"] == "parsed"
    assert scan_image["metrics"]["text_chars_basis"] == "unknown"
    assert scan_image["metrics"]["text_chars"] is None
    assert scan_image["metrics"]["scan_basis"] == "measured"
    assert scan_image["metrics"]["scan_classification"] == "image_based"
    assert scan_image["metrics"]["language_basis"] == "unknown"

    pdfs = [r for r in records if r["detected_format"] == "pdf" and r["read_status"] == "parsed"]
    assert len(pdfs) == 2
    scanned_pdf = _record_with_size(profile, 1247)
    assert scanned_pdf["metrics"]["page_count"] == 2
    assert scanned_pdf["metrics"]["text_chars"] is None
    assert scanned_pdf["metrics"]["text_chars_basis"] == "unknown"
    assert scanned_pdf["metrics"]["language_basis"] == "unknown"
    text_pdf = _record_with_size(profile, 1298)
    assert text_pdf["metrics"]["page_count"] == 3
    assert text_pdf["metrics"]["text_chars"] == 194
    assert text_pdf["metrics"]["text_chars_basis"] == "measured"
    assert text_pdf["metrics"]["text_density_basis"] == "measured"
    assert text_pdf["metrics"]["language_basis"] == "measured"

    docx = _record_with_size(profile, 1380)
    assert docx["metrics"]["table_count"] == 2
    assert docx["metrics"]["image_count"] == 1
    assert docx["metrics"]["text_chars_basis"] == "measured"

    docm = _record_with_size(profile, 1191)
    assert docm["detected_format"] == "word"
    assert docm["read_status"] == "parsed"
    assert docm["metrics"]["text_chars"] == 6

    pptx = _record_with_size(profile, 8837)
    assert pptx["detected_format"] == "ppt"
    assert pptx["metrics"]["page_count"] == 22
    assert pptx["metrics"]["page_count_basis"] == "measured"
    assert pptx["metrics"]["text_chars_basis"] == "inferred"
    assert pptx["metrics"]["text_chars"] == 350
    assert pptx["page_sample"] is not None
    assert pptx["page_sample"]["strategy"] == "seeded_random"
    assert pptx["page_sample"]["positions"] == [1, 3, 5, 6, 8, 11, 12, 13, 16, 20, 21, 22]

    xlsx = _record_with_size(profile, 2415)
    assert xlsx["detected_format"] == "excel"
    assert xlsx["metrics"]["table_count"] == 3
    assert xlsx["metrics"]["text_chars_basis"] == "measured"

    html = _record_with_size(profile, 673)
    assert html["metrics"]["text_chars"] == 118
    assert html["metrics"]["text_chars_basis"] == "measured"

    chinese = _record_with_size(profile, 1528)
    assert chinese["metrics"]["language_basis"] == "measured"
    assert chinese["metrics"]["language_ratio"]["chinese_percent"] == 100.0
    assert chinese["metrics"]["text_chars"] == 520
    assert chinese["metrics"]["text_chars_basis"] == "measured"

    big = _record_with_size(profile, 56000)
    assert big["metrics"]["text_chars"] == 56000
    assert big["metrics"]["text_chars_basis"] == "measured"


def test_real_corpus_chunk_trial_and_extrapolation_semantics(real_run: dict[str, Any]) -> None:
    profile = json.loads(real_run["raw"].decode("utf-8"))
    chunk = profile["chunk_trial"]
    assert chunk["basis"] == "inferred"
    assert chunk["parameters"] == {
        "strategy": "fixed_chars",
        "target_chars": 800,
        "overlap_chars": 100,
    }
    assert chunk["sampled_file_count"] == 12
    assert chunk["total_chunks"] == 91
    assert chunk["chunks_per_file_mean"] == 7.5833
    lengths = chunk["length_chars"]
    assert lengths["min_chars"] == 5.0
    assert lengths["max_chars"] == 800.0
    assert lengths["p50_chars"] == 800.0
    assert lengths["p90_chars"] == 800.0
    tokens = chunk["token_estimate"]
    assert tokens["estimator"] == "heuristic_chars_per_token"
    assert tokens["chinese_chars_per_token"] == 1.5
    assert tokens["english_chars_per_token"] == 4.0
    assert (tokens["total_tokens_lower"], tokens["total_tokens_estimate"], tokens["total_tokens_upper"]) == (
        10904,
        14542,
        18180,
    )

    extrapolation = profile["extrapolation"]
    assert extrapolation["formula_id"] == "doc_profile_extrapolation_v1"
    assert extrapolation["formula_version"] == "1.0.0"
    assert "full_file_count" in extrapolation["expression"]
    params = _params(profile)
    assert params["full_file_count"] == 500.0
    assert params["full_total_bytes"] == 5000000.0
    assert params["full_pages_min"] == 1000.0
    assert params["full_pages_max"] == 2000.0
    assert params["failure_rate"] == 0.125
    assert params["widening_factor"] == 1.4062
    assert params["estimated_total_tokens_lower"] == 454333.0
    assert params["estimated_total_tokens_estimate"] == 605917.0
    assert params["estimated_total_tokens_upper"] == 1065197.0
    assert params["estimated_total_chunks"] == 3792.0
    assert extrapolation["coverage"] == {
        "candidate_files": 18,
        "sampled_files": 16,
        "coverage_ratio": 0.8889,
    }
    assert extrapolation["confidence"] == "medium"
    assert len(extrapolation["assumptions"]) >= 6
    assert any("heuristic" in a.lower() or "token" in a.lower() for a in extrapolation["assumptions"])
    # Extrapolation is labelled as an estimate; it is not presented as measured content.
    assert "basis" not in extrapolation or extrapolation["basis"] != "measured"
    assert all("severity" in w for w in profile["warnings"])
    assert all("severity" in l or "code" in l for l in profile["limitations"])


def test_stratified_sampling_is_seeded_and_reproducible(real_run: dict[str, Any]) -> None:
    workdir = real_run["workdir"]
    signatures: set[str] = set()

    def _run(seed: int, name: str) -> dict[str, Any]:
        cfg = resolve_config(
            {
                "seed": seed,
                "strategy": "stratified",
                "max_selected_files": 5,
                "source_label": "seed_sample",
                "created_at": "2026-12-15T00:00:00Z",
            },
            workdir_raw=str(workdir),
            input_raws=None,
            directory_raw="corpus",
            output_raw=f"out/{name}.json",
            config_raw=None,
        )
        profile, summary = analyze(cfg)
        assert summary["ok"] is True
        return profile

    first = _run(1, "seed1_a")
    second = _run(1, "seed1_b")
    assert first == second
    for seed in (1, 2, 3):
        profile = _run(seed, f"seed{seed}")
        assert profile["counts"]["selected"] == 5
        assert len(profile["files"]) == 5
        assert profile["sampling"]["seed"] == seed
        signatures.add(
            json.dumps(
                sorted((r["detected_format"], r["size_bytes"]) for r in profile["files"])
            )
        )
    assert len(signatures) >= 2, "stratified sampling should depend on the seed"
    assert first["counts"]["selected"] == 5


def test_oversize_file_is_skipped_not_zero_content(real_run: dict[str, Any]) -> None:
    workdir = real_run["workdir"]
    cfg = resolve_config(
        {
            "strategy": "full",
            "max_selected_files": 100,
            "max_file_size_bytes": 1000,
            "source_label": "size_limit_sample",
            "created_at": "2026-12-15T00:00:00Z",
        },
        workdir_raw=str(workdir),
        input_raws=None,
        directory_raw="corpus",
        output_raw="out/size_limit.json",
        config_raw=None,
    )
    profile, summary = analyze(cfg)
    assert summary["ok"] is True
    # Files above the size cap are excluded from sampling with an explicit
    # reason; they are never represented as a zero-content parsed record.
    assert all(r["size_bytes"] <= 1000 for r in profile["files"])
    assert all(r["size_bytes"] != 56000 for r in profile["files"])
    assert profile["counts"]["skipped"] == 0
    sampling = profile["sampling"]
    assert "file_too_large" in sampling["not_sampled_reasons"]
    assert sampling["not_sampled_total"] == sampling["candidate_total"] - sampling["sampled_total"]
    oversized_strata = [
        s for s in sampling["strata"] if s["not_sampled_reason"] == "file_too_large"
    ]
    assert oversized_strata
    assert all(
        s["not_sampled_count"] == s["candidate_count"] - s["sampled_count"]
        for s in oversized_strata
    )
    assert "unsupported_format" in sampling["not_sampled_reasons"]
    assert profile["counts"]["succeeded"] == sum(
        1 for r in profile["files"] if r["read_status"] == "parsed"
    )
    assert profile["counts"]["selected"] == len(profile["files"])
    assert profile["chunk_trial"]["sampled_file_count"] <= sum(
        1 for r in profile["files"] if r["read_status"] == "parsed"
    )


# ---------------------------------------------------------------------------
# Malicious corpus: script/style never rendered, DTD/XXE rejected, no fetch.
# ---------------------------------------------------------------------------


def test_malicious_corpus_is_neutralized_and_schema_valid(malicious_run: dict[str, Any]) -> None:
    raw = malicious_run["raw"]
    text = raw.decode("utf-8")
    for token in (
        *OUTSIDE_SENTINELS,
        "127.0.0.1",
        "http://",
        "https://",
        "<script",
        "<img",
        "<!DOCTYPE",
        "<!ENTITY",
        "document.cookie",
        "onerror",
    ):
        assert token not in text, f"malicious marker leaked into profile: {token!r}"
    profile = _assert_contract(raw)
    counts = profile["counts"]
    assert counts == {
        "discovered": 12,
        "selected": 11,
        "succeeded": 5,
        "failed": 6,
        "skipped": 0,
    }
    failed = [r for r in profile["files"] if r["read_status"] == "failed"]
    assert len(failed) == 6
    assert all(r["metrics"] is None for r in failed)
    for record in failed:
        assert record["failure_reason"] in {"corrupt", "other"}
        assert record["detected_format"] == "word"

    parsed = [r for r in profile["files"] if r["read_status"] == "parsed"]
    assert len(parsed) == 5
    for record in parsed:
        assert record["metrics"] is not None
    html = [r for r in parsed if r["detected_format"] == "html"]
    assert len(html) == 1
    assert html[0]["metrics"]["text_chars"] == 28

    # The SVG and the NUL text file: text kept verbatim as data, never executed.
    txts = [r for r in parsed if r["detected_format"] == "txt_markdown"]
    assert len(txts) == 2
    assert sorted(r["metrics"]["text_chars"] for r in txts) == [52, 127]

    chunk = profile["chunk_trial"]
    assert chunk["basis"] == "measured"
    assert chunk["sampled_file_count"] == 5
    assert chunk["total_chunks"] == 5

    warning_codes = {w["code"] for w in profile["warnings"]}
    assert "macros_detected_not_executed" in warning_codes
    assert "file_analysis_failures" in warning_codes
    limitation_codes = {l["code"] for l in profile["limitations"]}
    assert "high_failure_rate" in limitation_codes
    # No executable or external relationship target is reflected in the output.
    assert "external.png" not in text
    assert "evil.txt" not in text


def test_malicious_corpus_has_no_network_use(malicious_run: dict[str, Any]) -> None:
    # The fixture already ran the real CLI in a separate process; absence of
    # fetched content is asserted on the output.  Here we additionally verify
    # the CLI completes within the offline contract and prints a clean summary.
    summary = json.loads(malicious_run["stdout"])
    assert summary["ok"] is True
    assert summary["counts"]["failed"] == 6
    assert summary["sampling"]["candidate_total"] == 12
    assert malicious_run["after"] == malicious_run["before"]


# ---------------------------------------------------------------------------
# Path, output, config and argument guards: machine-readable failures.
# ---------------------------------------------------------------------------


def _read_error(captured: Any) -> tuple[str, dict[str, Any]]:
    err = captured.err.strip()
    assert err, "an error must be reported on stderr"
    out = captured.out
    assert out.strip() == "", f"stdout must stay empty on failure: {out!r}"
    payload = json.loads(err)
    assert payload["ok"] is False
    error = payload["error"]
    assert set(error) >= {"code", "message"}
    assert "traceback" not in err.lower()
    return error["code"], error


def test_path_and_output_guards_return_machine_readable_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workdir = tmp_path / "wd"
    corpus = workdir / "corpus"
    corpus.mkdir(parents=True)
    (corpus / "a.txt").write_text("hello", encoding="utf-8")
    (corpus / "b.txt").write_text("world", encoding="utf-8")
    outside = workdir / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("OUTSIDE_SECRET_CONTENT_MUST_NOT_BE_READ", encoding="utf-8")
    workdir_out = workdir / "out"
    workdir_out.mkdir()
    (workdir_out / "blocker").write_text("I am a file", encoding="utf-8")
    (workdir / "outdir").mkdir()
    config_secret = workdir / "bad_config.json"
    config_secret.write_text(
        json.dumps({"api_key": "SECRET_CONFIG_VALUE_987654"}), encoding="utf-8"
    )
    config_bad_json = workdir / "bad_json.json"
    config_bad_json.write_text('{"seed": NaN}', encoding="utf-8")

    def _case(args: list[str], expected_rc: int, expected_code: str) -> dict[str, Any]:
        capsys.readouterr()
        rc = main(args)
        code, error = _read_error(capsys.readouterr())
        assert rc == expected_rc, (args, code)
        assert code == expected_code, (args, code)
        return error

    base = ["--workdir", str(workdir)]
    _case([], 2, "invalid_arguments")
    _case(
        [*base, "--input", "corpus/a.txt", "--directory", "corpus", "--output", "out/x.json"],
        2,
        "invalid_input_mode",
    )
    _case([*base, "--input", "corpus/missing.txt", "--output", "out/x.json"], 2, "input_not_found")
    _case([*base, "--input", "../escape.txt", "--output", "out/x.json"], 2, "path_traversal_rejected")
    _case(
        [*base, "--directory", "corpus", "--output", "corpus/profile.json"],
        2,
        "output_inside_input_directory",
    )
    _case(
        [*base, "--input", "corpus/a.txt", "--output", "corpus/a.txt"],
        2,
        "output_overlaps_input_file",
    )
    _case([*base, "--directory", "corpus", "--output", "outdir"], 3, "output_is_directory")
    _case(
        [*base, "--input", "corpus/a.txt", "--output", "out/blocker/profile.json"],
        3,
        "output_write_failed",
    )
    _case(
        [*base, "--directory", "corpus", "--output", "out/x.json", "--max-selected-files", "0"],
        2,
        "invalid_setting",
    )
    _case(
        [*base, "--directory", "corpus", "--output", "out/x.json", "--source-label", "bad<label"],
        2,
        "invalid_source_label",
    )
    _case(
        [*base, "--directory", "corpus", "--output", "out/x.json", "--source-label", "a/b"],
        2,
        "invalid_source_label",
    )
    error = _case(
        [*base, "--directory", "corpus", "--output", "out/x.json", "--config", str(config_secret)],
        2,
        "unknown_config_setting",
    )
    assert error["details"]["setting"] == "api_key"
    assert "SECRET_CONFIG_VALUE_987654" not in json.dumps(error)
    _case(
        [*base, "--directory", "corpus", "--output", "out/x.json", "--config", str(config_bad_json)],
        2,
        "invalid_config",
    )
    _case(
        [*base, "--directory", "corpus", "--output", "out/x.json", "--config", "missing.json"],
        2,
        "config_not_readable",
    )
    assert not (corpus / "profile.json").exists()
    assert (corpus / "a.txt").read_text(encoding="utf-8") == "hello"


def test_links_are_rejected_as_scan_roots_and_as_inputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workdir = tmp_path / "wd"
    manifest = build_real_corpus(workdir)
    links = manifest["links"]
    if not (links.get("symlink") or links.get("junction")):
        pytest.skip("this platform could not create a symlink or junction")
    base = ["--workdir", str(workdir), "--output", "out/x.json"]
    if links.get("symlink"):
        capsys.readouterr()
        rc = main([*base, "--input", "corpus/links/escape_file.txt"])
        code, _ = _read_error(capsys.readouterr())
        assert (rc, code) == (2, "symlink_input_rejected")
    if links.get("junction"):
        capsys.readouterr()
        rc = main([*base, "--directory", "corpus/links/escape_dir"])
        code, _ = _read_error(capsys.readouterr())
        assert (rc, code) == (2, "symlink_directory_rejected")
    # Scanning the corpus itself must never read through the links.
    capsys.readouterr()
    rc = main(
        [
            "--workdir",
            str(workdir),
            "--directory",
            "corpus",
            "--output",
            "out/scan.json",
            "--strategy",
            "full",
            "--max-selected-files",
            "100",
            "--created-at",
            "2026-12-15T00:00:00Z",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0, captured.err
    raw = (workdir / "out" / "scan.json").read_bytes()
    text = raw.decode("utf-8")
    assert "OUTSIDE_SECRET_CONTENT_MUST_NOT_BE_READ" not in text
    assert "hidden.txt" not in text
    profile = _assert_contract(raw)
    assert profile["counts"]["selected"] == 16
    assert any(w["code"] == "links_skipped" for w in profile["warnings"])


def test_config_file_is_loaded_and_cli_flags_override(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workdir = tmp_path / "wd"
    corpus = workdir / "corpus"
    corpus.mkdir(parents=True)
    for index in range(6):
        (corpus / f"doc{index}.txt").write_text(f"document {index}", encoding="utf-8")
    (workdir / "config.json").write_text(
        json.dumps(
            {
                "seed": 11,
                "strategy": "stratified",
                "source_label": "cfg_label",
                "max_selected_files": 4,
                "full_file_count": 100,
            }
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    rc = main(
        [
            "--workdir",
            str(workdir),
            "--directory",
            "corpus",
            "--output",
            "out/from_config.json",
            "--config",
            "config.json",
            "--source-label",
            "cli_label",
            "--max-selected-files",
            "2",
            "--created-at",
            "2026-12-15T00:00:00Z",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0, captured.err
    profile = _assert_contract((workdir / "out" / "from_config.json").read_bytes())
    assert profile["sample"]["source_label"] == "cli_label"
    assert profile["sampling"]["seed"] == 11
    assert profile["counts"]["selected"] == 2
    assert profile["envelope"]["config_snapshot"]["max_selected_files"] == 2
    params = _params(profile)
    assert params["full_file_count"] == 100.0
    assert profile["sample"]["selection_method"] == "stratified_sampling"


# ---------------------------------------------------------------------------
# Permission / disappearing files: failures, never zero content.
# ---------------------------------------------------------------------------


def test_permission_denied_and_disappearing_files_are_failures_not_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = tmp_path / "wd"
    corpus = workdir / "corpus"
    corpus.mkdir(parents=True)
    (corpus / "p1.txt").write_text("permission denied simulation content", encoding="utf-8")
    (corpus / "p2.txt").write_text("disappearing file content", encoding="utf-8")
    (corpus / "p3.txt").write_text("readable content", encoding="utf-8")
    (workdir / "out").mkdir()
    cfg = resolve_config(
        {
            "strategy": "full",
            "max_selected_files": 10,
            "source_label": "permission_sample",
            "created_at": "2026-12-15T00:00:00Z",
        },
        workdir_raw=str(workdir),
        input_raws=None,
        directory_raw="corpus",
        output_raw="out/profile.json",
        config_raw=None,
    )
    real_open = builtins.open
    attempts = {"p1": 0, "p2": 0, "p3": 0}

    def fake_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        name = str(file)
        for key in ("p1.txt", "p2.txt", "p3.txt"):
            if name.endswith(key):
                attempts[key.split(".")[0]] += 1
                if key == "p1.txt":
                    raise PermissionError("simulated permission denied")
                if key == "p2.txt":
                    raise FileNotFoundError("simulated disappearing file")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(extract_module, "open", fake_open, raising=False)
    profile, summary = analyze(cfg)
    assert summary["ok"] is True
    assert attempts == {"p1": 1, "p2": 1, "p3": 1}
    assert profile["counts"] == {
        "discovered": 3,
        "selected": 3,
        "succeeded": 1,
        "failed": 2,
        "skipped": 0,
    }
    parsed = [r for r in profile["files"] if r["read_status"] == "parsed"]
    failed = {r["failure_reason"]: r for r in profile["files"] if r["read_status"] == "failed"}
    assert len(parsed) == 1
    assert parsed[0]["metrics"]["text_chars"] == 16
    assert set(failed) == {"permission_denied", "unreadable"}
    for record in failed.values():
        assert record["metrics"] is None
        assert record["read_status"] == "failed"
    chunk = profile["chunk_trial"]
    assert chunk["basis"] == "measured"
    assert chunk["sampled_file_count"] == 1
    assert chunk["total_chunks"] == 1
    assert "file_analysis_failures" in {w["code"] for w in profile["warnings"]}
    assert "high_failure_rate" in {l["code"] for l in profile["limitations"]}
    params = _params(profile)
    assert params["failure_rate"] == 0.6667
    assert params["failure_rate"] > 0


def test_extract_file_metadata_errors_are_classified(tmp_path: Path) -> None:
    workdir = tmp_path / "wd"
    corpus = workdir / "corpus"
    corpus.mkdir(parents=True)
    target = corpus / "locked.txt"
    target.write_text("locked content", encoding="utf-8")
    (workdir / "out").mkdir()
    cfg = resolve_config(
        {"strategy": "full", "created_at": "2026-12-15T00:00:00Z"},
        workdir_raw=str(workdir),
        input_raws=None,
        directory_raw="corpus",
        output_raw="out/profile.json",
        config_raw=None,
    )
    base = {
        "extension": "txt",
        "detected_format": "txt_markdown",
        "legacy": False,
        "encrypted_or_ole": False,
        "size_bytes": 14,
        "cfg": cfg,
    }
    denied = extract_module.extract_file(str(target), metadata_error="permission_denied", **base)
    assert denied.status == "failed"
    assert denied.reason == "permission_denied"
    assert denied.code == "metadata_unreadable"
    gone = extract_module.extract_file(str(target), metadata_error="lstat_not_found", **base)
    assert gone.status == "failed"
    assert gone.reason == "unreadable"
    assert gone.code == "metadata_unreadable"
    legacy = extract_module.extract_file(str(target), **{**base, "legacy": True})
    assert legacy.status == "skipped"
    assert legacy.reason == "unsupported_format"
    oversize = extract_module.extract_file(
        str(target), **{**base, "size_bytes": cfg.max_file_size_bytes + 1}
    )
    assert oversize.status == "skipped"
    assert oversize.reason == "too_large"
