"""Semantic assessment tests for CompanyProfile (input conflicts & confirmations).

The assessment runs after Pydantic structural validation and must be pure,
deterministic and non-mutating.  ``unknown`` is never equal to ``true`` or
``false``: unknown egress with a public model API is not a hard conflict, but
it always raises a required confirmation and is never treated as permission.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.company_profile import CompanyProfile
from app.schemas.input_validation import assess_company_profile
from app.schemas.common import InputAssessment, Issue

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "profiles"
MINIMAL = json.loads((FIXTURES / "minimal.json").read_text(encoding="utf-8"))
FULL = json.loads((FIXTURES / "full.json").read_text(encoding="utf-8"))

EGRESS_FIELDS = [
    "raw_documents_egress_allowed",
    "retrieval_chunks_egress_allowed",
    "user_query_egress_allowed",
    "model_output_egress_allowed",
]
EXTERNAL_MODES = ["public_model_api", "public_cloud", "hybrid"]


def minimal() -> dict:
    return copy.deepcopy(MINIMAL)


def full() -> dict:
    return copy.deepcopy(FULL)


def assess(data: dict) -> InputAssessment:
    profile = CompanyProfile.model_validate(data)
    assessment = assess_company_profile(profile)
    assert isinstance(assessment, InputAssessment)
    return assessment


def codes(issues: list[Issue]) -> list[str]:
    return [issue.code for issue in issues]


def hard_codes(a: InputAssessment) -> list[str]:
    return codes(a.hard_conflicts)


def confirm_codes(a: InputAssessment) -> list[str]:
    return codes(a.required_confirmations)


def set_egress(data: dict, value) -> None:
    for field in EGRESS_FIELDS:
        data["security"][field] = value


# ===========================================================================
# Baseline
# ===========================================================================
def test_minimal_profile_is_ready_without_conflicts_or_confirmations():
    a = assess(minimal())
    assert a.status == "ready"
    assert a.hard_conflicts == []
    assert a.required_confirmations == []
    assert a.assessment_version == "1.0.0"


def test_full_profile_is_ready():
    a = assess(full())
    assert a.status == "ready"
    assert a.hard_conflicts == []
    # The full profile still has some deliberately unknown fields, but they are
    # not safety-critical for its local deployment.
    assert isinstance(a.unknown_fields, list)
    assert all(isinstance(path, str) and path for path in a.unknown_fields)


def test_status_is_blocked_if_and_only_if_hard_conflicts_exist():
    ready = assess(minimal())
    assert (ready.status == "blocked") is bool(ready.hard_conflicts)
    blocked_data = minimal()
    blocked_data["deployment"]["deployment_mode"] = "public_model_api"
    set_egress(blocked_data, True)
    blocked_data["security"]["external_service_permission"] = "not_allowed"
    blocked = assess(blocked_data)
    assert blocked.hard_conflicts
    assert blocked.status == "blocked"


def test_assessment_requires_validated_profile_object():
    with pytest.raises(TypeError):
        assess_company_profile(minimal())  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        CompanyProfile.model_validate({**minimal(), "security": {"raw_documents_egress_allowed": "yes"}})


# ===========================================================================
# 1) data_egress_public_api_conflict
# ===========================================================================
@pytest.mark.parametrize("field", EGRESS_FIELDS)
def test_explicit_false_egress_with_public_model_api_is_hard_conflict(field):
    data = minimal()
    set_egress(data, True)
    data["security"][field] = False
    data["deployment"]["deployment_mode"] = "public_model_api"
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["domestic_only"]
    a = assess(data)
    assert "data_egress_public_api_conflict" in hard_codes(a)
    assert a.status == "blocked"
    issue = next(i for i in a.hard_conflicts if i.code == "data_egress_public_api_conflict")
    assert f"security.{field}" in issue.field_paths
    assert "deployment.deployment_mode" in issue.field_paths
    assert issue.suggestion


def test_false_egress_is_fine_without_public_model_api():
    data = minimal()  # all egress false, enterprise_local
    a = assess(data)
    assert "data_egress_public_api_conflict" not in hard_codes(a)
    assert a.status == "ready"
    for mode in ("enterprise_local", "private_cloud", "public_cloud", "hybrid"):
        data = minimal()
        data["deployment"]["deployment_mode"] = mode
        data["security"]["external_service_permission"] = "allowed_specific"
        data["security"]["external_service_regions"] = ["domestic_only"]
        a = assess(data)
        assert "data_egress_public_api_conflict" not in hard_codes(a), mode
        assert a.status == "ready", mode


def test_false_and_unknown_egress_together_still_report_conflict_and_confirmation():
    data = minimal()
    set_egress(data, True)
    data["security"]["raw_documents_egress_allowed"] = False
    data["security"]["user_query_egress_allowed"] = "unknown"
    data["deployment"]["deployment_mode"] = "public_model_api"
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["domestic_only"]
    a = assess(data)
    assert "data_egress_public_api_conflict" in hard_codes(a)
    assert "unknown_data_boundary_public_api_confirmation" in confirm_codes(a)
    assert a.status == "blocked"


# ===========================================================================
# 2) external_service_not_allowed_conflict
# ===========================================================================
@pytest.mark.parametrize("mode", EXTERNAL_MODES)
def test_external_service_not_allowed_conflicts_with_external_modes(mode):
    data = minimal()
    set_egress(data, True)
    data["deployment"]["deployment_mode"] = mode
    data["security"]["external_service_permission"] = "not_allowed"
    a = assess(data)
    assert "external_service_not_allowed_conflict" in hard_codes(a)
    assert a.status == "blocked"
    issue = next(i for i in a.hard_conflicts if i.code == "external_service_not_allowed_conflict")
    assert set(issue.field_paths) == {
        "security.external_service_permission",
        "deployment.deployment_mode",
    }


@pytest.mark.parametrize("mode", ["enterprise_local", "private_cloud"])
def test_external_service_not_allowed_is_fine_for_local_or_private_modes(mode):
    data = minimal()
    data["deployment"]["deployment_mode"] = mode
    data["security"]["external_service_permission"] = "not_allowed"
    assert "external_service_not_allowed_conflict" not in hard_codes(assess(data))


@pytest.mark.parametrize("mode", EXTERNAL_MODES)
def test_allowed_or_unknown_external_permission_does_not_trigger_hard_conflict(mode):
    for permission in ("allowed_specific", "unknown"):
        data = minimal()
        set_egress(data, True)
        data["deployment"]["deployment_mode"] = mode
        data["security"]["external_service_permission"] = permission
        if permission == "allowed_specific":
            data["security"]["external_service_regions"] = ["domestic_only"]
        a = assess(data)
        assert "external_service_not_allowed_conflict" not in hard_codes(a), (mode, permission)
        assert a.status == "ready", (mode, permission)


@pytest.mark.parametrize("mode", EXTERNAL_MODES)
def test_unknown_external_permission_with_external_mode_needs_confirmation(mode):
    data = minimal()
    set_egress(data, True)
    data["deployment"]["deployment_mode"] = mode
    data["security"]["external_service_permission"] = "unknown"
    a = assess(data)
    assert "external_service_not_allowed_conflict" not in hard_codes(a)
    assert "unknown_external_service_confirmation" in confirm_codes(a)
    assert a.status == "ready"
    assert "security.external_service_permission" in a.unknown_fields


# ===========================================================================
# 3) acl_prefilter_conflict
# ===========================================================================
def test_acl_none_with_required_prefilter_is_hard_conflict():
    data = minimal()
    data["security"]["acl_granularity"] = "none"
    data["security"]["must_acl_prefilter"] = True
    a = assess(data)
    assert "acl_prefilter_conflict" in hard_codes(a)
    assert a.status == "blocked"
    issue = next(i for i in a.hard_conflicts if i.code == "acl_prefilter_conflict")
    assert set(issue.field_paths) == {"security.acl_granularity", "security.must_acl_prefilter"}


@pytest.mark.parametrize(
    "granularity,prefilter",
    [
        ("none", False),
        ("none", "unknown"),
        ("department", True),
        ("department", False),
        ("department", "unknown"),
        ("role", True),
        ("document_or_individual", True),
        ("unknown", True),
    ],
)
def test_acl_combinations_other_than_none_true_are_not_acl_conflicts(granularity, prefilter):
    data = minimal()
    data["security"]["acl_granularity"] = granularity
    data["security"]["must_acl_prefilter"] = prefilter
    a = assess(data)
    assert "acl_prefilter_conflict" not in hard_codes(a)
    assert a.status == "ready"


def test_unknown_acl_prefilter_with_known_acl_granularity_needs_confirmation():
    data = minimal()
    data["security"]["acl_granularity"] = "role"
    data["security"]["must_acl_prefilter"] = "unknown"
    a = assess(data)
    assert "acl_prefilter_conflict" not in hard_codes(a)
    assert "unknown_security_rule_confirmation" in confirm_codes(a)
    assert "security.must_acl_prefilter" in a.unknown_fields


# ===========================================================================
# 4) high_risk_safeguards_conflict
# ===========================================================================
@pytest.mark.parametrize(
    "safeguard",
    ["must_provide_citation", "must_retain_audit", "must_human_review"],
)
def test_high_risk_with_any_safeguard_false_is_hard_conflict(safeguard):
    data = minimal()
    data["project"]["query_types"] = ["static_doc_qa", "high_risk_decision_support"]
    data["security"]["must_provide_citation"] = True
    data["security"]["must_retain_audit"] = True
    data["security"]["must_human_review"] = True
    data["security"][safeguard] = False
    a = assess(data)
    assert "high_risk_safeguards_conflict" in hard_codes(a)
    assert a.status == "blocked"
    issue = next(i for i in a.hard_conflicts if i.code == "high_risk_safeguards_conflict")
    assert "project.query_types" in issue.field_paths
    assert f"security.{safeguard}" in issue.field_paths


def test_high_risk_conflict_does_not_apply_without_high_risk_query_type():
    data = minimal()
    data["security"]["must_human_review"] = False
    a = assess(data)
    assert "high_risk_safeguards_conflict" not in hard_codes(a)
    assert a.status == "ready"

    data = minimal()
    data["project"]["query_types"] = ["realtime_business_query"]
    data["security"]["must_provide_citation"] = False
    data["security"]["must_retain_audit"] = False
    a = assess(data)
    assert "high_risk_safeguards_conflict" not in hard_codes(a)


def test_high_risk_with_all_safeguards_true_has_no_conflict():
    data = minimal()
    data["project"]["query_types"] = ["high_risk_decision_support"]
    data["security"]["must_provide_citation"] = True
    data["security"]["must_retain_audit"] = True
    data["security"]["must_human_review"] = True
    a = assess(data)
    assert "high_risk_safeguards_conflict" not in hard_codes(a)
    assert "unknown_high_risk_safeguards_confirmation" not in confirm_codes(a)
    assert a.status == "ready"


def test_high_risk_unknown_safeguards_need_confirmation_not_false_interpretation():
    data = minimal()
    data["project"]["query_types"] = ["high_risk_decision_support"]
    data["security"]["must_provide_citation"] = "unknown"
    data["security"]["must_retain_audit"] = "unknown"
    data["security"]["must_human_review"] = "unknown"
    a = assess(data)
    assert "high_risk_safeguards_conflict" not in hard_codes(a)
    assert a.status == "ready"
    assert "unknown_high_risk_safeguards_confirmation" in confirm_codes(a)
    for field in ("must_provide_citation", "must_retain_audit", "must_human_review"):
        assert f"security.{field}" in a.unknown_fields
    assert "high_risk_review_unknown" in codes(a.warnings)


# ===========================================================================
# Unknown egress + public model API: confirmation, not hard conflict
# ===========================================================================
@pytest.mark.parametrize("unknown_field", EGRESS_FIELDS)
def test_unknown_egress_public_api_needs_confirmation_and_is_not_conflict(unknown_field):
    data = minimal()
    set_egress(data, True)
    data["security"][unknown_field] = "unknown"
    data["deployment"]["deployment_mode"] = "public_model_api"
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["domestic_only"]
    a = assess(data)
    assert "data_egress_public_api_conflict" not in hard_codes(a)
    assert hard_codes(a) == []
    assert a.status == "ready"
    assert "unknown_data_boundary_public_api_confirmation" in confirm_codes(a)
    issue = next(
        i for i in a.required_confirmations
        if i.code == "unknown_data_boundary_public_api_confirmation"
    )
    assert f"security.{unknown_field}" in issue.field_paths
    assert "unknown" in issue.message and "不等于允许" in issue.message
    assert f"security.{unknown_field}" in a.unknown_fields


def test_all_unknown_egress_with_public_api_is_never_assumed_allowed():
    data = minimal()
    set_egress(data, "unknown")
    data["deployment"]["deployment_mode"] = "public_model_api"
    data["security"]["external_service_permission"] = "unknown"
    a = assess(data)
    assert "data_egress_public_api_conflict" not in hard_codes(a)
    assert "external_service_not_allowed_conflict" not in hard_codes(a)
    assert a.status == "ready"
    assert "unknown_data_boundary_public_api_confirmation" in confirm_codes(a)
    issue = next(
        i for i in a.required_confirmations
        if i.code == "unknown_data_boundary_public_api_confirmation"
    )
    for field in EGRESS_FIELDS:
        assert f"security.{field}" in issue.field_paths
        assert f"security.{field}" in a.unknown_fields
    assert "unknown_external_service_confirmation" in confirm_codes(a)


def test_unknown_egress_is_not_a_public_api_confirmation_for_local_deployment():
    data = minimal()
    set_egress(data, "unknown")
    # minimal is enterprise_local with not_allowed external permission.
    a = assess(data)
    assert a.status == "ready"
    assert "unknown_data_boundary_public_api_confirmation" not in confirm_codes(a)
    assert "unknown_external_service_confirmation" not in confirm_codes(a)
    for field in EGRESS_FIELDS:
        assert f"security.{field}" in a.unknown_fields


@pytest.mark.parametrize("mode", ["public_cloud", "hybrid"])
def test_unknown_egress_with_other_external_modes_uses_generic_confirmation(mode):
    data = minimal()
    set_egress(data, "unknown")
    data["deployment"]["deployment_mode"] = mode
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["domestic_only"]
    a = assess(data)
    assert a.status == "ready"
    assert "unknown_data_boundary_public_api_confirmation" not in confirm_codes(a)
    assert "unknown_data_boundary_confirmation" in confirm_codes(a)


def test_external_service_not_allowed_still_conflicts_with_unknown_egress_on_public_api():
    data = minimal()
    set_egress(data, "unknown")
    data["deployment"]["deployment_mode"] = "public_model_api"
    data["security"]["external_service_permission"] = "not_allowed"
    a = assess(data)
    assert "external_service_not_allowed_conflict" in hard_codes(a)
    assert "data_egress_public_api_conflict" not in hard_codes(a)
    assert a.status == "blocked"
    assert "unknown_data_boundary_public_api_confirmation" in confirm_codes(a)


# ===========================================================================
# Other explicit conflicts / confirmations / warnings
# ===========================================================================
def test_unrestricted_region_with_explicit_egress_prohibition_conflicts():
    data = minimal()
    set_egress(data, True)
    data["security"]["raw_documents_egress_allowed"] = False
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["unrestricted"]
    a = assess(data)
    assert "unrestricted_region_egress_conflict" in hard_codes(a)
    assert "unrestricted_region_confirmation" in confirm_codes(a)
    assert a.status == "blocked"


def test_unrestricted_region_without_prohibited_egress_is_confirmation_only():
    data = minimal()
    set_egress(data, True)
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["unrestricted"]
    a = assess(data)
    assert "unrestricted_region_egress_conflict" not in hard_codes(a)
    assert "unrestricted_region_confirmation" in confirm_codes(a)
    assert a.status == "ready"


def test_unknown_service_region_and_unrestricted_rules():
    data = minimal()
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["unknown"]
    a = assess(data)
    assert "unknown_external_service_confirmation" in confirm_codes(a)
    assert "security.external_service_regions" in a.unknown_fields
    assert a.status == "ready"

    data = minimal()
    set_egress(data, True)
    data["security"]["external_service_permission"] = "allowed_specific"
    data["security"]["external_service_regions"] = ["unrestricted"]
    a = assess(data)
    assert "unrestricted_region_confirmation" in confirm_codes(a)
    assert a.status == "ready"


def test_unknown_budget_boundaries_need_confirmation():
    data = minimal()
    data["budget_preferences"]["one_time_budget"] = {
        "value_status": "unknown",
        "currency": {"code": "CNY"},
        "unit": "major",
    }
    a = assess(data)
    issue = next(
        i for i in a.required_confirmations if i.code == "unknown_budget_boundary_confirmation"
    )
    assert "budget_preferences.one_time_budget" in issue.field_paths
    assert "budget_preferences.one_time_budget" in a.unknown_fields
    assert a.status == "ready"

    data = minimal()
    data["budget_preferences"]["budget_is_hard_cap"] = "unknown"
    a = assess(data)
    issue = next(
        i for i in a.required_confirmations if i.code == "unknown_budget_boundary_confirmation"
    )
    assert "budget_preferences.budget_is_hard_cap" in issue.field_paths
    assert "budget_preferences.budget_is_hard_cap" in a.unknown_fields


def test_unknown_realtime_integration_needs_confirmation():
    data = minimal()
    data["security"]["needs_realtime_business_systems"] = "unknown"
    a = assess(data)
    assert "unknown_realtime_integration_confirmation" in confirm_codes(a)
    assert "security.needs_realtime_business_systems" in a.unknown_fields
    assert "realtime_system_permission_unknown" in codes(a.warnings)
    assert a.status == "ready"


def test_unknown_device_memory_and_gpu_memory_warn_not_assume_idle():
    data = full()
    data["deployment"]["servers"][0]["memory_available_gb"] = {
        "value_status": "unknown",
        "unit": "GB",
    }
    data["deployment"]["servers"][0]["gpu"]["cards"][0]["available_memory_gb"] = {
        "value_status": "unknown",
        "unit": "GB",
    }
    a = assess(data)
    assert a.status == "ready"
    warn = codes(a.warnings)
    assert "memory_availability_unknown" in warn
    assert "gpu_memory_availability_unknown" in warn
    assert "deployment.servers[0].memory_available_gb" in a.unknown_fields
    assert "deployment.servers[0].gpu.cards[0].available_memory_gb" in a.unknown_fields
    # Availability warnings must name exactly the unknown state markers and
    # never invent a fully-free default for them.
    availability_warnings = [
        issue
        for issue in a.warnings
        if issue.code in {"memory_availability_unknown", "gpu_memory_availability_unknown"}
    ]
    assert availability_warnings
    flagged = {path for issue in availability_warnings for path in issue.field_paths}
    assert "deployment.servers[0].memory_available_gb" in flagged
    assert "deployment.servers[0].gpu.cards[0].available_memory_gb" in flagged
    assert flagged <= set(a.unknown_fields)
    assert all(
        path.endswith("memory_available_gb") or path.endswith("available_memory_gb")
        for path in flagged
    )


def test_unknown_device_path_and_sample_warnings():
    a = assess(minimal())
    assert "device_path_unknown" in codes(a.warnings)
    assert "deployment.device_path" in a.unknown_fields
    assert "sample_missing" in codes(a.warnings)


def test_multiple_unknown_markers_are_reported_once():
    data = minimal()
    data["security"]["acl_granularity"] = "unknown"
    data["security"]["must_acl_prefilter"] = "unknown"
    data["security"]["external_service_permission"] = "unknown"
    data["workload"]["request_concentration"] = "unknown"
    data["documents"]["retention_period"] = "unknown"
    data["budget_preferences"]["ops_staff"] = "unknown"
    a = assess(data)
    assert len(a.unknown_fields) == len(set(a.unknown_fields))
    for path in (
        "security.acl_granularity",
        "security.must_acl_prefilter",
        "security.external_service_permission",
        "workload.request_concentration",
        "documents.retention_period",
        "budget_preferences.ops_staff",
    ):
        assert path in a.unknown_fields, path


# ===========================================================================
# Purity, determinism, serialisation and structured issues
# ===========================================================================
def test_assessment_is_deterministic_and_does_not_mutate_profile():
    data = minimal()
    set_egress(data, "unknown")
    data["deployment"]["deployment_mode"] = "public_model_api"
    data["security"]["external_service_permission"] = "unknown"
    profile = CompanyProfile.model_validate(data)
    snapshot = profile.model_dump(mode="json")
    first = assess_company_profile(profile)
    second = assess_company_profile(profile)
    assert first == second
    assert profile.model_dump(mode="json") == snapshot
    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert InputAssessment.model_validate_json(first.model_dump_json()) == first


def test_assessment_issue_structure_is_stable():
    data = minimal()
    data["deployment"]["deployment_mode"] = "public_model_api"
    set_egress(data, True)
    data["security"]["external_service_permission"] = "not_allowed"
    a = assess(data)
    assert a.hard_conflicts
    for issue in [*a.hard_conflicts, *a.required_confirmations, *a.warnings]:
        assert issue.code and issue.code == issue.code.lower()
        assert isinstance(issue.message, str) and issue.message.strip()
        assert isinstance(issue.field_paths, list)
        assert len(issue.field_paths) == len(set(issue.field_paths))
        assert issue.suggestion is None or issue.suggestion.strip()
        assert "\n" not in issue.message and "\r" not in issue.message
    dumped = a.model_dump(mode="json")
    assert set(dumped) == {
        "assessment_version",
        "status",
        "hard_conflicts",
        "required_confirmations",
        "unknown_fields",
        "warnings",
    }
    assert set(dumped["hard_conflicts"][0]) == {
        "code",
        "message",
        "field_paths",
        "suggestion",
        "severity",
    }
