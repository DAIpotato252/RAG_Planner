"""Unit tests for stage-5 document profile mapping and workload extrapolation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.core.document_profile_validation import (
    DocumentProfileValidationError,
    parse_document_profile_json,
)
from app.schemas.company_profile import CompanyProfile, Sample
from app.schemas.workload_profile import DocumentAnalysisInput
from app.services.case_loader import load_case_bundle
from app.services.document_analysis import (
    build_completion_status,
    build_document_analysis_input,
    effective_confidence,
    map_measured_summary,
    merge_measured_into_sample,
)
from app.services.workload_profiling import profile_company_profile

EXAMPLE_PATH = (
    Path(__file__).resolve().parents[2]
    / "examples"
    / "document_profiles"
    / "document_profile.example.json"
)


def _example_bytes() -> bytes:
    return EXAMPLE_PATH.read_bytes()


def _example_profile() -> Any:
    return parse_document_profile_json(_example_bytes())


def _case_profile() -> CompanyProfile:
    return load_case_bundle("case_01_low_risk_low_load_low_budget").variants[0].input


def test_example_profile_maps_measured_summary_and_completion_status() -> None:
    profile = _example_profile()

    summary = map_measured_summary(profile)
    assert summary["file_formats"] == ["pdf", "word", "excel", "txt_markdown"]
    assert summary["languages"] == ["chinese", "english", "chinese_english_mixed"]
    assert summary["failed_file_count"] == 1
    assert summary["page_count"]["value_status"] == "known"
    assert summary["page_count"]["lower"] == 162
    assert summary["page_count"]["upper"] == 162
    assert summary["scan_ratio"]["unit"] == "percent"
    assert summary["table_ratio"]["unit"] == "percent"
    assert summary["text_density_chars_per_page"] == pytest.approx(2827.1605)

    completion = build_completion_status(profile)
    assert completion["overall_status"] == "partial_failure"
    assert completion["completion_status"] == "partial_failure"
    assert completion["selected_files"] == 5
    assert completion["succeeded_files"] == 3
    assert completion["failed_files"] == 1
    assert completion["skipped_files"] == 1
    assert completion["failed_file_count"] == 1
    assert completion["warnings_count"] == 2
    assert completion["limitations_count"] == 2
    # Failures pull the effective confidence down rather than reporting the
    # profile's extrapolation confidence verbatim.
    assert completion["confidence"] == "medium"
    assert effective_confidence(profile) == "medium"

    analysis_input = build_document_analysis_input(profile)
    assert analysis_input.analysis_id == "analysis-20261215-0001"
    assert analysis_input.analysis_trace_id == "trace-stage5-example-0001"
    assert analysis_input.counts.selected == 5
    assert analysis_input.counts.succeeded == 3
    assert analysis_input.counts.failed == 1
    assert analysis_input.counts.skipped == 1
    assert analysis_input.coverage_ratio == pytest.approx(0.8333)
    assert analysis_input.chunk_trial.total_chunks == 900
    assert analysis_input.chunk_trial.sampled_file_count == 3
    assert analysis_input.sample_successful_files == 3
    assert analysis_input.sample_text_chars == pytest.approx(513000.0)
    assert analysis_input.sample_page_count == 162
    assert analysis_input.language_key == "chinese_english_mixed"
    assert analysis_input.analyzer_formula_id == "doc_profile_volume_extrapolation"
    assert analysis_input.analyzer_formula_version == "1.0.0"


def test_merge_measured_preserves_manual_estimate_and_sanitized_source() -> None:
    profile = _example_profile()
    manual = {
        "page_count": {
            "value_status": "known",
            "preset": None,
            "lower": 20,
            "upper": 30,
            "lower_inclusive": True,
            "upper_inclusive": True,
            "unit": "pages",
        },
        "failed_file_count": 3,
    }
    existing_sample = {
        "sample_provided": "import_later",
        "sample_representativeness": None,
        "sample_source": None,
        "sample_selection_method": None,
        "local_processing_acknowledged": None,
        "external_analysis_authorized": "unknown",
        "analysis_result_confirmation": {
            "confirmed": False,
            "measured": None,
            "manual_estimate": manual,
        },
    }

    merged, measured, manual_preserved = merge_measured_into_sample(existing_sample, profile)

    assert manual_preserved is True
    assert measured == map_measured_summary(profile)
    assert merged["sample_provided"] == "import_now"
    assert merged["sample_source"] == {
        "selection_mode": "directory",
        "path": "kb_docs_sample",
    }
    assert "/" not in merged["sample_source"]["path"]
    assert "\\" not in merged["sample_source"]["path"]
    assert merged["sample_representativeness"] == "covers_main_types"
    assert merged["sample_selection_method"] == "stratified_sampling"
    assert merged["local_processing_acknowledged"] is True
    assert merged["external_analysis_authorized"] == "unknown"
    confirmation = merged["analysis_result_confirmation"]
    assert confirmation["confirmed"] is True
    assert confirmation["measured"] == measured
    assert confirmation["manual_estimate"] == manual
    # The merged sample must pass the existing stage-1..4 Sample contract.
    validated = Sample.model_validate(merged)
    assert validated.analysis_result_confirmation is not None
    assert validated.analysis_result_confirmation.manual_estimate is not None
    assert validated.analysis_result_confirmation.measured is not None
    assert validated.analysis_result_confirmation.measured.failed_file_count == 1


def test_merge_without_existing_confirmation_reports_not_preserved() -> None:
    profile = _example_profile()
    merged, measured, manual_preserved = merge_measured_into_sample(
        {"external_analysis_authorized": "unknown"}, profile
    )
    assert manual_preserved is False
    assert merged["analysis_result_confirmation"].get("manual_estimate") is None
    assert merged["analysis_result_confirmation"]["measured"] == measured
    assert merged["sample_provided"] == "import_now"
    assert merged["local_processing_acknowledged"] is True
    Sample.model_validate(merged)


def test_workload_document_analysis_block_is_additive_and_traceable() -> None:
    company = _case_profile()
    analysis_input = build_document_analysis_input(_example_profile())

    without = profile_company_profile(
        company, snapshot_id="snapshot-input-1", trace_id=company.trace_id
    ).model_dump(mode="json")
    with_analysis = profile_company_profile(
        company,
        snapshot_id="snapshot-input-1",
        trace_id=company.trace_id,
        document_analysis=analysis_input,
    ).model_dump(mode="json")

    # Old callers see no new block and the manual documents block is unchanged.
    assert without.get("document_analysis") is None
    assert with_analysis["documents"] == without["documents"]

    block = with_analysis["document_analysis"]
    assert block is not None
    assert block["analysis_id"] == "analysis-20261215-0001"
    assert block["analysis_trace_id"] == "trace-stage5-example-0001"
    assert block["snapshot_id"] == "snapshot-input-1"
    assert block["trace_id"] == company.trace_id
    assert block["analyzer_formula_id"] == "doc_profile_volume_extrapolation"
    assert block["analyzer_formula_version"] == "1.0.0"
    assert block["completion_status"] == "partial_failure"
    assert block["confidence"] == "medium"
    assert block["coverage_ratio"] == pytest.approx(0.8333)

    metrics = {
        "chunk_count": "chunks",
        "token_count": "tokens",
        "text_characters": "chars",
        "vector_raw_storage_bytes": "bytes",
        "metadata_storage_bytes": "bytes",
        "index_storage_bytes": "bytes",
        "total_storage_bytes": "bytes",
    }
    for metric, unit in metrics.items():
        estimate = block[metric]
        assert estimate["metric"] == metric
        assert estimate["value_status"] == "known"
        assert estimate["unit"] == unit
        assert estimate["source"] == "extrapolated"
        assert estimate["formula_id"].startswith("doc_analysis_")
        assert estimate["formula_id"].endswith("_extrapolation_v1")
        assert estimate["formula_version"] == "1.1.0"
        assert estimate["snapshot_id"] == "snapshot-input-1"
        assert estimate["trace_id"] == company.trace_id
        assert estimate["confidence"] == "medium"
        value_range = estimate["value_range"]
        assert value_range is not None
        assert value_range["lower"] <= value_range["upper"]
        assert value_range["lower_inclusive"] is True
        assert value_range["upper_inclusive"] is True
        assert estimate["assumptions"]
        assert any("analysis_id=analysis-20261215-0001" in item for item in estimate["assumptions"])
        assert any("extrapolated" in item and "manual" in item for item in estimate["assumptions"])
        paths = {item["field_path"] for item in estimate["input_fields"]}
        assert "document_analysis.analysis_id" in paths
        assert "document_analysis.counts.failed" in paths
        # Extrapolated sources never reuse manual/measured labels.
        assert {item["source"] for item in estimate["input_fields"]} <= {
            "measured",
            "extrapolated",
            "derived",
        }

    # Every metric has a deliberately widened range, not a single fake value.
    for metric in ("chunk_count", "token_count", "total_storage_bytes"):
        span = block[metric]["value_range"]
        assert span["upper"] > span["lower"]


def test_failure_heavy_analysis_returns_unknown_instead_of_precise_numbers() -> None:
    company = _case_profile()
    base = build_document_analysis_input(_example_profile())
    degraded: DocumentAnalysisInput = base.model_copy(
        update={
            "counts": base.counts.model_copy(
                update={"selected": 5, "succeeded": 1, "failed": 4}
            ),
            "sample_successful_files": 1,
            "chunk_trial": base.chunk_trial.model_copy(update={"sampled_file_count": 1}),
            "coverage_ratio": 0.1,
            "confidence": "low",
        }
    )

    baseline = profile_company_profile(
        company,
        snapshot_id="snapshot-input-2",
        trace_id=company.trace_id,
    ).model_dump(mode="json")
    result = profile_company_profile(
        company,
        snapshot_id="snapshot-input-2",
        trace_id=company.trace_id,
        document_analysis=degraded,
    ).model_dump(mode="json")
    block = result["document_analysis"]
    assert block["confidence"] == "low"
    assert block["completion_status"] == "partial_failure"
    for metric in ("chunk_count", "token_count", "index_storage_bytes", "total_storage_bytes"):
        estimate = block[metric]
        assert estimate["value_status"] == "unknown"
        assert estimate["value_range"] is None
        assert estimate["source"] == "extrapolated"
        assert estimate["confidence"] == "low"
        assert estimate["snapshot_id"] == "snapshot-input-2"
        assert estimate["trace_id"] == company.trace_id
        assert estimate["assumptions"]
    # The old manual documents estimates are not replaced by unknown values.
    assert result["documents"] == baseline["documents"]


def test_unusable_chunk_trial_keeps_chunk_and_token_unknown() -> None:
    company = _case_profile()
    base = build_document_analysis_input(_example_profile())
    unmeasured = base.model_copy(
        update={
            "chunk_trial": base.chunk_trial.model_copy(
                update={"basis": "unknown", "total_chunks": None, "token_estimate": None}
            ),
        }
    )
    result = profile_company_profile(
        company,
        snapshot_id="snapshot-input-3",
        trace_id=company.trace_id,
        document_analysis=unmeasured,
    ).model_dump(mode="json")
    block = result["document_analysis"]
    assert block["chunk_count"]["value_status"] == "unknown"
    assert block["token_count"]["value_status"] == "unknown"
    assert block["index_storage_bytes"]["value_status"] == "unknown"
    assert block["total_storage_bytes"]["value_status"] == "unknown"


def test_malicious_json_depth_is_rejected_with_a_validation_error() -> None:
    deep = ("[" * 5000 + "]" * 5000).encode("utf-8")
    deep_profile = ('{"nested":' * 200 + "0" + "}" * 200).encode("utf-8")
    for payload in (deep, deep_profile):
        with pytest.raises(DocumentProfileValidationError):
            parse_document_profile_json(payload, max_bytes=100_000)


def test_nan_and_unknown_fields_are_rejected_in_raw_profile_json() -> None:
    raw = _example_bytes().decode("utf-8")
    baseline = json.loads(raw)
    unknown = dict(baseline)
    unknown["unexpected_key"] = "SECRET-VALUE-NOT-ECHOED"
    with pytest.raises(DocumentProfileValidationError) as unknown_exc:
        parse_document_profile_json(
            json.dumps(unknown, ensure_ascii=False).encode("utf-8"), max_bytes=1_000_000
        )
    assert "SECRET-VALUE-NOT-ECHOED" not in json.dumps(
        unknown_exc.value.to_dict(), ensure_ascii=False
    )

    nan_text = raw.replace('"coverage_ratio": 0.8333', '"coverage_ratio": NaN')
    assert nan_text != raw
    with pytest.raises(DocumentProfileValidationError):
        parse_document_profile_json(nan_text.encode("utf-8"), max_bytes=1_000_000)

    infinity_text = raw.replace('"coverage_ratio": 0.8333', '"coverage_ratio": Infinity')
    with pytest.raises(DocumentProfileValidationError):
        parse_document_profile_json(infinity_text.encode("utf-8"), max_bytes=1_000_000)
