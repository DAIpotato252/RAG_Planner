"""Unit tests for the wizard draft store and snapshot/recommendation binding.

The store is exercised directly against a temporary SQLite database. Tests
cover draft CRUD, partial validation, revision conflicts, submission,
duplicate submission, immutable snapshots, stale recommendations after input
edits, blocked/unknown drafts, foreign or missing snapshot references and
workload integration.
"""

from __future__ import annotations

import copy
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from app.db.init_db import init_db
from app.schemas.workload_profile import WorkloadProfileResult
from app.services import wizard_store as ws
from app.services.case_loader import load_case_bundle
from app.services.profile_store import get_company_profile
from app.services.recommendation_store import get_recommendation

GROUPS = (
    "project",
    "documents",
    "workload",
    "security",
    "deployment",
    "budget_preferences",
    "sample",
)


def _profile_payload(case_id: str, variant: int = 0) -> dict[str, Any]:
    profile = load_case_bundle(case_id).variants[variant].input
    return profile.model_dump(mode="json")


def _draft_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = {group: copy.deepcopy(payload[group]) for group in GROUPS}
    data["assumptions"] = copy.deepcopy(payload.get("assumptions", []))
    data["confidence"] = payload.get("confidence", "medium")
    return data


def _create_filled_draft(
    db_path: Path, case_id: str, variant: int = 0
) -> tuple[str, dict[str, Any]]:
    data = _draft_data(_profile_payload(case_id, variant))
    draft = ws.create_draft(db_path, draft_data=data, current_step=8)
    return draft["draft_id"], data


def _row_counts(db_path: Path) -> tuple[int, int]:
    connection = sqlite3.connect(db_path)
    try:
        profiles = int(
            connection.execute("SELECT COUNT(*) FROM company_profiles").fetchone()[0]
        )
        recommendations = int(
            connection.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0]
        )
        return profiles, recommendations
    finally:
        connection.close()


@pytest.fixture
def db_path(tmp_db_path: Path) -> Path:
    return init_db(tmp_db_path)


# ---------------------------------------------------------------------------
# Draft CRUD / restore / revision
# ---------------------------------------------------------------------------
def test_create_read_update_draft_and_refresh_restore(db_path: Path) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    draft = ws.create_draft(db_path, title="Intake A")
    draft_id = draft["draft_id"]
    assert draft_id.startswith("wizd_")
    assert draft["status"] == "editing"
    assert draft["revision"] == 1
    assert draft["current_step"] == 1
    assert draft["draft_data"] == {}
    assert draft["submission"] is None
    assert len(draft["steps"]) == 8
    assert all(item["status"] == "incomplete" for item in draft["steps"])

    updated = ws.update_draft(
        db_path,
        draft_id,
        draft_data={"project": payload["project"]},
        current_step=2,
        merge=True,
    )
    assert updated["revision"] == 2
    assert updated["current_step"] == 2
    assert updated["draft_data"]["project"] == payload["project"]

    # Re-reading returns the same editable draft (refresh restore).
    restored = ws.get_draft(db_path, draft_id)
    assert restored == updated

    # A no-op save does not bump the revision.
    same = ws.update_draft(
        db_path, draft_id, draft_data={"project": payload["project"]}, merge=True
    )
    assert same["revision"] == 2

    # Replace semantics drop previously stored groups.
    replaced = ws.save_draft(
        db_path,
        draft_id,
        draft_data={"workload": payload["workload"]},
        current_step=3,
    )
    assert replaced["revision"] == 3
    assert set(replaced["draft_data"]) == {"workload"}
    assert replaced["current_step"] == 3


def test_create_draft_accepts_partial_groups_and_rejects_bad_inputs(
    db_path: Path,
) -> None:
    with pytest.raises(ws.WizardDraftNotFoundError):
        ws.get_draft(db_path, "wizd_missing")

    with pytest.raises(ws.WizardDraftInvalidError) as excinfo:
        ws.create_draft(db_path, current_step=9)
    assert excinfo.value.errors[0]["field"] == "current_step"

    with pytest.raises(ws.WizardDraftInvalidError) as excinfo:
        ws.create_draft(db_path, title="   ")
    assert excinfo.value.errors[0]["field"] == "title"

    with pytest.raises(ws.WizardDraftInvalidError) as excinfo:
        ws.create_draft(db_path, draft_data={"schema_version": "1.0.0"})
    assert excinfo.value.errors[0]["type"] == "extra_forbidden"

    # Incomplete group is accepted while editing; invalid values are rejected.
    draft = ws.create_draft(db_path, draft_data={"project": {"industry": "retail"}})
    assert draft["draft_data"]["project"] == {"industry": "retail"}

    with pytest.raises(ws.WizardDraftInvalidError) as excinfo:
        ws.update_draft(
            db_path,
            draft["draft_id"],
            draft_data={"project": {"industry": "not_an_industry"}},
            merge=True,
        )
    errors = excinfo.value.errors
    assert any(item["field"] == "project.industry" for item in errors)
    # The stored draft is untouched by a rejected update.
    assert ws.get_draft(db_path, draft["draft_id"])["revision"] == 1

    # Revision conflict is reported with the current revision.
    with pytest.raises(ws.WizardRevisionConflictError) as excinfo:
        ws.update_draft(
            db_path,
            draft["draft_id"],
            current_step=2,
            expected_revision=99,
        )
    assert excinfo.value.current_revision == 1


def test_negative_inverted_nan_and_unknown_values_are_rejected(db_path: Path) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    draft = ws.create_draft(db_path)
    draft_id = draft["draft_id"]

    bad_workload = copy.deepcopy(payload["workload"])
    bad_workload["daily_active_users"]["lower"] = -5
    with pytest.raises(ws.WizardDraftInvalidError) as excinfo:
        ws.update_draft(
            db_path, draft_id, draft_data={"workload": bad_workload}, merge=True
        )
    assert excinfo.value.errors[0]["field"].startswith("workload.")

    inverted = copy.deepcopy(payload["workload"])
    inverted["daily_active_users"]["lower"] = 20
    inverted["daily_active_users"]["upper"] = 10
    with pytest.raises(ws.WizardDraftInvalidError) as excinfo:
        ws.update_draft(
            db_path, draft_id, draft_data={"workload": inverted}, merge=True
        )
    assert any(item["field"] == "workload.daily_active_users" for item in excinfo.value.errors)

    nan_workload = copy.deepcopy(payload["workload"])
    nan_workload["daily_active_users"]["upper"] = float("nan")
    with pytest.raises(ws.WizardDraftInvalidError):
        ws.update_draft(
            db_path, draft_id, draft_data={"workload": nan_workload}, merge=True
        )

    inf_workload = copy.deepcopy(payload["workload"])
    inf_workload["daily_active_users"]["upper"] = float("inf")
    with pytest.raises(ws.WizardDraftInvalidError):
        ws.update_draft(
            db_path, draft_id, draft_data={"workload": inf_workload}, merge=True
        )

    bad_project = copy.deepcopy(payload["project"])
    bad_project["main_scenarios"] = ["unknown_scenario"]
    with pytest.raises(ws.WizardDraftInvalidError):
        ws.update_draft(
            db_path, draft_id, draft_data={"project": bad_project}, merge=True
        )

    # Nothing invalid was stored.
    assert ws.get_draft(db_path, draft_id)["draft_data"] == {}


# ---------------------------------------------------------------------------
# Step / final validation
# ---------------------------------------------------------------------------
def test_step_validation_reports_missing_and_complete_steps(db_path: Path) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    draft = ws.create_draft(db_path, draft_data={"project": payload["project"]})
    draft_id = draft["draft_id"]

    step1 = ws.validate_step(db_path, draft_id, 1)
    assert step1["group"] == "project"
    assert step1["status"] == "complete"
    assert step1["complete"] is True
    assert step1["assessment"] is None

    step2 = ws.validate_step(db_path, draft_id, 2)
    assert step2["group"] == "documents"
    assert step2["status"] == "incomplete"
    assert step2["complete"] is False
    assert step2["missing_fields"]

    # Step 8 delegates to the complete validation.
    step8 = ws.validate_step(db_path, draft_id, 8)
    assert step8["step"] == 8
    assert step8["status"] == "incomplete"
    assert step8["complete"] is False
    assert step8["assessment"] is None
    assert step8["missing_fields"]

    with pytest.raises(ws.WizardDraftInvalidError):
        ws.validate_step(db_path, draft_id, 0)


def test_final_validation_ready_with_workload_and_unknown_handling(
    db_path: Path,
) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    draft_id, _ = _create_filled_draft(db_path, "case_01_low_risk_low_load_low_budget")

    result = ws.validate_final(db_path, draft_id)
    assert result["status"] == "ready"
    assert result["complete"] is True
    assert result["can_submit"] is True
    assert result["snapshot_trace_id"].startswith(f"wiz_{draft_id[len('wizd_'):]}_r")
    assessment = result["assessment"]
    assert assessment["status"] == "ready"
    assert assessment["hard_conflicts"] == []
    workload = result["workload_profile"]
    WorkloadProfileResult.model_validate(workload)
    assert workload["trace_id"] == result["snapshot_trace_id"]
    assert workload["snapshot_id"].startswith("profile_")
    assert workload["formula_registry_version"]
    assert workload["request_volume"]["daily_requests"] is not None
    # Validation alone never persists a snapshot or recommendation.
    assert _row_counts(db_path) == (0, 0)

    # A ready profile with unknowns keeps unknown items and conservative info.
    unknown_draft_id, _ = _create_filled_draft(
        db_path, "case_09_unknown_boundary_public_api"
    )
    unknown_result = ws.validate_final(db_path, unknown_draft_id)
    assert unknown_result["status"] == "ready"
    assert unknown_result["assessment"]["unknown_fields"]
    assert unknown_result["assessment"]["required_confirmations"]
    assert unknown_result["workload_profile"] is not None

    # Missing manual data yields explicit unknown estimates, never huge bounds.
    missing_draft_id, _ = _create_filled_draft(
        db_path, "case_10_hard_budget_or_missing_info", variant=1
    )
    missing_result = ws.validate_final(db_path, missing_draft_id)
    assert missing_result["status"] == "ready"

    def _walk_estimates(node: Any):
        if isinstance(node, dict):
            if "value_status" in node and "formula_id" in node:
                yield node
            for value in node.values():
                yield from _walk_estimates(value)
        elif isinstance(node, list):
            for item in node:
                yield from _walk_estimates(item)

    estimates = list(_walk_estimates(missing_result["workload_profile"]))
    unknown_estimates = [e for e in estimates if e["value_status"] == "unknown"]
    assert unknown_estimates
    for estimate in unknown_estimates:
        assert estimate["value_range"] is None
        assert estimate["formula_id"]
        assert estimate["input_fields"] or estimate["assumptions"]
    for estimate in estimates:
        if estimate["value_status"] == "known":
            assert estimate["value_range"]["lower"] is not None
            assert estimate["value_range"]["upper"] is not None
            assert estimate["value_range"]["lower"] >= 0
            assert estimate["value_range"]["lower"] <= estimate["value_range"]["upper"]


def test_final_validation_override_does_not_mutate_draft(db_path: Path) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    draft = ws.create_draft(db_path)
    draft_id = draft["draft_id"]

    override = _draft_data(payload)
    result = ws.validate_final(db_path, draft_id, draft_data=override)
    assert result["status"] == "ready"
    assert result["can_submit"] is True
    assert ws.get_draft(db_path, draft_id)["draft_data"] == {}
    assert ws.get_draft(db_path, draft_id)["revision"] == 1


# ---------------------------------------------------------------------------
# Submission / duplicate / immutability / stale
# ---------------------------------------------------------------------------
def test_submit_creates_bound_snapshot_and_is_idempotent_to_read(db_path: Path) -> None:
    draft_id, data = _create_filled_draft(
        db_path, "case_01_low_risk_low_load_low_budget"
    )
    submitted = ws.submit_draft(db_path, draft_id)

    assert submitted["status"] == "submitted"
    assert submitted["state"] == "current"
    assert submitted["stale"] is False
    trace_id = submitted["snapshot_trace_id"]
    assert trace_id == f"wiz_{draft_id[len('wizd_'):]}_r1"
    assert submitted["snapshot"]["trace_id"] == trace_id
    assert submitted["snapshot"]["assessment"]["status"] == "ready"
    assert submitted["snapshot"]["profile"]["trace_id"] == trace_id

    recommendation = submitted["recommendation"]
    assert recommendation["id"] == submitted["recommendation_id"]
    assert recommendation["trace_id"] == trace_id
    references = recommendation["references"]
    assert references["input_trace_id"] == trace_id
    assert references["input_snapshot_id"] == submitted["snapshot_input_id"]
    assert references["input_snapshot_id"] == submitted["binding"]["input_reference_snapshot_id"]
    assert references["rule_snapshot_id"]
    assert references["catalog_snapshot_id"]
    assert references["calculation_snapshot_id"]
    binding = submitted["binding"]
    assert binding["snapshot_trace_id"] == trace_id
    assert binding["input_trace_id"] == trace_id
    assert binding["rule_set_id"] == references["rule_set_id"]
    assert binding["rule_set_version"] == references["rule_set_version"]
    assert binding["rule_versions"]
    assert binding["catalog_versions"]
    assert binding["architecture_versions"]
    assert binding["workload_snapshot_id"].startswith("profile_")
    assert binding["workload_trace_id"] == trace_id
    assert binding["workload_formula_registry_version"]
    assert binding["stale"] is False

    workload = submitted["workload_profile"]
    assert workload["snapshot_id"] == submitted["snapshot_input_id"]
    assert workload["trace_id"] == trace_id

    stored_profile = get_company_profile(db_path, trace_id)
    assert stored_profile is not None
    assert stored_profile["profile"]["trace_id"] == trace_id
    stored_recommendation = get_recommendation(db_path, recommendation["id"])
    assert stored_recommendation == recommendation

    # Reading and requesting the current recommendation agree.
    current = ws.get_current_recommendation(db_path, draft_id)
    assert current["state"] == "current"
    assert current["snapshot"] == submitted["snapshot"]
    assert current["recommendation"] == submitted["recommendation"]
    assert current["workload_profile"] == submitted["workload_profile"]
    assert current["binding"] == submitted["binding"]
    requested = ws.request_current_recommendation(db_path, draft_id)
    assert requested["recommendation_id"] == recommendation["id"]
    assert requested["state"] == "current"
    assert requested["snapshot"] == submitted["snapshot"]
    assert _row_counts(db_path) == (1, 1)

    # The draft keeps the full editable content and submission binding.
    draft = ws.get_draft(db_path, draft_id)
    assert draft["status"] == "submitted"
    assert draft["draft_data"] == data
    assert draft["submission"]["snapshot_trace_id"] == trace_id
    assert draft["submission"]["stale"] is False


def test_duplicate_submission_and_revision_conflict(db_path: Path) -> None:
    draft_id, _ = _create_filled_draft(
        db_path, "case_01_low_risk_low_load_low_budget"
    )
    submitted = ws.submit_draft(db_path, draft_id, expected_revision=1)
    with pytest.raises(ws.WizardAlreadySubmittedError) as excinfo:
        ws.submit_draft(db_path, draft_id)
    assert excinfo.value.snapshot_trace_id == submitted["snapshot_trace_id"]
    assert excinfo.value.recommendation_id == submitted["recommendation_id"]
    assert _row_counts(db_path) == (1, 1)

    other_id, _ = _create_filled_draft(db_path, "case_01_low_risk_low_load_low_budget")
    with pytest.raises(ws.WizardRevisionConflictError):
        ws.submit_draft(db_path, other_id, expected_revision=7)
    with pytest.raises(ws.WizardDraftIncompleteError) as excinfo:
        incomplete = ws.create_draft(db_path)
        ws.submit_draft(db_path, incomplete["draft_id"])
    result = excinfo.value.result
    assert result["status"] == "incomplete"
    assert result["missing_fields"]
    assert _row_counts(db_path) == (1, 1)


def test_edit_after_submit_marks_old_recommendation_stale_and_snapshot_immutable(
    db_path: Path,
) -> None:
    draft_id, data = _create_filled_draft(
        db_path, "case_01_low_risk_low_load_low_budget"
    )
    first = ws.submit_draft(db_path, draft_id)
    first_trace_id = first["snapshot_trace_id"]
    first_recommendation_id = first["recommendation_id"]
    first_snapshot = copy.deepcopy(first["snapshot"])
    first_recommendation = copy.deepcopy(first["recommendation"])

    edited_project = copy.deepcopy(data["project"])
    edited_project["project_name"] = "Updated project name"
    edited = ws.update_draft(
        db_path, draft_id, draft_data={"project": edited_project}, merge=True
    )
    assert edited["status"] == "editing"
    assert edited["revision"] == 2
    assert edited["submission"]["stale"] is True
    assert edited["submission"]["stale_reason"] == "draft_modified"

    # Old recommendation is no longer obtainable as current...
    with pytest.raises(ws.WizardRecommendationStaleError) as excinfo:
        ws.request_current_recommendation(db_path, draft_id)
    assert excinfo.value.recommendation_id == first_recommendation_id
    # ...but reading it still exposes the stale marker, never as current.
    stale = ws.get_current_recommendation(db_path, draft_id)
    assert stale["state"] == "stale"
    assert stale["stale"] is True
    assert stale["stale_reason"] == "draft_modified"
    assert stale["snapshot_trace_id"] == first_trace_id
    assert stale["recommendation_id"] == first_recommendation_id

    # The old snapshot and its recommendation remain immutable and readable.
    assert ws.get_snapshot(db_path, draft_id, trace_id=first_trace_id)["snapshot"] == first_snapshot
    assert get_company_profile(db_path, first_trace_id)["profile"] == first_snapshot["profile"]
    assert get_recommendation(db_path, first_recommendation_id) == first_recommendation

    # Submitting the edited revision creates a new snapshot/recommendation.
    second = ws.submit_draft(db_path, draft_id)
    assert second["snapshot_trace_id"] != first_trace_id
    assert second["snapshot_trace_id"].endswith("_r2")
    assert second["recommendation_id"] != first_recommendation_id
    assert second["state"] == "current"
    assert second["snapshot"]["profile"]["project"]["project_name"] == "Updated project name"
    assert _row_counts(db_path) == (2, 2)
    # The earlier snapshot is untouched and still bound to the first recommendation.
    old = ws.get_current_recommendation(db_path, draft_id, snapshot_trace_id=second["snapshot_trace_id"])
    assert old["state"] == "current"
    assert old["snapshot_trace_id"] == second["snapshot_trace_id"]


def test_blocked_draft_returns_hard_conflicts_and_never_submits(db_path: Path) -> None:
    payload = _profile_payload("case_02_no_egress_no_gpu")
    payload["deployment"]["deployment_mode"] = "public_model_api"
    payload["security"]["external_service_permission"] = "allowed_specific"
    payload["security"]["external_service_regions"] = ["domestic_only"]
    draft = ws.create_draft(db_path, draft_data=_draft_data(payload))
    draft_id = draft["draft_id"]

    validation = ws.validate_final(db_path, draft_id)
    assert validation["status"] == "blocked"
    assert validation["complete"] is True
    assert validation["can_submit"] is False
    codes = [item["code"] for item in validation["assessment"]["hard_conflicts"]]
    assert "data_egress_public_api_conflict" in codes
    assert validation["workload_profile"] is not None

    with pytest.raises(ws.WizardDraftBlockedError) as excinfo:
        ws.submit_draft(db_path, draft_id)
    assert excinfo.value.snapshot_trace_id.startswith("wiz_")
    blocked_codes = [
        item["code"] for item in excinfo.value.assessment["hard_conflicts"]
    ]
    assert "data_egress_public_api_conflict" in blocked_codes
    # No snapshot, no recommendation, and the draft is editable again.
    assert _row_counts(db_path) == (0, 0)
    assert ws.get_draft(db_path, draft_id)["status"] == "editing"

    # Fixing the conflict allows a normal submission.
    fixed_deployment = {
        "deployment_mode": "enterprise_local",
        "device_path": "unknown",
        "servers": None,
        "cloud_platform_region": None,
    }
    ws.update_draft(
        db_path, draft_id, draft_data={"deployment": fixed_deployment}, merge=True
    )
    assert ws.validate_final(db_path, draft_id)["status"] == "ready"
    submitted = ws.submit_draft(db_path, draft_id)
    assert submitted["state"] == "current"
    assert _row_counts(db_path) == (1, 1)


def test_snapshot_references_are_scoped_to_the_draft(db_path: Path) -> None:
    first_id, _ = _create_filled_draft(db_path, "case_01_low_risk_low_load_low_budget")
    second_id, _ = _create_filled_draft(db_path, "case_01_low_risk_low_load_low_budget")

    # Before submission there is nothing to read or request.
    with pytest.raises(ws.WizardRecommendationNotFoundError):
        ws.get_current_recommendation(db_path, second_id)
    with pytest.raises(ws.WizardNotSubmittedError):
        ws.request_current_recommendation(db_path, second_id)
    with pytest.raises(ws.WizardSnapshotNotFoundError):
        ws.get_snapshot(db_path, second_id)

    submitted = ws.submit_draft(db_path, first_id)
    trace_id = submitted["snapshot_trace_id"]

    # Another draft cannot reference the first draft's snapshot.
    with pytest.raises(ws.WizardSnapshotMismatchError):
        ws.get_snapshot(db_path, second_id, trace_id=trace_id)
    with pytest.raises(ws.WizardSnapshotNotFoundError):
        ws.get_snapshot(db_path, second_id, trace_id="wiz_missing_r1")

    # Submitting the second draft gives it its own snapshot; foreign refs fail.
    second_submitted = ws.submit_draft(db_path, second_id)
    with pytest.raises(ws.WizardSnapshotMismatchError):
        ws.get_snapshot(db_path, second_id, trace_id=trace_id)
    with pytest.raises(ws.WizardSnapshotMismatchError):
        ws.get_current_recommendation(db_path, second_id, snapshot_trace_id=trace_id)
    with pytest.raises(ws.WizardSnapshotMismatchError):
        ws.request_current_recommendation(
            db_path, second_id, snapshot_trace_id=trace_id
        )
    own = ws.request_current_recommendation(
        db_path,
        second_id,
        snapshot_trace_id=second_submitted["snapshot_trace_id"],
    )
    assert own["recommendation_id"] == second_submitted["recommendation_id"]


def test_no_suitable_solution_semantics_are_preserved(db_path: Path) -> None:
    draft_id, _ = _create_filled_draft(
        db_path, "case_10_hard_budget_or_missing_info", variant=0
    )
    submitted = ws.submit_draft(db_path, draft_id)
    recommendation = submitted["recommendation"]
    assert recommendation["status"] == "no_suitable_solution"
    assert recommendation["no_solution"]
    assert all(tier["solution"] is None for tier in recommendation["tiers"])
    assert submitted["state"] == "current"


def test_init_db_is_idempotent_and_keeps_existing_data(tmp_db_path: Path) -> None:
    path = init_db(tmp_db_path)
    draft = ws.create_draft(path, draft_data={})
    init_db(path)
    assert ws.get_draft(path, draft["draft_id"])["draft_id"] == draft["draft_id"]
