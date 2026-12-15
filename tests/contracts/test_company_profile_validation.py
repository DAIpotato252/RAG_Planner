"""Structural contract tests for CompanyProfile (appendix A.2-A.8).

Covers strict typing, tri-state semantics, conditional fields, "other" texts,
range normalisation/unit conversion, device groups, budget/preference rules
and round-trip stability.  Semantic conflicts live in
``test_company_profile_assessment.py``; schema export in
``test_company_profile_schema.py``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.company_profile import (
    CompanyProfile,
    DocumentSizeRange,
    MemoryTotalRange,
    MonthlyBudgetRange,
    OneTimeBudgetRange,
    ShareRatioRange,
    StorageCapacityRange,
)
from app.schemas.common import MoneyRange

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "profiles"
MINIMAL = json.loads((FIXTURES / "minimal.json").read_text(encoding="utf-8"))
FULL = json.loads((FIXTURES / "full.json").read_text(encoding="utf-8"))


def minimal() -> dict:
    return copy.deepcopy(MINIMAL)


def full() -> dict:
    return copy.deepcopy(FULL)


def parse(data: dict) -> CompanyProfile:
    return CompanyProfile.model_validate(data)


def invalid(data: dict, loc_contains=None) -> ValidationError:
    with pytest.raises(ValidationError) as exc:
        CompanyProfile.model_validate(data)
    if loc_contains is not None:
        locs = [tuple(err["loc"]) for err in exc.value.errors()]
        prefix = tuple(loc_contains)
        assert any(loc[: len(prefix)] == prefix for loc in locs), locs
    return exc.value


TRISTATE_PATHS = [
    ("security", "raw_documents_egress_allowed"),
    ("security", "retrieval_chunks_egress_allowed"),
    ("security", "user_query_egress_allowed"),
    ("security", "model_output_egress_allowed"),
    ("security", "must_acl_prefilter"),
    ("security", "must_provide_citation"),
    ("security", "must_retain_audit"),
    ("security", "must_human_review"),
    ("security", "needs_realtime_business_systems"),
    ("workload", "has_access_logs"),
    ("budget_preferences", "budget_is_hard_cap"),
    ("sample", "external_analysis_authorized"),
]


def set_tristate(data: dict, group: str, field: str, value) -> dict:
    """Set one tri-state and satisfy sibling requirements that its value implies."""
    data[group][field] = value
    if field == "needs_realtime_business_systems" and value is True:
        data["security"]["business_system_types"] = ["erp"]
    if field == "external_analysis_authorized":
        if value is True:
            data["sample"]["external_analysis_authorization_details"] = (
                "仅用于离线样本统计的已批准外部服务"
            )
        else:
            data["sample"].pop("external_analysis_authorization_details", None)
    return data


# ===========================================================================
# Fixtures and round-trip
# ===========================================================================
@pytest.mark.parametrize("raw", [MINIMAL, FULL], ids=["minimal", "full"])
def test_fixture_is_valid_and_roundtrips_stably(raw):
    profile = parse(raw)
    dumped = profile.model_dump(mode="json")
    # JSON text input (strict JSON mode) accepts the fixture too.
    assert CompanyProfile.model_validate_json(
        json.dumps(raw, ensure_ascii=False)
    ).model_dump(mode="json") == dumped
    # Re-validating the normalised dump is a fixed point.
    again = parse(json.loads(json.dumps(dumped, ensure_ascii=False)))
    assert again.model_dump(mode="json") == dumped
    # Repeated validation of the same input produces identical output.
    assert parse(raw).model_dump(mode="json") == dumped


def test_minimal_fixture_omits_non_basis_ranges_and_conditional_fields():
    profile = parse(MINIMAL)
    assert profile.documents.scale_basis.value == "total_size"
    assert profile.documents.file_count_range is None
    assert profile.documents.page_count_range is None
    assert profile.deployment.device_path.value == "unknown"
    assert profile.deployment.servers is None
    assert profile.sample.sample_provided is None
    assert profile.project.existing_rag_system is None


def test_full_fixture_covers_every_step_and_device_variant():
    profile = parse(FULL)
    assert profile.project.existing_rag_system is not None
    assert profile.workload.working_days.value == "custom_calendar"
    assert profile.workload.peak_hours is not None
    assert profile.deployment.servers is not None
    types = {server.server_type.value for server in profile.deployment.servers}
    assert {"general_x86", "arm"} <= types
    modes = {server.gpu.mode.value for server in profile.deployment.servers}
    assert {"catalog", "custom"} <= modes
    assert profile.budget_preferences.preference_ranking.order is not None
    assert profile.sample.sample_provided.value == "import_now"


# ===========================================================================
# Tri-state
# ===========================================================================
@pytest.mark.parametrize("group,field", TRISTATE_PATHS)
def test_tristate_accepts_only_bool_or_exact_unknown(group, field):
    for value in (True, False, "unknown"):
        data = set_tristate(minimal(), group, field, value)
        profile = parse(data)
        assert getattr(getattr(profile, group), field) == value


@pytest.mark.parametrize("group,field", TRISTATE_PATHS)
@pytest.mark.parametrize(
    "value", ["true", "false", "yes", "no", "True", "Unknown", 1, 0, None, [], {}]
)
def test_tristate_rejects_coerced_or_other_values(group, field, value):
    data = minimal()
    data[group][field] = value
    invalid(data, (group, field))


MISSING_REQUIRED_SAFETY = [
    ("security", "raw_documents_egress_allowed"),
    ("security", "retrieval_chunks_egress_allowed"),
    ("security", "user_query_egress_allowed"),
    ("security", "model_output_egress_allowed"),
    ("security", "external_service_permission"),
    ("security", "must_acl_prefilter"),
    ("security", "must_provide_citation"),
    ("security", "must_retain_audit"),
    ("security", "must_human_review"),
    ("security", "needs_realtime_business_systems"),
    ("workload", "has_access_logs"),
    ("budget_preferences", "budget_is_hard_cap"),
    ("sample", "external_analysis_authorized"),
]


@pytest.mark.parametrize("group,field", MISSING_REQUIRED_SAFETY)
def test_missing_safety_field_is_rejected_never_defaulted(group, field):
    data = minimal()
    del data[group][field]
    invalid(data, (group, field))


def test_missing_external_service_permission_is_not_treated_as_allowed():
    data = minimal()
    del data["security"]["external_service_permission"]
    invalid(data, ("security", "external_service_permission"))


# ===========================================================================
# Envelope, required groups, extra fields, enums
# ===========================================================================
@pytest.mark.parametrize(
    "group",
    ["project", "documents", "workload", "security", "deployment", "budget_preferences", "sample"],
)
def test_missing_top_level_group_rejected(group):
    data = minimal()
    del data[group]
    invalid(data, (group,))


@pytest.mark.parametrize(
    "path,value",
    [
        (("project", "industry"), "aerospace"),
        (("project", "launch_goal"), "go_live_next_week"),
        (("documents", "scale_basis"), "word_count"),
        (("documents", "update_frequency"), "yearly"),
        (("documents", "retention_period"), "forever"),
        (("workload", "working_days"), "weekend_only"),
        (("workload", "main_usage_periods"), "lunch_peak"),
        (("workload", "request_concentration"), "extreme"),
        (("workload", "latency_metric"), "throughput"),
        (("workload", "answer_length"), "very_long"),
        (("security", "data_sensitivity"), "top_secret"),
        (("security", "acl_granularity"), "team"),
        (("security", "acceptable_error_risk"), "zero"),
        (("security", "personal_data_involved"), "yes"),
        (("deployment", "deployment_mode"), "mainframe"),
        (("deployment", "device_path"), "rent"),
        (("budget_preferences", "ops_staff"), "ten"),
        (("budget_preferences", "acceptable_complexity"), "extreme"),
    ],
)
def test_unknown_enum_values_are_rejected(path, value):
    data = minimal()
    data[path[0]][path[1]] = value
    invalid(data)


def test_unknown_list_members_are_rejected():
    data = minimal()
    data["project"]["main_scenarios"] = ["internal_knowledge_qa", "telepathy"]
    invalid(data)
    data = minimal()
    data["documents"]["file_formats"] = ["pdf", "docx"]
    invalid(data)
    data = minimal()
    data["budget_preferences"]["ops_capabilities"] = ["linux", "windows"]
    invalid(data)


def test_extra_fields_are_forbidden_everywhere():
    data = minimal()
    data["unexpected"] = 1
    invalid(data, ("unexpected",))
    data = minimal()
    data["security"]["extra_flag"] = True
    invalid(data, ("security", "extra_flag"))
    data = minimal()
    data["documents"]["document_total_size"]["extra"] = 1
    invalid(data)
    data = minimal()
    data["project"]["project_name"] = "试点"
    data["project"]["default_allow"] = True
    invalid(data, ("project", "default_allow"))


@pytest.mark.parametrize(
    "trace_id",
    ["a", "trace_abc-1.2", "A" + "b" * 127],
)
def test_trace_id_accepts_url_safe_values(trace_id):
    data = minimal()
    data["trace_id"] = trace_id
    assert parse(data).trace_id == trace_id


@pytest.mark.parametrize(
    "trace_id",
    ["", "has space", "slash/value", "中文标识", "a" * 129, "-leading", ".leading", "a:b", "a+b"],
)
def test_trace_id_rejects_unsafe_values(trace_id):
    data = minimal()
    data["trace_id"] = trace_id
    invalid(data, ("trace_id",))


def test_created_at_requires_timezone_and_normalises_to_utc():
    data = minimal()
    data["created_at"] = "2026-12-15T10:30:00+08:00"
    profile = parse(data)
    assert profile.created_at.utcoffset().total_seconds() == 0
    assert profile.model_dump(mode="json")["created_at"] == "2026-12-15T02:30:00Z"
    for bad in ("2026-12-15T02:30:00", "2026-12-15", "15/12/2026 02:30", "not-a-date"):
        data = minimal()
        data["created_at"] = bad
        invalid(data, ("created_at",))


def test_schema_version_is_pinned():
    data = minimal()
    data["schema_version"] = "2.0.0"
    invalid(data, ("schema_version",))


@pytest.mark.parametrize(
    "versions",
    [{}, {"Bad Key": "1.0.0"}, {"contract": ""}, {"contract": 1}, {"contract": "v1 with space"}, []],
)
def test_source_versions_are_strict(versions):
    data = minimal()
    data["source_versions"] = versions
    invalid(data, ("source_versions",))


def test_assumptions_are_unique_texts():
    data = minimal()
    data["assumptions"] = ["同一假设", "同一假设"]
    invalid(data, ("assumptions",))
    data = minimal()
    data["assumptions"] = ["   "]
    invalid(data, ("assumptions",))
    data = minimal()
    data["assumptions"] = None
    invalid(data, ("assumptions",))
    data = minimal()
    data["assumptions"] = ["假设一", "假设二"]
    assert parse(data).assumptions == ["假设一", "假设二"]


@pytest.mark.parametrize("confidence", ["very_high", "", 1, None])
def test_confidence_enum_is_strict(confidence):
    data = minimal()
    data["confidence"] = confidence
    invalid(data, ("confidence",))


# ===========================================================================
# Project (A.2)
# ===========================================================================
def test_project_name_is_stripped_and_bounded():
    data = minimal()
    data["project"]["project_name"] = "  制度问答试点  "
    assert parse(data).project.project_name == "制度问答试点"
    data = minimal()
    data["project"]["project_name"] = "   "
    invalid(data, ("project", "project_name"))
    data = minimal()
    data["project"]["project_name"] = "长" * 101
    invalid(data, ("project", "project_name"))


def test_projects_other_texts_are_conditionally_required_and_verbatim():
    data = minimal()
    data["project"]["industry"] = "other"
    invalid(data, ("project",))
    data["project"]["industry_other"] = "  "
    invalid(data, ("project",))
    text = "<script>alert('industry')</script>"
    data["project"]["industry_other"] = text
    profile = parse(data)
    assert profile.project.industry_other == text  # stored verbatim, not HTML-escaped

    data = minimal()
    data["project"]["industry_other"] = "多余的补充"
    invalid(data, ("project",))

    data = minimal()
    data["project"]["main_scenarios"] = ["internal_knowledge_qa", "other"]
    invalid(data, ("project",))
    data["project"]["main_scenarios_other"] = "售后工单辅助检索"
    assert parse(data).project.main_scenarios_other == "售后工单辅助检索"


def test_project_multiselects_are_non_empty_and_unique():
    data = minimal()
    data["project"]["main_scenarios"] = []
    invalid(data, ("project", "main_scenarios"))
    data = minimal()
    data["project"]["main_scenarios"] = ["internal_knowledge_qa", "internal_knowledge_qa"]
    invalid(data, ("project", "main_scenarios"))
    data = minimal()
    data["project"]["query_types"] = ["static_doc_qa", "static_doc_qa"]
    invalid(data, ("project", "query_types"))
    data = minimal()
    data["project"]["user_groups"] = []
    invalid(data, ("project", "user_groups"))


def test_existing_rag_system_only_with_modernization_goal():
    data = minimal()
    data["project"]["launch_goal"] = "existing_system_modernization"
    invalid(data, ("project",))
    data["project"]["existing_rag_system"] = "full_rag"
    assert parse(data).project.existing_rag_system.value == "full_rag"

    data = minimal()
    data["project"]["existing_rag_system"] = "keyword_search"
    invalid(data, ("project",))


# ===========================================================================
# Documents (A.3): conditionals, "other", ranges, normalisation
# ===========================================================================
def test_documents_scale_basis_controls_required_size_range():
    data = minimal()
    data["documents"]["scale_basis"] = "file_count"
    data["documents"].pop("document_total_size")
    invalid(data, ("documents",))
    data["documents"]["file_count_range"] = {
        "value_status": "known",
        "preset": "1000_to_10000",
        "unit": "files",
    }
    assert parse(data).documents.file_count_range.upper == 10000

    data = minimal()
    data["documents"]["scale_basis"] = "page_count"
    data["documents"].pop("document_total_size")
    invalid(data, ("documents",))
    data["documents"]["page_count_range"] = {
        "value_status": "known",
        "preset": "10k_to_100k",
        "unit": "pages",
    }
    assert parse(data).documents.page_count_range.lower == 10000

    # Ranges for non-basis dimensions are optional; omitting them is fine.
    data = minimal()
    data["documents"].pop("document_total_size")
    data["documents"]["scale_basis"] = "unknown"
    assert parse(data).documents.document_total_size is None

    # The basis range is still required when the basis is known.
    data = minimal()
    data["documents"].pop("document_total_size")
    invalid(data, ("documents",))


def test_documents_other_texts_and_blank_rejection():
    data = minimal()
    data["documents"]["file_formats"] = ["pdf", "other"]
    invalid(data, ("documents",))
    data["documents"]["file_formats_other"] = "   "
    invalid(data, ("documents",))
    data["documents"]["file_formats_other"] = "OFD 版式文件"
    assert parse(data).documents.file_formats_other == "OFD 版式文件"

    data = minimal()
    data["documents"]["file_formats_other"] = "OFD"
    invalid(data, ("documents",))

    data = minimal()
    data["documents"]["languages"] = ["chinese", "other"]
    invalid(data, ("documents",))
    data["documents"]["languages_other"] = "日文"
    assert parse(data).documents.languages_other == "日文"


def test_update_frequency_mixed_details_are_optional_and_conditional():
    data = minimal()
    data["documents"]["update_frequency"] = "mixed"
    # Appendix A.3: details are an optional supplement when updates are mixed.
    assert parse(data).documents.update_frequency_details is None
    data["documents"]["update_frequency_details"] = ["制度按季度修订"]
    assert parse(data).documents.update_frequency_details == ["制度按季度修订"]
    data = minimal()
    data["documents"]["update_frequency_details"] = ["多余的说明"]
    invalid(data, ("documents",))


def test_retention_custom_requires_years_range_only_when_custom():
    data = minimal()
    data["documents"]["retention_period"] = "custom"
    invalid(data, ("documents",))
    data["documents"]["retention_custom_years"] = {
        "value_status": "known",
        "lower": 3,
        "upper": 7,
        "unit": "years",
    }
    rng = parse(data).documents.retention_custom_years
    assert (rng.lower, rng.upper, rng.lower_inclusive, rng.upper_inclusive) == (3, 7, True, True)

    data = minimal()
    data["documents"]["retention_custom_years"] = {
        "value_status": "known",
        "lower": 3,
        "upper": 7,
        "unit": "years",
    }
    invalid(data, ("documents",))

    data = minimal()
    data["documents"]["retention_period"] = "custom"
    data["documents"]["retention_custom_years"] = {
        "value_status": "known",
        "preset": "long_term",
        "unit": "years",
    }
    invalid(data, ("documents",))


DOCUMENT_SIZE_PRESETS = [
    ("lt_1gb", 0, 1, False, False),
    ("1_to_10gb", 1, 10, True, True),
    ("10_to_100gb", 10, 100, True, True),
    ("100gb_to_1tb", 100, 1024, True, True),  # 1 TB = 1024 GB
    ("1_to_10tb", 1024, 10240, True, True),
    ("gt_10tb", 10240, None, False, False),
]


@pytest.mark.parametrize("preset,lower,upper,li,ui", DOCUMENT_SIZE_PRESETS)
def test_document_size_presets_normalise_units_and_bounds(preset, lower, upper, li, ui):
    data = minimal()
    data["documents"]["document_total_size"] = {
        "value_status": "known",
        "preset": preset,
        "unit": "GB",
    }
    rng = parse(data).documents.document_total_size
    assert (rng.lower, rng.upper, rng.lower_inclusive, rng.upper_inclusive) == (
        lower,
        upper,
        li,
        ui,
    )
    assert rng.preset == preset
    assert rng.unit == "GB"


@pytest.mark.parametrize(
    "cls,preset,lower,upper",
    [
        (MemoryTotalRange, "32gb", 32, 32),
        (MemoryTotalRange, "512gb", 512, 512),
        (MemoryTotalRange, "1tb", 1024, 1024),
        (MemoryTotalRange, "2tb", 2048, 2048),
        (StorageCapacityRange, "lt_1tb", 0, 1),
        (StorageCapacityRange, "16_to_64tb", 16, 64),
        (StorageCapacityRange, "gt_64tb", 64, None),
        (ShareRatioRange, "almost_none", 0, 5),
        (ShareRatioRange, "most", 80, 100),
        (OneTimeBudgetRange, "50k_to_200k", 50000, 200000),
        (OneTimeBudgetRange, "lt_50k", 0, 50000),
        (MonthlyBudgetRange, "5k_to_20k", 5000, 20000),
        (MonthlyBudgetRange, "gt_200k", 200000, None),
    ],
)
def test_other_range_presets_normalise_bounds(cls, preset, lower, upper):
    unit = cls.model_fields["unit"].annotation.__args__[0]
    payload = {"value_status": "known", "preset": preset, "unit": unit}
    if issubclass(cls, MoneyRange):
        payload["currency"] = {"code": "CNY"}
    rng = cls.model_validate(payload)
    assert (rng.lower, rng.upper) == (lower, upper)
    assert rng.preset == preset


def test_preset_must_match_supplied_bounds_and_exist():
    data = minimal()
    data["documents"]["document_total_size"] = {
        "value_status": "known",
        "preset": "1_to_10gb",
        "lower": 2,
        "upper": 10,
        "unit": "GB",
    }
    invalid(data, ("documents", "document_total_size"))
    data = minimal()
    data["documents"]["document_total_size"] = {
        "value_status": "known",
        "preset": "1_to_10gb",
        "lower_inclusive": False,
        "unit": "GB",
    }
    invalid(data, ("documents", "document_total_size"))
    data = minimal()
    data["documents"]["document_total_size"] = {
        "value_status": "known",
        "preset": "huge",
        "unit": "GB",
    }
    invalid(data, ("documents", "document_total_size"))


def test_custom_range_inclusive_defaults_and_open_ended():
    data = minimal()
    data["documents"]["document_total_size"] = {
        "value_status": "known",
        "lower": 50,
        "unit": "GB",
    }
    rng = parse(data).documents.document_total_size
    assert (rng.lower, rng.lower_inclusive, rng.upper, rng.upper_inclusive) == (50, True, None, False)

    data = minimal()
    data["documents"]["document_total_size"] = {
        "value_status": "known",
        "upper": 200,
        "upper_inclusive": False,
        "unit": "GB",
    }
    rng = parse(data).documents.document_total_size
    assert (rng.lower, rng.lower_inclusive, rng.upper, rng.upper_inclusive) == (None, False, 200, False)


def test_range_unknown_clears_bounds_and_flags():
    # file_count_range is not the basis dimension (scale_basis=total_size), so it
    # may be explicitly unknown.
    data = minimal()
    data["documents"]["file_count_range"] = {"value_status": "unknown", "unit": "files"}
    rng = parse(data).documents.file_count_range
    assert rng.value_status.value == "unknown"
    assert (rng.preset, rng.lower, rng.upper) == (None, None, None)
    assert (rng.lower_inclusive, rng.upper_inclusive) == (False, False)

    data = minimal()
    data["documents"]["file_count_range"] = {
        "value_status": "unknown",
        "lower": 1,
        "unit": "files",
    }
    invalid(data, ("documents", "file_count_range"))
    data = minimal()
    data["documents"]["file_count_range"] = {
        "value_status": "unknown",
        "preset": "100_to_1000",
        "unit": "files",
    }
    invalid(data, ("documents", "file_count_range"))


@pytest.mark.parametrize(
    "payload",
    [
        {"value_status": "known", "unit": "GB"},  # known without any bound
        {"value_status": "known", "lower": 10, "upper": 5, "unit": "GB"},  # inverted
        {"value_status": "known", "lower": -1, "upper": 5, "unit": "GB"},  # negative
        {"value_status": "known", "lower": 0, "upper": 5, "unit": "GB"},  # zero not allowed
        {"value_status": "known", "lower": 5, "upper": 5, "upper_inclusive": False, "unit": "GB"},
        {"value_status": "known", "lower": float("nan"), "unit": "GB"},
        {"value_status": "known", "upper": float("inf"), "unit": "GB"},
        {"value_status": "known", "lower": 1, "upper": 2, "unit": "TB"},  # invalid unit
        {"value_status": "known", "lower": 1, "upper": 2, "unit": "GB", "extra": 1},
        {"value_status": "maybe", "lower": 1, "unit": "GB"},
        {"lower": 1, "unit": "GB"},
        {"value_status": "known", "lower": "1", "upper": 2, "unit": "GB"},
    ],
)
def test_invalid_ranges_are_rejected(payload):
    data = minimal()
    data["documents"]["document_total_size"] = payload
    invalid(data, ("documents", "document_total_size"))


def test_zero_lower_bound_allowed_as_open_interval_for_positive_ranges():
    data = minimal()
    data["documents"]["document_total_size"] = {
        "value_status": "known",
        "lower": 0,
        "lower_inclusive": False,
        "upper": 5,
        "unit": "GB",
    }
    rng = parse(data).documents.document_total_size
    assert (rng.lower, rng.lower_inclusive, rng.upper, rng.upper_inclusive) == (0, False, 5, True)

    data = minimal()
    data["workload"]["daily_active_users"] = {
        "value_status": "known",
        "lower": 0,
        "upper": 10,
        "unit": "people",
    }
    rng = parse(data).workload.daily_active_users
    assert (rng.lower, rng.lower_inclusive) == (0, True)


def test_null_bound_with_inclusive_true_is_rejected():
    data = minimal()
    data["documents"]["document_total_size"] = {
        "value_status": "known",
        "upper": 5,
        "lower_inclusive": True,
        "unit": "GB",
    }
    invalid(data, ("documents", "document_total_size"))


def test_count_ranges_use_integers_not_floats_or_booleans():
    data = minimal()
    data["workload"]["daily_active_users"] = {
        "value_status": "known",
        "lower": 1.5,
        "upper": 10,
        "unit": "people",
    }
    invalid(data, ("workload", "daily_active_users"))
    data = minimal()
    data["workload"]["daily_active_users"] = {
        "value_status": "known",
        "lower": True,
        "upper": 10,
        "unit": "people",
    }
    invalid(data, ("workload", "daily_active_users"))


def test_share_ratio_is_bounded_to_100_percent():
    data = minimal()
    data["documents"]["scan_ratio"] = {
        "value_status": "known",
        "lower": 101,
        "upper": 150,
        "unit": "percent",
    }
    invalid(data, ("documents", "scan_ratio"))


def test_storage_lt_1tb_preset_is_valid_regression():
    # Regression: preset [0,1) must use lower_inclusive=false for positive-only fields.
    rng = StorageCapacityRange.model_validate(
        {"value_status": "known", "preset": "lt_1tb", "unit": "TB"}
    )
    assert (rng.lower, rng.upper, rng.lower_inclusive, rng.upper_inclusive) == (0, 1, False, False)


# ===========================================================================
# Workload (A.4)
# ===========================================================================
def test_working_days_custom_and_usage_periods_conditionals():
    data = minimal()
    data["workload"]["working_days"] = "custom_calendar"
    invalid(data, ("workload",))
    data["workload"]["working_days_custom"] = "周一至周六"
    assert parse(data).workload.working_days_custom == "周一至周六"
    data = minimal()
    data["workload"]["working_days_custom"] = "多余的日历"
    invalid(data, ("workload",))

    data = minimal()
    data["workload"]["main_usage_periods"] = "fixed_work_hours"
    invalid(data, ("workload",))
    data["workload"]["fixed_periods"] = [
        {"start": "08:30", "end": "12:00"},
        {"start": "22:00", "end": "02:00"},
    ]
    windows = parse(data).workload.fixed_periods
    assert len(windows) == 2
    assert (windows[1].start, windows[1].end) == ("22:00", "02:00")

    data = minimal()
    data["workload"]["fixed_periods"] = [{"start": "08:30", "end": "12:00"}]
    invalid(data, ("workload",))

    data = minimal()
    data["workload"]["main_usage_periods"] = "clear_peak"
    invalid(data, ("workload",))
    data["workload"]["peak_hours"] = {"start": "14:00", "duration_hours": 2}
    peak = parse(data).workload.peak_hours
    assert (peak.start, peak.end, peak.duration_hours) == ("14:00", "16:00", 2)

    data = minimal()
    data["workload"]["peak_hours"] = {"start": "14:00", "end": "16:00"}
    invalid(data, ("workload",))


def test_peak_hours_duration_must_agree_and_time_format_is_strict():
    data = minimal()
    data["workload"]["main_usage_periods"] = "clear_peak"
    data["workload"]["peak_hours"] = {
        "start": "14:00",
        "end": "16:00",
        "duration_hours": 4,
    }
    invalid(data, ("workload", "peak_hours"))
    data = minimal()
    data["workload"]["main_usage_periods"] = "clear_peak"
    data["workload"]["peak_hours"] = {"start": "25:00", "duration_hours": 1}
    invalid(data, ("workload", "peak_hours"))
    data = minimal()
    data["workload"]["main_usage_periods"] = "fixed_work_hours"
    data["workload"]["fixed_periods"] = [{"start": "09:00", "end": "09:00"}]
    invalid(data, ("workload", "fixed_periods"))


def test_answer_length_custom_requires_known_chars_range():
    data = minimal()
    data["workload"]["answer_length"] = "custom"
    invalid(data, ("workload",))
    data["workload"]["custom_answer_length_chars"] = {
        "value_status": "unknown",
        "unit": "characters",
    }
    invalid(data, ("workload",))
    data["workload"]["custom_answer_length_chars"] = {
        "value_status": "known",
        "lower": 100,
        "upper": 300,
        "unit": "characters",
    }
    rng = parse(data).workload.custom_answer_length_chars
    assert (rng.lower, rng.upper, rng.lower_inclusive, rng.upper_inclusive) == (100, 300, True, True)

    data = minimal()
    data["workload"]["custom_answer_length_chars"] = {
        "value_status": "known",
        "lower": 100,
        "upper": 300,
        "unit": "characters",
    }
    invalid(data, ("workload",))


def test_unknown_usage_ranges_are_allowed_without_values():
    data = minimal()
    data["workload"]["daily_active_users"] = {"value_status": "unknown", "unit": "people"}
    data["workload"]["questions_per_user_per_day"] = {
        "value_status": "unknown",
        "unit": "questions_per_person_per_day",
    }
    data["workload"]["acceptable_wait_time"] = {"value_status": "unknown", "unit": "seconds"}
    profile = parse(data)
    assert profile.workload.daily_active_users.lower is None
    assert profile.workload.acceptable_wait_time.value_status.value == "unknown"


# ===========================================================================
# Security (A.5)
# ===========================================================================
def test_external_service_regions_conditionals():
    data = minimal()
    data["security"]["external_service_permission"] = "allowed_specific"
    invalid(data, ("security",))
    data["security"]["external_service_regions"] = ["domestic_only"]
    assert parse(data).security.external_service_regions[0].value == "domestic_only"

    data = minimal()
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["specified_countries"]
    invalid(data, ("security",))
    data["security"]["external_service_regions_details"] = "仅限新加坡"
    assert parse(data).security.external_service_regions_details == "仅限新加坡"

    data = minimal()
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["domestic_only"]
    data["security"]["external_service_regions_details"] = "不应出现的详情"
    invalid(data, ("security",))

    data = minimal()
    data["security"]["external_service_regions"] = ["domestic_only"]
    invalid(data, ("security",))

    data = minimal()
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["domestic_only", "unrestricted"]
    invalid(data, ("security",))
    data = minimal()
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["domestic_only", "unknown"]
    invalid(data, ("security",))


def test_explicit_other_requirement_text_pairing():
    data = minimal()
    data["security"]["explicit_requirements"] = ["personal_information_protection", "other"]
    invalid(data, ("security",))
    data["security"]["explicit_requirements_other"] = "行业监管自查清单"
    assert parse(data).security.explicit_requirements_other == "行业监管自查清单"
    data = minimal()
    data["security"]["explicit_requirements_other"] = "多余的补充"
    invalid(data, ("security",))
    data = minimal()
    data["security"]["explicit_requirements"] = ["unknown", "personal_information_protection"]
    invalid(data, ("security",))


def test_business_system_types_required_only_when_realtime_true():
    data = minimal()
    data["security"]["needs_realtime_business_systems"] = True
    invalid(data, ("security",))
    data["security"]["business_system_types"] = ["erp", "other"]
    invalid(data, ("security",))
    data["security"]["business_system_types_other"] = "MES 制造执行系统"
    assert parse(data).security.business_system_types_other == "MES 制造执行系统"
    data = minimal()
    data["security"]["business_system_types"] = ["erp"]
    invalid(data, ("security",))
    data = minimal()
    data["security"]["business_system_types_other"] = "MES"
    invalid(data, ("security",))


def test_external_analysis_authorization_is_independent_of_local_ack():
    data = minimal()
    data["sample"] = {
        "sample_provided": "import_now",
        "sample_representativeness": "partial_types",
        "sample_source": {"selection_mode": "directory", "path": "D:/demo/sample"},
        "sample_selection_method": "enterprise_selected",
        "local_processing_acknowledged": True,
        "external_analysis_authorized": True,
    }
    invalid(data, ("sample",))
    data["sample"]["external_analysis_authorization_details"] = (
        "服务商：示例OCR；数据类型：扫描页图像；目的地：境内；范围：本次样本"
    )
    assert parse(data).sample.external_analysis_authorized is True

    data = minimal()
    data["sample"] = {
        "local_processing_acknowledged": True,
        "external_analysis_authorized": False,
    }
    invalid(data, ("sample",))


def test_user_text_preserves_html_like_content_verbatim():
    text = "<b>政策</b> & \"制度\" <script>alert(1)</script>"
    data = minimal()
    data["project"]["organization_alias"] = text
    data["documents"]["file_formats"] = ["pdf", "other"]
    data["documents"]["file_formats_other"] = text[:40]
    profile = parse(data)
    assert profile.project.organization_alias == text
    assert profile.documents.file_formats_other == text[:40]
    dumped = profile.model_dump(mode="json")
    assert dumped["project"]["organization_alias"] == text


# ===========================================================================
# Deployment and devices (A.6)
# ===========================================================================
def test_device_path_controls_servers_presence():
    data = minimal()
    data["deployment"]["device_path"] = "existing"
    invalid(data, ("deployment",))
    data["deployment"]["servers"] = copy.deepcopy(FULL["deployment"]["servers"])
    assert len(parse(data).deployment.servers) == 2

    data = full()
    data["deployment"]["device_path"] = "purchase_by_budget"
    invalid(data, ("deployment",))
    data = full()
    data["deployment"]["device_path"] = "unknown"
    invalid(data, ("deployment",))


def test_cloud_platform_region_only_for_cloud_deployments():
    data = minimal()
    data["deployment"]["cloud_platform_region"] = copy.deepcopy(
        FULL["deployment"]["cloud_platform_region"]
    )
    invalid(data, ("deployment",))
    data = minimal()
    data["deployment"]["deployment_mode"] = "public_cloud"
    data["deployment"]["cloud_platform_region"] = copy.deepcopy(
        FULL["deployment"]["cloud_platform_region"]
    )
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["domestic_only"]
    assert parse(data).deployment.cloud_platform_region is not None
    # Cloud platform details are optional even for cloud deployments.
    data = minimal()
    data["deployment"]["deployment_mode"] = "public_cloud"
    assert parse(data).deployment.cloud_platform_region is None


def test_server_group_basics_and_aliases():
    for bad_count in (0, -1, "3", True):
        data = full()
        data["deployment"]["servers"][0]["count"] = bad_count
        invalid(data, ("deployment", "servers"))
    data = full()
    data["deployment"]["servers"][0]["server_alias"] = "192.168.1.10"
    invalid(data)
    data = full()
    data["deployment"]["servers"][0]["server_alias"] = "db-01.corp.example.com"
    invalid(data)
    data = full()
    data["deployment"]["servers"][0]["server_alias"] = "app-group"
    assert parse(data).deployment.servers[0].server_alias == "app-group"


def test_server_type_other_requires_text():
    data = full()
    data["deployment"]["servers"][0]["server_type"] = "other"
    invalid(data, ("deployment", "servers"))
    data["deployment"]["servers"][0]["server_type_other"] = "国产信创服务器"
    assert parse(data).deployment.servers[0].server_type_other == "国产信创服务器"
    data = full()
    data["deployment"]["servers"][0]["server_type_other"] = "多余的类型补充"
    invalid(data, ("deployment", "servers"))


def test_cpu_catalog_and_custom_are_mutually_exclusive():
    data = full()
    data["deployment"]["servers"][0]["cpu"]["source"] = "catalog"
    data["deployment"]["servers"][0]["cpu"]["catalog_id"] = "intel-xeon-gold-6430"
    invalid(data, ("deployment", "servers"))  # custom fields still present

    data = full()
    data["deployment"]["servers"][1]["cpu"]["source"] = "custom"
    data["deployment"]["servers"][1]["cpu"].update(
        {"brand": "ARM", "model": "Neoverse V2", "sockets": 2, "core_count": 64, "core_count_basis": "total"}
    )
    invalid(data, ("deployment", "servers"))  # catalog_id still present

    data = full()
    del data["deployment"]["servers"][0]["cpu"]["model"]
    invalid(data, ("deployment", "servers"))
    data = full()
    del data["deployment"]["servers"][0]["cpu"]["core_count_basis"]
    invalid(data, ("deployment", "servers"))
    data = full()
    del data["deployment"]["servers"][0]["cpu"]["core_count"]
    invalid(data, ("deployment", "servers"))
    data = full()
    data["deployment"]["servers"][1]["cpu"]["catalog_id"] = "   "
    invalid(data, ("deployment", "servers"))


def test_memory_total_and_available_consistency():
    data = full()
    data["deployment"]["servers"][0]["memory_available_gb"] = {
        "value_status": "known",
        "value": 513,
        "unit": "GB",
    }
    invalid(data, ("deployment", "servers", 0))
    data = full()
    data["deployment"]["servers"][0]["memory_available_gb"] = {
        "value_status": "known",
        "value": 512,
        "unit": "GB",
    }
    assert parse(data).deployment.servers[0].memory_available_gb.value == 512
    data = full()
    data["deployment"]["servers"][0]["memory_available_gb"] = {
        "value_status": "known",
        "value": -1,
        "unit": "GB",
    }
    invalid(data, ("deployment", "servers", 0))
    data = full()
    data["deployment"]["servers"][0]["memory_available_gb"] = {
        "value_status": "unknown",
        "value": 10,
        "unit": "GB",
    }
    invalid(data, ("deployment", "servers", 0))
    data = full()
    data["deployment"]["servers"][0]["memory_available_gb"] = {"value_status": "unknown", "unit": "GB"}
    assert parse(data).deployment.servers[0].memory_available_gb.value is None


def test_gpu_modes_and_card_groups():
    data = full()
    data["deployment"]["servers"][1]["gpu"] = {
        "mode": "none",
        "cards": [{"catalog_id": "nvidia-l4-24g", "count": 1, "memory_per_card_gb": 24}],
    }
    invalid(data, ("deployment", "servers"))
    data["deployment"]["servers"][1]["gpu"] = {"mode": "none"}
    assert parse(data).deployment.servers[1].gpu.cards is None

    data = full()
    cards = data["deployment"]["servers"][0]["gpu"]["cards"]
    cards[0]["vendor"] = "NVIDIA"
    invalid(data, ("deployment", "servers"))
    del cards[0]["vendor"]

    data = full()
    cards = data["deployment"]["servers"][1]["gpu"]["cards"]
    cards[0]["catalog_id"] = "nvidia-l40s-48g"
    invalid(data, ("deployment", "servers"))
    del cards[0]["catalog_id"]

    data = full()
    data["deployment"]["servers"][0]["gpu"]["cards"][0]["count"] = 0
    invalid(data, ("deployment", "servers"))
    data = full()
    data["deployment"]["servers"][0]["gpu"] = {"mode": "catalog"}
    invalid(data, ("deployment", "servers"))


def test_gpu_available_memory_must_not_exceed_total_card_memory():
    data = full()
    data["deployment"]["servers"][0]["gpu"]["cards"][0]["available_memory_gb"] = {
        "value_status": "known",
        "value": 97,
        "unit": "GB",
    }
    invalid(data, ("deployment", "servers", 0, "gpu"))
    data = full()
    data["deployment"]["servers"][0]["gpu"]["cards"][0]["available_memory_gb"] = {
        "value_status": "known",
        "value": 96,
        "unit": "GB",
    }
    assert parse(data).deployment.servers[0].gpu.cards[0].available_memory_gb.value == 96


def test_storage_groups_capacity_and_other_text_rules():
    data = full()
    group = data["deployment"]["servers"][0]["storage_groups"][0]
    group["available_capacity_tb"] = {
        "value_status": "known",
        "lower": 20,
        "upper": 70,
        "unit": "TB",
    }
    invalid(data, ("deployment", "servers"))
    data = full()
    data["deployment"]["servers"][1]["storage_groups"][0]["types_other"] = None
    invalid(data, ("deployment", "servers"))
    data = full()
    data["deployment"]["servers"][0]["storage_groups"][0]["types_other"] = "多余的类型补充"
    invalid(data, ("deployment", "servers"))
    data = full()
    data["deployment"]["servers"][0]["storage_groups"][0]["types"] = []
    invalid(data, ("deployment", "servers"))


def test_utilization_and_network_conditions():
    data = full()
    data["deployment"]["servers"][1]["custom_utilization_ratio"] = None
    invalid(data, ("deployment", "servers"))
    data = full()
    data["deployment"]["servers"][0]["custom_utilization_ratio"] = {
        "value_status": "known",
        "lower": 10,
        "upper": 20,
        "unit": "percent",
    }
    invalid(data, ("deployment", "servers"))
    data = full()
    data["deployment"]["servers"][0]["utilization"] = "unknown"
    data["deployment"]["servers"][0]["custom_utilization_ratio"] = None
    assert parse(data).deployment.servers[0].utilization.value == "unknown"
    data = full()
    data["deployment"]["servers"][0]["network_conditions"] = "satellite"
    invalid(data, ("deployment", "servers"))


# ===========================================================================
# Budget and preferences (A.7)
# ===========================================================================
def test_budget_currency_consistency_and_other_currency():
    data = minimal()
    data["budget_preferences"]["currency"] = "USD"
    invalid(data, ("budget_preferences",))  # embedded budgets still CNY
    data["budget_preferences"]["one_time_budget"]["currency"] = {"code": "USD"}
    data["budget_preferences"]["monthly_budget"]["currency"] = {"code": "USD"}
    profile = parse(data)
    assert profile.budget_preferences.one_time_budget.currency.code.value == "USD"

    data = minimal()
    data["budget_preferences"]["currency"] = "OTHER"
    invalid(data, ("budget_preferences",))
    data["budget_preferences"]["currency_other"] = "SGD"
    for key in ("one_time_budget", "monthly_budget"):
        data["budget_preferences"][key]["currency"] = {"code": "OTHER", "other_text": "SGD"}
    assert parse(data).budget_preferences.currency_other == "SGD"

    data = minimal()
    data["budget_preferences"]["currency_other"] = "SGD"
    invalid(data, ("budget_preferences",))

    data = minimal()
    data["budget_preferences"]["one_time_budget"] = {
        "value_status": "known",
        "preset": "lt_50k",
        "currency": {"code": "CNY"},
        "unit": "major",
    }
    data["budget_preferences"]["one_time_budget_currency"] = "CNY"
    invalid(data, ("budget_preferences",))


def test_budget_currency_other_text_pairing():
    data = minimal()
    data["budget_preferences"]["currency"] = "OTHER"
    data["budget_preferences"]["currency_other"] = "   "
    for key in ("one_time_budget", "monthly_budget"):
        data["budget_preferences"][key]["currency"] = {"code": "OTHER", "other_text": "SGD"}
    invalid(data, ("budget_preferences",))
    data["budget_preferences"]["currency_other"] = "SGD"
    data["budget_preferences"]["one_time_budget"]["currency"] = {"code": "OTHER"}
    invalid(data, ("budget_preferences",))


def test_budgets_are_independent_and_unknown_ranges_clear_values():
    data = minimal()
    data["budget_preferences"]["one_time_budget"] = {
        "value_status": "unknown",
        "currency": {"code": "CNY"},
        "unit": "major",
    }
    profile = parse(data)
    assert profile.budget_preferences.one_time_budget.value_status.value == "unknown"
    assert profile.budget_preferences.one_time_budget.lower is None
    assert profile.budget_preferences.monthly_budget.preset == "lt_5k"
    data = minimal()
    data["budget_preferences"]["monthly_budget"]["preset"] = "not_a_budget"
    invalid(data, ("budget_preferences",))
    data = minimal()
    data["budget_preferences"]["monthly_budget"]["unit"] = "万"
    invalid(data, ("budget_preferences", "monthly_budget"))


def test_budget_presets_use_major_units():
    data = minimal()
    data["budget_preferences"]["one_time_budget"] = {
        "value_status": "known",
        "preset": "50k_to_200k",
        "currency": {"code": "CNY"},
        "unit": "major",
    }
    rng = parse(data).budget_preferences.one_time_budget
    assert (rng.lower, rng.upper) == (50000, 200000)
    data = minimal()
    data["budget_preferences"]["monthly_budget"] = {
        "value_status": "known",
        "preset": "gt_200k",
        "currency": {"code": "CNY"},
        "unit": "major",
    }
    rng = parse(data).budget_preferences.monthly_budget
    assert (rng.lower, rng.upper, rng.lower_inclusive) == (200000, None, False)


def test_preference_ranking_requires_complete_unique_permutation_when_known():
    data = minimal()
    data["budget_preferences"]["preference_ranking"] = {
        "value_status": "known",
        "order": ["quality", "cost", "latency"],
    }
    invalid(data, ("budget_preferences", "preference_ranking"))
    data = minimal()
    data["budget_preferences"]["preference_ranking"] = {
        "value_status": "known",
        "order": ["quality", "quality", "cost", "latency"],
    }
    invalid(data, ("budget_preferences", "preference_ranking"))
    data = minimal()
    data["budget_preferences"]["preference_ranking"] = {
        "value_status": "known",
        "order": ["quality", "cost", "latency", "ops_simplicity", "speed"],
    }
    invalid(data, ("budget_preferences", "preference_ranking"))
    data = minimal()
    data["budget_preferences"]["preference_ranking"] = {"value_status": "known"}
    invalid(data, ("budget_preferences", "preference_ranking"))
    data = minimal()
    data["budget_preferences"]["preference_ranking"] = {"value_status": "unknown"}
    assert parse(data).budget_preferences.preference_ranking.order is None
    data = minimal()
    data["budget_preferences"]["preference_ranking"] = {
        "value_status": "unknown",
        "order": ["quality", "cost", "latency", "ops_simplicity"],
    }
    invalid(data, ("budget_preferences", "preference_ranking"))
    data = minimal()
    data["budget_preferences"]["preference_ranking"] = {
        "value_status": "known",
        "order": ["quality", "cost", "latency", "speed"],
    }
    invalid(data, ("budget_preferences", "preference_ranking"))


def test_ops_capabilities_none_or_unknown_is_exclusive():
    data = minimal()
    data["budget_preferences"]["ops_capabilities"] = ["none_or_unknown"]
    assert parse(data).budget_preferences.ops_capabilities[0].value == "none_or_unknown"
    data = minimal()
    data["budget_preferences"]["ops_capabilities"] = ["linux", "none_or_unknown"]
    invalid(data, ("budget_preferences",))
    data = minimal()
    data["budget_preferences"]["ops_capabilities"] = []
    invalid(data, ("budget_preferences", "ops_capabilities"))
    data = minimal()
    data["budget_preferences"]["ops_capabilities"] = ["linux", "linux"]
    invalid(data, ("budget_preferences", "ops_capabilities"))


# ===========================================================================
# Sample (A.8)
# ===========================================================================
def test_sample_import_now_requires_source_and_local_ack():
    data = minimal()
    data["sample"] = {
        "sample_provided": "import_now",
        "external_analysis_authorized": False,
    }
    invalid(data, ("sample",))
    data["sample"]["sample_representativeness"] = "partial_types"
    data["sample"]["sample_selection_method"] = "enterprise_selected"
    data["sample"]["sample_source"] = {"selection_mode": "directory", "path": "D:/demo/sample"}
    data["sample"]["local_processing_acknowledged"] = False
    invalid(data, ("sample",))
    data["sample"]["local_processing_acknowledged"] = True
    profile = parse(data)
    assert profile.sample.sample_source.selection_mode.value == "directory"

    data = minimal()
    data["sample"] = {
        "sample_provided": "import_now",
        "sample_representativeness": "partial_types",
        "sample_selection_method": "enterprise_selected",
        "sample_source": {"selection_mode": "files", "path": "D:/demo"},
        "local_processing_acknowledged": True,
        "external_analysis_authorized": False,
        "analysis_result_confirmation": {"confirmed": True},
    }
    # analysis_result_confirmation requires at least one of measured/manual_estimate
    invalid(data, ("sample",))


def test_sample_import_later_and_cannot_provide_forbid_source_fields():
    data = minimal()
    data["sample"] = {
        "sample_provided": "import_later",
        "sample_representativeness": "partial_types",
        "sample_selection_method": "enterprise_selected",
        "external_analysis_authorized": False,
    }
    profile = parse(data)
    assert profile.sample.sample_source is None

    data = minimal()
    data["sample"] = {
        "sample_provided": "cannot_provide",
        "local_processing_acknowledged": True,
        "external_analysis_authorized": False,
    }
    invalid(data, ("sample",))

    data = minimal()
    data["sample"] = {"external_analysis_authorized": False}
    assert parse(data).sample.sample_provided is None
