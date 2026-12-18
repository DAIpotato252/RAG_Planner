"""Stage-5 DocumentProfile contract tests (T1).

Covers the positive example, schema/runtime agreement, strict parsing limits
(size, depth, NaN/Infinity, duplicate keys), field/array/enum bounds, inverted
ranges and cross-field invariants (counts, sampling, chunk trial,
extrapolation confidence), plus the compatibility mapping onto the existing
``AnalysisResultSummary``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from app.core.document_profile_validation import (
    DOCUMENT_PROFILE_MAX_ERRORS,
    DocumentProfileValidationError,
    load_document_profile,
    parse_document_profile_json,
    serialize_document_profile,
    validate_document_profile,
)
from app.schemas.company_profile import (
    AnalysisResultSummary,
    FileFormat,
    Language,
)
from app.schemas.document_profile import (
    Confidence,
    DocumentProfile,
    FailureReason,
    FieldBasis,
    ReadStatus,
    export_document_profile_schema,
    to_analysis_result_summary,
)
from scripts import export_contracts as ec

PROJECT_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_PATH = (
    PROJECT_ROOT / "examples" / "document_profiles" / "document_profile.example.json"
)
SCHEMA_PATH = PROJECT_ROOT / "contracts" / "document_profile.schema.json"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _example() -> dict[str, Any]:
    return json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))


def _empty_profile() -> dict[str, Any]:
    """A valid empty-corpus profile (no files selected or analyzed)."""
    payload = _example()
    payload["sample"]["representativeness"] = "temporary_sample"
    payload["sample"]["selection_method"] = "full_small_directory"
    payload["counts"] = {
        "discovered": 0,
        "selected": 0,
        "succeeded": 0,
        "failed": 0,
        "skipped": 0,
    }
    payload["format_distribution"] = []
    payload["sampling"].update(
        {
            "candidate_total": 0,
            "sampled_total": 0,
            "not_sampled_total": 0,
            "not_sampled_reasons": [],
            "strata": [],
        }
    )
    payload["files"] = []
    payload["chunk_trial"].update(
        {
            "basis": "unknown",
            "sampled_file_count": 0,
            "total_chunks": None,
            "chunks_per_file_mean": None,
            "length_chars": None,
            "token_estimate": None,
        }
    )
    payload["extrapolation"]["coverage"] = {
        "candidate_files": 0,
        "sampled_files": 0,
        "coverage_ratio": 0.0,
    }
    payload["extrapolation"]["confidence"] = "low"
    return payload


def _mutated(mutator: Callable[[dict[str, Any]], None], base: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = copy.deepcopy(base if base is not None else _example())
    mutator(payload)
    return payload


def _rejected(
    payload: Any,
    *,
    field: str | None = None,
    message: str | None = None,
) -> list[Any]:
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        validate_document_profile(payload)
    issues = excinfo.value.issues
    assert issues, "expected at least one validation issue"
    assert len(issues) <= DOCUMENT_PROFILE_MAX_ERRORS
    if field is not None:
        assert any(issue.field == field for issue in issues), [i.field for i in issues]
    if message is not None:
        assert any(message in issue.message for issue in issues), [
            i.message for i in issues
        ]
    return issues


def _structurally_valid(payload: Any) -> bool:
    return Draft202012Validator(export_document_profile_schema()).is_valid(payload)


# ---------------------------------------------------------------------------
# Positive example, schema export and round-trip
# ---------------------------------------------------------------------------
def test_example_profile_validates_and_round_trips():
    profile = load_document_profile(EXAMPLE_PATH)
    assert isinstance(profile, DocumentProfile)
    assert profile.envelope.schema_version == "1.0.0"
    assert profile.counts.selected == len(profile.files) == 5
    assert profile.counts.succeeded + profile.counts.failed + profile.counts.skipped == 5
    assert profile.envelope.config_snapshot.offline is True
    assert profile.envelope.config_snapshot.follow_symlinks is False
    assert profile.envelope.config_snapshot.external_calls_enabled is False
    assert profile.sample.read_only is True

    text = serialize_document_profile(profile)
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert "\r" not in text
    reparsed = parse_document_profile_json(text)
    assert reparsed == profile
    assert reparsed.model_dump(mode="json") == profile.model_dump(mode="json")


def test_example_does_not_contain_raw_body_or_full_path_style_fields():
    raw = EXAMPLE_PATH.read_text(encoding="utf-8")
    payload = json.loads(raw)
    assert "content" not in payload
    assert "chunks" not in payload
    for record in payload["files"]:
        assert "path" not in record and "name" not in record and "text" not in record
    assert "\\" not in payload["sample"]["source_label"]
    assert "/" not in payload["sample"]["source_label"]


def test_checked_in_schema_matches_runtime_models_and_exporter():
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    assert text == ec.render_contract("document_profile")
    assert json.loads(text) == export_document_profile_schema()

    runtime = DocumentProfile.model_json_schema(mode="validation")
    exported = json.loads(text)
    for key in ("type", "properties", "required", "$defs", "additionalProperties"):
        assert exported[key] == runtime[key], key

    assert ec.CONTRACT_NAMES == ("company_profile", "recommendation", "report")
    assert "document_profile" in ec.ALL_CONTRACT_NAMES
    assert ec.default_output_for("document_profile") == SCHEMA_PATH
    assert ec.export_contract("document_profile") == export_document_profile_schema()


def test_schema_meta_semantics_and_defs_are_strict():
    schema = export_document_profile_schema()
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == "https://rag-planner.local/contracts/document_profile.schema.json"
    assert schema["title"] == "DocumentProfile"
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert schema["x-schema-version"] == "1.0.0"
    assert set(schema["required"]) == set(schema["properties"])
    assert set(schema["properties"]) == {
        "envelope",
        "sample",
        "counts",
        "format_distribution",
        "sampling",
        "files",
        "chunk_trial",
        "extrapolation",
        "limitations",
        "warnings",
    }
    for name, definition in schema["$defs"].items():
        if definition.get("type") == "object":
            assert definition.get("additionalProperties") is False, name
    semantics = schema["x-semantics"]
    for key in (
        "privacy",
        "field_basis",
        "counts",
        "format_distribution",
        "sampling",
        "local_only",
        "page_sampling",
        "chunk_trial",
        "extrapolation",
        "compatibility_mapping",
    ):
        assert semantics[key]

    defs = schema["$defs"]
    assert set(defs["FieldBasis"]["enum"]) == {item.value for item in FieldBasis}
    assert set(defs["Confidence"]["enum"]) == {item.value for item in Confidence}
    assert set(defs["ReadStatus"]["enum"]) == {item.value for item in ReadStatus}
    assert set(defs["FailureReason"]["enum"]) == {item.value for item in FailureReason}
    assert set(defs["FileFormat"]["enum"]) == {item.value for item in FileFormat}


def test_schema_accepts_example_and_valid_edges():
    schema_validator = Draft202012Validator(export_document_profile_schema())
    assert schema_validator.is_valid(_example())
    assert schema_validator.is_valid(_empty_profile())
    validate_document_profile(_empty_profile())


def test_export_check_cli_succeeds_for_stage5_and_all(capsys):
    assert ec.main(["--contract", "document_profile", "--check"]) == 0
    assert "document_profile.schema.json" in capsys.readouterr().out
    assert ec.main(["--contract", "all", "--check"]) == 0
    output = capsys.readouterr().out
    for name in ec.ALL_CONTRACT_NAMES:
        assert f"{name}.schema.json" in output


# ---------------------------------------------------------------------------
# Structural schema/runtime agreement
# ---------------------------------------------------------------------------
STRUCTURAL_MUTATIONS: list[tuple[str, Callable[[dict[str, Any]], None]]] = [
    ("missing_required_top", lambda p: p.pop("envelope")),
    ("unknown_top_field", lambda p: p.__setitem__("unexpected", 1)),
    (
        "unknown_nested_field",
        lambda p: p["envelope"]["config_snapshot"].__setitem__("unexpected", 1),
    ),
    (
        "unknown_metric_field",
        lambda p: p["files"][0]["metrics"].__setitem__("unexpected", 1),
    ),
    (
        "missing_metric_field",
        lambda p: p["files"][0]["metrics"].pop("page_count"),
    ),
    (
        "invalid_enum",
        lambda p: p["extrapolation"].__setitem__("confidence", "certain"),
    ),
    ("negative_count", lambda p: p["counts"].__setitem__("selected", -1)),
    ("bool_for_integer", lambda p: p["counts"].__setitem__("selected", True)),
    ("string_for_integer", lambda p: p["counts"].__setitem__("selected", "5")),
    (
        "too_many_stratification_keys",
        lambda p: p["sampling"].__setitem__(
            "stratification_keys",
            ["extension", "size_bucket", "detected_format", "other"],
        ),
    ),
    ("source_label_too_long", lambda p: p["sample"].__setitem__("source_label", "a" * 65)),
    (
        "limitation_message_too_long",
        lambda p: p["limitations"][0].__setitem__("message", "x" * 301),
    ),
    ("read_only_false", lambda p: p["sample"].__setitem__("read_only", False)),
    (
        "offline_false",
        lambda p: p["envelope"]["config_snapshot"].__setitem__("offline", False),
    ),
    (
        "wrong_array_type",
        lambda p: p.__setitem__("format_distribution", {}),
    ),
    (
        "array_too_long",
        lambda p: p["extrapolation"].__setitem__(
            "assumptions", [f"assumption {index}" for index in range(21)]
        ),
    ),
]


@pytest.mark.parametrize(("label", "mutator"), STRUCTURAL_MUTATIONS, ids=[item[0] for item in STRUCTURAL_MUTATIONS])
def test_schema_and_runtime_agree_on_structural_rejections(label, mutator):
    payload = _mutated(mutator)
    assert _structurally_valid(payload) is False, label
    with pytest.raises(ValidationError):
        DocumentProfile.model_validate(payload)
    issues = _rejected(payload)
    assert issues


def test_schema_and_runtime_agree_on_structural_negatives():
    valid = _example()
    assert Draft202012Validator(export_document_profile_schema()).is_valid(valid)
    assert isinstance(DocumentProfile.model_validate(valid), DocumentProfile)


# ---------------------------------------------------------------------------
# Parser limits: size, depth, NaN/Infinity, duplicate keys, malformed JSON
# ---------------------------------------------------------------------------
def test_parse_rejects_payload_over_size_limit():
    raw = EXAMPLE_PATH.read_bytes()
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        parse_document_profile_json(raw, max_bytes=len(raw) - 1)
    assert excinfo.value.issues[0].message == "payload exceeds the DocumentProfile size limit"

    with pytest.raises(DocumentProfileValidationError) as excinfo:
        parse_document_profile_json("{" + " " * 2000000 + "}")
    assert "size limit" in excinfo.value.issues[0].message


def test_parse_rejects_deep_nesting_and_never_echoes_content():
    nested = "[" * 20 + '"DEEP_SECRET_VALUE"' + "]" * 20
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        parse_document_profile_json(nested)
    issue = excinfo.value.issues[0]
    assert issue.field == "$"
    assert "nesting" in issue.message
    assert "DEEP_SECRET_VALUE" not in issue.message
    assert "DEEP_SECRET_VALUE" not in str(excinfo.value)

    deep_payload: Any = {"leaf": "value"}
    for _ in range(20):
        deep_payload = {"nested": deep_payload}
    _rejected(deep_payload, field="$", message="nesting")


@pytest.mark.parametrize(
    "text",
    [
        '{"envelope": NaN}',
        '{"envelope": Infinity}',
        '{"envelope": -Infinity}',
        '{"extrapolation": {"parameters": [{"name": "x", "value": NaN, "unit": "files"}]}}',
    ],
)
def test_parse_rejects_nan_and_infinity_literals(text):
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        parse_document_profile_json(text)
    assert excinfo.value.issues[0].message == "NaN and Infinity are not allowed"


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
def test_direct_payload_rejects_non_finite_numbers(bad_value):
    payload = _mutated(
        lambda p: p["extrapolation"]["parameters"][0].__setitem__("value", bad_value)
    )
    _rejected(payload)


def test_parse_rejects_duplicate_keys_without_echoing_them():
    raw = '{"envelope": {"secret_key": 1, "secret_key": 2}}'
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        parse_document_profile_json(raw)
    assert excinfo.value.issues[0].message == "duplicate JSON object keys are not allowed"
    assert "secret_key" not in excinfo.value.issues[0].message
    assert "secret_key" not in str(excinfo.value)


def test_parse_rejects_malformed_json_and_bad_encoding_without_leaks():
    raw = '{"envelope": "LEAK_ME_TOKEN",'
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        parse_document_profile_json(raw)
    assert excinfo.value.issues[0].message == "payload is not valid JSON"
    assert "LEAK_ME_TOKEN" not in str(excinfo.value)

    with pytest.raises(DocumentProfileValidationError) as excinfo:
        parse_document_profile_json(b"\xff\xfe\xfa")
    assert excinfo.value.issues[0].message == "payload must be valid UTF-8"

    with pytest.raises(TypeError):
        parse_document_profile_json(123)  # type: ignore[arg-type]


def test_load_missing_file_is_a_sanitized_validation_error(tmp_path):
    missing = tmp_path / "SECRET_DIRECTORY" / "profile.json"
    with pytest.raises(DocumentProfileValidationError) as excinfo:
        load_document_profile(missing)
    assert excinfo.value.issues[0].message == "profile file could not be read"
    assert "SECRET_DIRECTORY" not in str(excinfo.value)
    assert "SECRET_DIRECTORY" not in excinfo.value.issues[0].message


# ---------------------------------------------------------------------------
# Field length, array length, enum and error-cap limits
# ---------------------------------------------------------------------------
def test_field_and_array_limits_are_enforced():
    _rejected(_mutated(lambda p: p["sample"].__setitem__("source_label", "a" * 65)))
    _rejected(
        _mutated(
            lambda p: p["sampling"]["strata"][0].__setitem__("stratum_label", "b" * 81)
        )
    )
    _rejected(
        _mutated(lambda p: p["files"][0].__setitem__("extension", "a" * 17))
    )
    _rejected(
        _mutated(lambda p: p["limitations"][0].__setitem__("code", "a" * 129))
    )
    _rejected(
        _mutated(lambda p: p["warnings"][0].__setitem__("message", "c" * 301))
    )
    _rejected(
        _mutated(
            lambda p: p["sampling"].__setitem__("not_sampled_reasons", ["other"] * 13)
        )
    )
    _rejected(
        _mutated(
            lambda p: p["extrapolation"].__setitem__(
                "parameters", p["extrapolation"]["parameters"] * 6
            )
        )
    )
    _rejected(
        _mutated(
            lambda p: p.__setitem__("files", [copy.deepcopy(p["files"][0])] * 501)
        )
    )
    _rejected(
        _mutated(
            lambda p: p.__setitem__("warnings", [copy.deepcopy(p["warnings"][0])] * 51)
        )
    )


def test_error_list_is_bounded_and_messages_never_echo_values():
    payload = _example()
    for index in range(80):
        payload[f"unknown_field_{index}"] = "UNTRUSTED_LEAK_VALUE"
    issues = _rejected(payload)
    assert 1 <= len(issues) <= DOCUMENT_PROFILE_MAX_ERRORS
    assert all("UNTRUSTED_LEAK_VALUE" not in issue.message for issue in issues)

    payload = _mutated(
        lambda p: p["extrapolation"].__setitem__(
            "confidence", "UNTRUSTED_ENUM_LEAK_VALUE"
        )
    )
    issues = _rejected(payload)
    assert all("UNTRUSTED_ENUM_LEAK_VALUE" not in issue.message for issue in issues)
    assert "UNTRUSTED_ENUM_LEAK_VALUE" not in json.dumps(
        [issue.to_dict() for issue in issues], ensure_ascii=False
    )

    with pytest.raises(DocumentProfileValidationError) as excinfo:
        validate_document_profile("not-an-object")
    assert excinfo.value.to_dict()["error_count"] == len(excinfo.value.issues)


# ---------------------------------------------------------------------------
# Privacy: source labels, stratum labels
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "label",
    [
        "C:/Users/alice/docs",
        "C:\\Users\\alice\\docs",
        "/home/alice/docs",
        "\\\\share\\docs",
        "../kb",
        "a/../b",
        "docs/sub",
    ],
)
def test_source_label_rejects_paths(label):
    payload = _mutated(lambda p: p["sample"].__setitem__("source_label", label))
    _rejected(payload)


@pytest.mark.parametrize("label", ["..", "..."])
def test_source_label_rejects_parent_segments(label):
    payload = _mutated(lambda p: p["sample"].__setitem__("source_label", label))
    _rejected(payload, message="parent-directory")


@pytest.mark.parametrize(
    "label",
    ["my_api_key", "api-key", "secret_docs", "user_password", "access_token", "sk-abcdefghijkl", "Bearer abc"],
)
def test_source_label_rejects_secret_like_text(label):
    payload = _mutated(lambda p: p["sample"].__setitem__("source_label", label))
    issues = _rejected(payload, message="secret-like")
    assert all(label not in issue.message for issue in issues)


def test_source_label_accepts_sanitized_labels():
    for label in ("kb_docs_sample", "shared drive", "合同样本", "docs.v2"):
        payload = _mutated(lambda p: p["sample"].__setitem__("source_label", label))
        validate_document_profile(payload)


def test_stratum_label_rejects_paths_and_parent_segments():
    payload = _mutated(
        lambda p: p["sampling"]["strata"][0].__setitem__("stratum_label", "C:/tmp/x")
    )
    _rejected(payload)
    payload = _mutated(
        lambda p: p["sampling"]["strata"][0].__setitem__("stratum_label", "../pdf")
    )
    _rejected(payload)


# ---------------------------------------------------------------------------
# Inverted ranges, basis consistency and file status semantics
# ---------------------------------------------------------------------------
def test_inverted_ranges_and_interval_errors_are_rejected():
    _rejected(
        _mutated(
            lambda p: p["files"][0]["page_sample"].__setitem__(
                "positions", [60, 30, 90]
            )
        ),
        message="strictly ascending",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][0]["page_sample"].__setitem__(
                "positions", [1, 1, 30]
            )
        ),
        message="strictly ascending",
    )
    _rejected(
        _mutated(
            lambda p: p["chunk_trial"].__setitem__("length_chars", {
                "min_chars": 220.0,
                "p50_chars": 810.0,
                "p90_chars": 800.0,
                "mean_chars": 720.5,
                "max_chars": 800.0,
            })
        ),
        message="percentiles",
    )
    _rejected(
        _mutated(
            lambda p: p["chunk_trial"]["token_estimate"].__setitem__(
                "total_tokens_lower", 600000
            )
        ),
        message="token interval",
    )
    _rejected(
        _mutated(
            lambda p: p["chunk_trial"]["token_estimate"].__setitem__(
                "total_tokens_estimate", 700000
            )
        ),
        message="token interval",
    )
    _rejected(
        _mutated(
            lambda p: p["chunk_trial"]["parameters"].__setitem__("overlap_chars", 800)
        ),
        message="overlap_chars must be smaller",
    )
    _rejected(
        _mutated(
            lambda p: p["extrapolation"]["coverage"].__setitem__("coverage_ratio", 0.5)
        ),
        message="coverage_ratio",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][2]["metrics"]["language_ratio"].__setitem__(
                "english_percent", 80.0
            )
        ),
        message="language percentages",
    )


def test_basis_marker_and_value_must_agree():
    _rejected(
        _mutated(
            lambda p: p["files"][0]["metrics"].__setitem__(
                "page_count_basis", "unknown"
            )
        ),
        message="page_count must be null",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][0]["metrics"].__setitem__("text_chars", None)
        ),
        message="text_chars is required",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][3]["metrics"].__setitem__(
                "sheet_count_basis", "unknown"
            )
        ),
        message="sheet_count must be null",
    )
    _rejected(
        _mutated(
            lambda p: p["chunk_trial"].__setitem__("basis", "unknown")
        ),
        message="chunk trial results must be null",
    )
    _rejected(
        _mutated(
            lambda p: p["chunk_trial"].__setitem__("token_estimate", None)
        ),
        message="chunk trial results are required",
    )
    _rejected(
        _mutated(
            lambda p: p["chunk_trial"].__setitem__("chunks_per_file_mean", 250.0)
        ),
        message="chunks_per_file_mean",
    )
    _rejected(
        _mutated(
            lambda p: p["chunk_trial"].__setitem__("sampled_file_count", 4)
        ),
        message="sampled_file_count",
    )


def test_measured_zero_chunk_trial_is_valid() -> None:
    def _zero(payload: dict[str, Any]) -> None:
        chunk = payload["chunk_trial"]
        chunk["sampled_file_count"] = 1
        chunk["total_chunks"] = 0
        chunk["chunks_per_file_mean"] = 0.0
        chunk["length_chars"] = None
        chunk["token_estimate"].update(
            {
                "total_tokens_lower": 0,
                "total_tokens_estimate": 0,
                "total_tokens_upper": 0,
            }
        )

    validate_document_profile(_mutated(_zero))


def test_file_status_failure_reason_and_metrics_consistency():
    _rejected(
        _mutated(
            lambda p: p["files"][1].__setitem__(
                "metrics", copy.deepcopy(p["files"][0]["metrics"])
            )
        ),
    )
    _rejected(
        _mutated(
            lambda p: p["files"][1].__setitem__("read_status", "skipped")
        ),
        message="failure_reason must describe a skip reason",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][4].__setitem__("read_status", "failed")
        ),
        message="failure_reason must describe a failure reason",
    )
    _rejected(
        _mutated(lambda p: p["files"][0].__setitem__("metrics", None)),
        message="metrics is required",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][0].__setitem__("failure_reason", "other")
        ),
        message="failure_reason must be null",
    )


def test_page_sample_rules():
    _rejected(
        _mutated(
            lambda p: p["files"][0]["page_sample"].__setitem__("positions", [1, 121])
        )
    )
    _rejected(
        _mutated(
            lambda p: p["files"][0]["page_sample"].__setitem__("strategy", "seeded_random")
        ),
        message="seed is required",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][0]["page_sample"].__setitem__("seed", 7)
        ),
        message="seed must be null",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][0]["page_sample"].__setitem__("strategy", "all_pages")
        ),
        message="all_pages",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][3].__setitem__(
                "page_sample", copy.deepcopy(p["files"][0]["page_sample"])
            )
        ),
        message="paginated formats",
    )
    _rejected(
        _mutated(
            lambda p: p["files"][0]["page_sample"].__setitem__("positions", [])
        )
    )


# ---------------------------------------------------------------------------
# Cross-field counts, distribution, sampling and confidence invariants
# ---------------------------------------------------------------------------
def test_counts_distribution_and_sampling_invariants():
    _rejected(
        _mutated(lambda p: p["counts"].__setitem__("succeeded", 2)),
        message="selected must equal succeeded + failed + skipped",
    )
    _rejected(
        _mutated(lambda p: p["counts"].__setitem__("discovered", 2)),
        message="counts.selected must not exceed counts.discovered",
    )
    _rejected(
        _mutated(lambda p: p["sampling"].__setitem__("seed", 1)),
        message="sampling.seed must equal",
    )
    _rejected(
        _mutated(
            lambda p: p["format_distribution"][0].__setitem__("file_count", 3)
        ),
        message="format_distribution file_count",
    )
    _rejected(
        _mutated(
            lambda p: p["format_distribution"][0].__setitem__("total_bytes", 1)
        ),
        message="format_distribution total_bytes",
    )
    _rejected(
        _mutated(
            lambda p: p["format_distribution"].append(
                {"format": "pdf", "file_count": 1, "total_bytes": 0}
            )
        ),
        message="duplicate formats",
    )
    _rejected(
        _mutated(
            lambda p: p["sampling"]["strata"][2].__setitem__("sampled_count", 0)
        ),
    )
    _rejected(
        _mutated(
            lambda p: p["sampling"].__setitem__("sampled_total", 4)
        ),
    )
    _rejected(
        _mutated(
            lambda p: p["sampling"].__setitem__("not_sampled_reasons", [])
        ),
        message="not_sampled_reasons must be non-empty",
    )
    _rejected(
        _mutated(
            lambda p: p["sampling"]["strata"][1].__setitem__("not_sampled_reason", "other")
        ),
        message="not_sampled_reason must be null",
    )
    _rejected(
        _mutated(
            lambda p: p["sampling"]["strata"][0].__setitem__("stratum_id", "office")
        ),
        message="stratum_id values must be unique",
    )
    _rejected(
        _mutated(
            lambda p: p["sampling"].__setitem__("candidate_total", 7)
        ),
    )
    _rejected(
        _mutated(lambda p: p["counts"].__setitem__("selected", 6)),
    )
    _rejected(
        _mutated(
            lambda p: p["sampling"].__setitem__("sampled_total", 6)
        ),
    )


def test_empty_corpus_requires_low_confidence():
    empty = _empty_profile()
    validate_document_profile(empty)
    _rejected(
        _mutated(
            lambda p: p["extrapolation"].__setitem__("confidence", "medium"),
            base=empty,
        ),
        message="confidence must be low when no files were analyzed",
    )


def test_extrapolation_confidence_rules():
    allowed_high = _mutated(
        lambda p: p["extrapolation"].__setitem__("confidence", "high")
    )
    validate_document_profile(allowed_high)

    _rejected(
        _mutated(
            lambda p: (
                p["sample"].__setitem__("representativeness", "temporary_sample"),
                p["extrapolation"].__setitem__("confidence", "high"),
            )
        ),
        message="confidence must be low for temporary or unknown samples",
    )
    _rejected(
        _mutated(
            lambda p: (
                p["sample"].__setitem__("representativeness", "partial_types"),
                p["extrapolation"].__setitem__("confidence", "high"),
            )
        ),
        message="partial types",
    )
    _rejected(
        _mutated(
            lambda p: (
                p["sample"].__setitem__("representativeness", "unknown"),
                p["extrapolation"].__setitem__("confidence", "medium"),
            )
        ),
        message="temporary or unknown samples",
    )


def test_small_sample_cannot_be_high_confidence():
    payload = _empty_profile()
    payload["sample"]["representativeness"] = "covers_main_types"
    payload["counts"] = {
        "discovered": 1,
        "selected": 1,
        "succeeded": 1,
        "failed": 0,
        "skipped": 0,
    }
    payload["format_distribution"] = [
        {"format": "pdf", "file_count": 1, "total_bytes": 8000000}
    ]
    payload["sampling"].update(
        {
            "candidate_total": 1,
            "sampled_total": 1,
            "not_sampled_total": 0,
            "not_sampled_reasons": [],
            "strata": [
                {
                    "stratum_id": "pdf",
                    "stratum_label": "pdf",
                    "candidate_count": 1,
                    "sampled_count": 1,
                    "not_sampled_count": 0,
                    "not_sampled_reason": None,
                }
            ],
        }
    )
    payload["files"] = [copy.deepcopy(_example()["files"][0])]
    payload["chunk_trial"].update(
        {
            "basis": "unknown",
            "sampled_file_count": 0,
            "total_chunks": None,
            "chunks_per_file_mean": None,
            "length_chars": None,
            "token_estimate": None,
        }
    )
    payload["extrapolation"]["coverage"] = {
        "candidate_files": 1,
        "sampled_files": 1,
        "coverage_ratio": 1.0,
    }
    payload["extrapolation"]["confidence"] = "medium"
    validate_document_profile(payload)
    payload["extrapolation"]["confidence"] = "high"
    _rejected(payload, message="fewer than 5 sampled files")


# ---------------------------------------------------------------------------
# Compatibility mapping onto AnalysisResultSummary
# ---------------------------------------------------------------------------
def test_to_analysis_result_summary_maps_example():
    profile = load_document_profile(EXAMPLE_PATH)
    summary = to_analysis_result_summary(profile)
    assert isinstance(summary, AnalysisResultSummary)
    assert summary.file_formats == [
        FileFormat.PDF,
        FileFormat.WORD,
        FileFormat.EXCEL,
        FileFormat.TXT_MARKDOWN,
    ]
    assert summary.languages == [
        Language.CHINESE,
        Language.ENGLISH,
        Language.CHINESE_ENGLISH_MIXED,
    ]
    assert summary.scan_ratio is not None
    assert summary.scan_ratio.value_status.value == "known"
    assert summary.scan_ratio.lower == summary.scan_ratio.upper == 0.0
    assert summary.table_ratio is not None
    assert summary.table_ratio.lower == summary.table_ratio.upper == 100.0
    assert summary.page_count is not None
    assert summary.page_count.lower == summary.page_count.upper == 162
    assert summary.text_density_chars_per_page == pytest.approx(2827.1605)
    assert summary.failed_file_count == 1


def test_to_analysis_result_summary_uses_none_when_data_unknown():
    profile = load_document_profile(EXAMPLE_PATH)
    payload = profile.model_dump(mode="json")
    for record in payload["files"]:
        if record["metrics"] is not None:
            for key in (
                "page_count",
                "text_chars",
                "language_ratio",
                "scan_classification",
                "table_count",
            ):
                record["metrics"][key] = None
            record["metrics"]["page_count_basis"] = "unknown"
            record["metrics"]["sheet_count"] = None
            record["metrics"]["sheet_count_basis"] = "unknown"
            record["metrics"]["slide_count"] = None
            record["metrics"]["slide_count_basis"] = "unknown"
            record["metrics"]["text_density_chars_per_page"] = None
            record["metrics"]["text_density_basis"] = "unknown"
            record["metrics"]["language_basis"] = "unknown"
            record["metrics"]["scan_basis"] = "unknown"
            record["metrics"]["table_count_basis"] = "unknown"
            record["metrics"]["image_count"] = None
            record["metrics"]["image_count_basis"] = "unknown"
            record["metrics"]["has_complex_layout"] = None
            record["metrics"]["complex_layout_basis"] = "unknown"
            record["metrics"]["text_chars_basis"] = "unknown"
            record["page_sample"] = None
    payload["chunk_trial"].update(
        {
            "basis": "unknown",
            "sampled_file_count": 0,
            "total_chunks": None,
            "chunks_per_file_mean": None,
            "length_chars": None,
            "token_estimate": None,
        }
    )
    stripped = validate_document_profile(payload)
    summary = to_analysis_result_summary(stripped)
    assert summary.scan_ratio is None
    assert summary.table_ratio is None
    assert summary.page_count is None
    assert summary.text_density_chars_per_page is None
    assert summary.languages is None
    assert summary.file_formats == [
        FileFormat.PDF,
        FileFormat.WORD,
        FileFormat.EXCEL,
        FileFormat.TXT_MARKDOWN,
    ]
    assert summary.failed_file_count == 1
