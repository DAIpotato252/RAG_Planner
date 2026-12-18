"""End-to-end HTTP tests for the eight-step wizard API.

The real FastAPI app is booted with a temporary SQLite database. Tests cover
draft CRUD/restore, step and final validation, the submit -> immutable
snapshot -> workload estimates -> traceable recommendation loop, blocked and
unknown drafts, no-suitable-solution semantics, duplicate submission, stale
recommendations after edits, draft-scoped snapshot references, unified error
shape/trace_id and that existing stage 1-3 APIs keep working unchanged.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.schemas.company_profile import CompanyProfile
from app.services.case_loader import load_case_bundle

WIZARD = "/api/v1/wizard"
PROFILES_PATH = "/api/v1/company-profiles"
RECOMMENDATIONS_PATH = "/api/v1/recommendations"
EXPECTED_ERROR_KEYS = {"code", "message", "details", "trace_id"}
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


def _assert_unified_error(
    response, status_code: int, code: str
) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == EXPECTED_ERROR_KEYS
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    assert error["trace_id"]
    assert response.headers["x-request-id"] == error["trace_id"]
    return error


@pytest.fixture
def client(tmp_settings):
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


def _create_draft(
    client: TestClient, draft_data: dict[str, Any] | None = None
) -> dict[str, Any]:
    response = client.post(
        f"{WIZARD}/drafts",
        json={"title": "Intake", "draft_data": draft_data or {}, "current_step": 1},
    )
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------------------
# Happy path loop
# ---------------------------------------------------------------------------
def test_full_wizard_loop_creates_snapshot_workload_and_traceable_recommendation(
    client: TestClient, tmp_settings
) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")

    steps = client.get(f"{WIZARD}/steps")
    assert steps.status_code == 200
    assert [item["step"] for item in steps.json()["steps"]] == list(range(1, 9))
    assert steps.json()["steps"][0]["group"] == "project"

    draft = _create_draft(client)
    draft_id = draft["draft_id"]
    assert draft["status"] == "editing"
    assert draft["revision"] == 1
    assert draft["submission"] is None

    # Fill each step through group-level merge updates.
    for group in GROUPS:
        response = client.patch(
            f"{WIZARD}/drafts/{draft_id}",
            json={"draft_data": {group: payload[group]}, "current_step": GROUPS.index(group) + 2},
        )
        assert response.status_code == 200, response.text
    last = client.patch(
        f"{WIZARD}/drafts/{draft_id}",
        json={
            "draft_data": {
                "assumptions": payload.get("assumptions", []),
                "confidence": payload.get("confidence", "medium"),
            },
            "current_step": 8,
        },
    )
    assert last.status_code == 200
    assert last.json()["revision"] == 9
    assert last.json()["current_step"] == 8

    # Refresh restore returns the same editable draft.
    restored = client.get(f"{WIZARD}/drafts/{draft_id}")
    assert restored.status_code == 200
    assert restored.json() == last.json()

    # Step validation for a complete step and the final step.
    step1 = client.post(f"{WIZARD}/drafts/{draft_id}/validate/step/1")
    assert step1.status_code == 200
    assert step1.json()["status"] == "complete"
    assert step1.json()["complete"] is True
    step8 = client.post(f"{WIZARD}/drafts/{draft_id}/validate/step/8")
    assert step8.status_code == 200
    assert step8.json()["status"] == "ready"
    assert step8.json()["can_submit"] is True

    validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate")
    assert validation.status_code == 200
    validated = validation.json()
    assert validated["status"] == "ready"
    assert validated["complete"] is True
    assert validated["can_submit"] is True
    assert validated["assessment"]["status"] == "ready"
    workload = validated["workload_profile"]
    assert workload["formula_registry_version"]
    assert workload["snapshot_id"].startswith("profile_")
    assert workload["trace_id"] == validated["snapshot_trace_id"]
    assert _row_counts(tmp_settings.db_path) == (0, 0)

    # Submit: snapshot + workload + recommendation in one traceable binding.
    submit = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert submit.status_code == 201, submit.text
    submitted = submit.json()
    trace_id = submitted["snapshot_trace_id"]
    assert submitted["status"] == "submitted"
    assert submitted["state"] == "current"
    assert submitted["stale"] is False
    assert trace_id.startswith("wiz_") and trace_id.endswith("_r9")
    assert submitted["snapshot"]["profile"]["trace_id"] == trace_id
    assert submitted["snapshot"]["assessment"]["status"] == "ready"
    assert submitted["workload_profile"] == workload
    assert submitted["workload_profile"]["trace_id"] == trace_id

    recommendation = submitted["recommendation"]
    recommendation_id = recommendation["id"]
    references = recommendation["references"]
    assert recommendation_id == submitted["recommendation_id"]
    assert recommendation["trace_id"] == trace_id
    assert references["input_trace_id"] == trace_id
    assert references["input_snapshot_id"] == submitted["snapshot_input_id"]
    assert references["rule_snapshot_id"]
    assert references["catalog_snapshot_id"]
    assert references["calculation_snapshot_id"]
    assert references["rule_set_id"]
    assert references["rule_set_version"]
    binding = submitted["binding"]
    for key in (
        "draft_id",
        "draft_revision",
        "snapshot_draft_revision",
        "draft_content_digest",
        "snapshot_trace_id",
        "input_snapshot_id",
        "recommendation_id",
        "trace_id",
        "input_trace_id",
        "input_reference_snapshot_id",
        "rule_set_id",
        "rule_set_version",
        "rule_snapshot_id",
        "catalog_snapshot_id",
        "calculation_snapshot_id",
        "rule_versions",
        "catalog_versions",
        "architecture_versions",
        "workload_formula_registry_version",
        "workload_snapshot_id",
        "workload_trace_id",
    ):
        assert binding[key], key
    assert binding["input_snapshot_id"] == references["input_snapshot_id"]
    assert binding["stale"] is False
    assert binding["workload_formula_registry_version"] == workload["formula_registry_version"]

    # Existing stage 1-3 APIs still read the snapshot/recommendation/trace.
    old_profile = client.get(f"{PROFILES_PATH}/{trace_id}")
    assert old_profile.status_code == 200
    assert old_profile.json()["profile"]["trace_id"] == trace_id
    old_recommendation = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}")
    assert old_recommendation.status_code == 200
    assert old_recommendation.json() == recommendation
    trace_response = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}/trace")
    assert trace_response.status_code == 200

    # Read and request current recommendation are consistent.
    current = client.get(f"{WIZARD}/drafts/{draft_id}/recommendation")
    assert current.status_code == 200
    assert current.json()["state"] == "current"
    assert current.json()["recommendation_id"] == recommendation_id
    requested = client.post(f"{WIZARD}/drafts/{draft_id}/recommendation")
    assert requested.status_code == 200
    assert requested.json()["recommendation_id"] == recommendation_id
    requested_pinned = client.post(
        f"{WIZARD}/drafts/{draft_id}/recommendation",
        json={"snapshot_trace_id": trace_id},
    )
    assert requested_pinned.status_code == 200
    snapshot = client.get(
        f"{WIZARD}/drafts/{draft_id}/snapshot", params={"snapshot_trace_id": trace_id}
    )
    assert snapshot.status_code == 200
    assert snapshot.json()["snapshot"]["trace_id"] == trace_id
    assert snapshot.json()["workload_profile"] == workload
    assert _row_counts(tmp_settings.db_path) == (1, 1)


def test_ready_with_unknown_submits_with_confirmations_and_conservative_info(
    client: TestClient,
) -> None:
    payload = _profile_payload("case_09_unknown_boundary_public_api")
    draft = _create_draft(client, _draft_data(payload))
    draft_id = draft["draft_id"]

    validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate")
    assert validation.status_code == 200
    validated = validation.json()
    assert validated["status"] == "ready"
    assert validated["assessment"]["unknown_fields"]
    assert validated["assessment"]["required_confirmations"]
    assert validated["workload_profile"] is not None

    submit = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert submit.status_code == 201, submit.text
    submitted = submit.json()
    assessment = submitted["snapshot"]["assessment"]
    assert assessment["status"] == "ready"
    assert assessment["unknown_fields"]
    assert assessment["required_confirmations"]
    recommendation = submitted["recommendation"]
    assert recommendation["status"] in {"recommended", "partial"}
    # Conservative handling: full recommendation carries its confirmations and
    # cost remains explicitly unknown.
    assert recommendation["status"] == "recommended"
    for tier in recommendation["tiers"]:
        solution = tier["solution"]
        if solution is None:
            continue
        for period in ("one_time", "monthly"):
            amount = solution["cost_estimate"][period]["amount"]
            assert amount["value_status"] == "unknown"
            assert amount["lower"] is None
            assert amount["upper"] is None


def test_no_suitable_solution_is_preserved_through_the_wizard(
    client: TestClient,
) -> None:
    payload = _profile_payload("case_10_hard_budget_or_missing_info", variant=0)
    draft = _create_draft(client, _draft_data(payload))
    submit = client.post(f"{WIZARD}/drafts/{draft['draft_id']}/submit")
    assert submit.status_code == 201, submit.text
    recommendation = submit.json()["recommendation"]
    assert recommendation["status"] == "no_suitable_solution"
    assert recommendation["no_solution"]
    assert all(tier["solution"] is None for tier in recommendation["tiers"])


# ---------------------------------------------------------------------------
# Blocked drafts
# ---------------------------------------------------------------------------
def _blocked_data() -> dict[str, Any]:
    payload = _profile_payload("case_02_no_egress_no_gpu")
    payload["deployment"]["deployment_mode"] = "public_model_api"
    payload["security"]["external_service_permission"] = "allowed_specific"
    payload["security"]["external_service_regions"] = ["domestic_only"]
    return _draft_data(payload)


def test_blocked_draft_returns_hard_conflicts_and_cannot_generate_formal_result(
    client: TestClient, tmp_settings
) -> None:
    draft = _create_draft(client, _blocked_data())
    draft_id = draft["draft_id"]

    validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate")
    assert validation.status_code == 200
    assert validation.json()["status"] == "blocked"
    assert validation.json()["can_submit"] is False
    codes = [
        item["code"] for item in validation.json()["assessment"]["hard_conflicts"]
    ]
    assert "data_egress_public_api_conflict" in codes

    error = _assert_unified_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/submit"),
        409,
        "wizard_draft_blocked",
    )
    details = error["details"]
    assert details["draft_id"] == draft_id
    assert details["assessment"]["status"] == "blocked"
    conflict_codes = [
        item["code"] for item in details["assessment"]["hard_conflicts"]
    ]
    assert "data_egress_public_api_conflict" in conflict_codes
    assert _row_counts(tmp_settings.db_path) == (0, 0)

    # The draft stays editable; blocked input never produced a recommendation.
    assert client.get(f"{WIZARD}/drafts/{draft_id}").json()["status"] == "editing"
    _assert_unified_error(
        client.get(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        404,
        "wizard_recommendation_not_found",
    )
    _assert_unified_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        409,
        "wizard_not_submitted",
    )

    fixed = client.patch(
        f"{WIZARD}/drafts/{draft_id}",
        json={
            "draft_data": {
                "deployment": {
                    "deployment_mode": "enterprise_local",
                    "device_path": "unknown",
                    "servers": None,
                    "cloud_platform_region": None,
                }
            }
        },
    )
    assert fixed.status_code == 200
    submit = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert submit.status_code == 201, submit.text
    assert submit.json()["state"] == "current"


# ---------------------------------------------------------------------------
# Duplicate submit / stale recommendation / immutability
# ---------------------------------------------------------------------------
def test_duplicate_submit_and_stale_recommendation_after_edit(
    client: TestClient, tmp_settings
) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    draft = _create_draft(client, _draft_data(payload))
    draft_id = draft["draft_id"]

    first = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert first.status_code == 201, first.text
    first_body = first.json()
    first_trace_id = first_body["snapshot_trace_id"]
    first_recommendation_id = first_body["recommendation_id"]

    duplicate = _assert_unified_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/submit"),
        409,
        "wizard_already_submitted",
    )
    assert duplicate["details"]["snapshot_trace_id"] == first_trace_id
    assert _row_counts(tmp_settings.db_path) == (1, 1)

    # Edit the input: the old recommendation is explicitly stale.
    changed_project = copy.deepcopy(payload["project"])
    changed_project["project_name"] = "Changed project"
    edited = client.patch(
        f"{WIZARD}/drafts/{draft_id}",
        json={"draft_data": {"project": changed_project}, "expected_revision": 1},
    )
    assert edited.status_code == 200
    assert edited.json()["status"] == "editing"
    assert edited.json()["revision"] == 2
    assert edited.json()["submission"]["stale"] is True
    assert edited.json()["submission"]["stale_reason"] == "draft_modified"

    stale_read = client.get(f"{WIZARD}/drafts/{draft_id}/recommendation")
    assert stale_read.status_code == 200
    stale = stale_read.json()
    assert stale["state"] == "stale"
    assert stale["stale"] is True
    assert stale["stale_reason"] == "draft_modified"
    assert stale["recommendation_id"] == first_recommendation_id
    stale_error = _assert_unified_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        409,
        "wizard_recommendation_stale",
    )
    assert stale_error["details"]["stale"] is True
    assert stale_error["details"]["snapshot_trace_id"] == first_trace_id

    # The old snapshot/recommendation remain immutable and readable verbatim.
    old_profile = client.get(f"{PROFILES_PATH}/{first_trace_id}")
    assert old_profile.status_code == 200
    assert old_profile.json()["profile"]["project"]["project_name"] != "Changed project"
    old_recommendation = client.get(f"{RECOMMENDATIONS_PATH}/{first_recommendation_id}")
    assert old_recommendation.status_code == 200
    assert old_recommendation.json() == first_body["recommendation"]

    # Resubmitting the changed revision creates a new snapshot and recommendation.
    second = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert second.status_code == 201, second.text
    second_body = second.json()
    assert second_body["snapshot_trace_id"] != first_trace_id
    assert second_body["snapshot_trace_id"].endswith("_r2")
    assert second_body["recommendation_id"] != first_recommendation_id
    assert second_body["state"] == "current"
    assert second_body["snapshot"]["profile"]["project"]["project_name"] == "Changed project"
    assert _row_counts(tmp_settings.db_path) == (2, 2)


def test_snapshot_references_are_draft_scoped(client: TestClient) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    first = _create_draft(client, _draft_data(payload))
    second = _create_draft(client, _draft_data(payload))
    first_id = first["draft_id"]
    second_id = second["draft_id"]
    first_submit = client.post(f"{WIZARD}/drafts/{first_id}/submit")
    assert first_submit.status_code == 201
    first_trace = first_submit.json()["snapshot_trace_id"]
    second_submit = client.post(f"{WIZARD}/drafts/{second_id}/submit")
    assert second_submit.status_code == 201

    _assert_unified_error(
        client.get(
            f"{WIZARD}/drafts/{second_id}/snapshot",
            params={"snapshot_trace_id": first_trace},
        ),
        403,
        "wizard_snapshot_mismatch",
    )
    _assert_unified_error(
        client.get(
            f"{WIZARD}/drafts/{second_id}/recommendation",
            params={"snapshot_trace_id": first_trace},
        ),
        403,
        "wizard_snapshot_mismatch",
    )
    _assert_unified_error(
        client.post(
            f"{WIZARD}/drafts/{second_id}/recommendation",
            json={"snapshot_trace_id": first_trace},
        ),
        403,
        "wizard_snapshot_mismatch",
    )
    _assert_unified_error(
        client.get(
            f"{WIZARD}/drafts/{second_id}/snapshot",
            params={"snapshot_trace_id": "wiz_missing_r1"},
        ),
        404,
        "wizard_snapshot_not_found",
    )
    _assert_unified_error(
        client.get(f"{WIZARD}/drafts/wizd_missing"),
        404,
        "wizard_draft_not_found",
    )
    _assert_unified_error(
        client.post(f"{WIZARD}/drafts/wizd_missing/validate"),
        404,
        "wizard_draft_not_found",
    )
    own = client.get(
        f"{WIZARD}/drafts/{second_id}/snapshot",
        params={"snapshot_trace_id": second_submit.json()["snapshot_trace_id"]},
    )
    assert own.status_code == 200
    assert own.json()["snapshot_trace_id"] == second_submit.json()["snapshot_trace_id"]


# ---------------------------------------------------------------------------
# Validation / error contract
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "case_name, mutate, expected_field_prefix",
    [
        (
            "negative",
            lambda p: p["workload"]["daily_active_users"].__setitem__("lower", -1),
            "workload.",
        ),
        (
            "inverted_range",
            lambda p: (
                p["workload"]["daily_active_users"].__setitem__("lower", 10),
                p["workload"]["daily_active_users"].__setitem__("upper", 1),
            ),
            "workload.",
        ),
        (
            "unknown_enum",
            lambda p: p["project"].__setitem__("industry", "not_a_real_industry"),
            "project.",
        ),
        (
            "wrong_type",
            lambda p: p["project"].__setitem__("main_scenarios", "not-a-list"),
            "project.",
        ),
    ],
)
def test_invalid_draft_values_are_rejected_without_echoing_input(
    client: TestClient,
    case_name: str,
    mutate,
    expected_field_prefix: str,
) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    mutate(payload)
    marker = "SENSITIVE-MARKER-9f31"
    payload["project"]["project_name"] = marker
    response = client.post(
        f"{WIZARD}/drafts",
        json={"title": "bad", "draft_data": {"project": payload["project"], "workload": payload["workload"]}},
    )
    error = _assert_unified_error(response, 422, "wizard_draft_invalid")
    assert error["details"]["errors"]
    assert any(
        item["field"].startswith(expected_field_prefix)
        for item in error["details"]["errors"]
    )
    assert marker not in response.text
    assert set(error["details"]["errors"][0]) == {"field", "message", "type"}


def test_nan_infinity_unknown_keys_and_bad_steps_are_rejected(
    client: TestClient,
) -> None:
    draft = _create_draft(client)
    draft_id = draft["draft_id"]

    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    workload_json = json.dumps(payload["workload"]).replace(
        '"upper": 10', '"upper": NaN', 1
    )
    raw_body = (
        '{"draft_data": {"workload": '
        + workload_json
        + "}, \"current_step\": 3}"
    )
    response = client.put(
        f"{WIZARD}/drafts/{draft_id}",
        content=raw_body,
        headers={"content-type": "application/json"},
    )
    _assert_unified_error(response, 422, "wizard_draft_invalid")

    inf_body = (
        '{"draft_data": {"workload": '
        + json.dumps(payload["workload"]).replace('"upper": 10', '"upper": Infinity', 1)
        + "}}"
    )
    response = client.put(
        f"{WIZARD}/drafts/{draft_id}",
        content=inf_body,
        headers={"content-type": "application/json"},
    )
    _assert_unified_error(response, 422, "wizard_draft_invalid")

    # Server-managed envelope keys and unknown fields are rejected.
    for bad_key in ("schema_version", "trace_id", "source_versions", "created_at", "other"):
        response = client.put(
            f"{WIZARD}/drafts/{draft_id}",
            json={"draft_data": {bad_key: "x"}},
        )
        error = _assert_unified_error(response, 422, "wizard_draft_invalid")
        assert any(
            item["type"] == "extra_forbidden" for item in error["details"]["errors"]
        )

    # Bad step values.
    response = client.put(
        f"{WIZARD}/drafts/{draft_id}", json={"current_step": 9}
    )
    _assert_unified_error(response, 422, "validation_error")
    response = client.put(
        f"{WIZARD}/drafts/{draft_id}", json={"current_step": True}
    )
    _assert_unified_error(response, 422, "validation_error")
    response = client.post(f"{WIZARD}/drafts/{draft_id}/validate/step/0")
    _assert_unified_error(response, 422, "wizard_draft_invalid")
    response = client.post(f"{WIZARD}/drafts/{draft_id}/validate/step/9")
    _assert_unified_error(response, 422, "wizard_draft_invalid")

    # Unknown request fields and malformed JSON use the shared validation error.
    response = client.post(f"{WIZARD}/drafts", json={"unknown_field": 1})
    _assert_unified_error(response, 422, "validation_error")
    response = client.post(
        f"{WIZARD}/drafts",
        content="{not-json",
        headers={"content-type": "application/json"},
    )
    _assert_unified_error(response, 422, "validation_error")

    # Empty update and expected_revision conflicts.
    response = client.put(f"{WIZARD}/drafts/{draft_id}", json={})
    _assert_unified_error(response, 422, "wizard_draft_invalid")
    response = client.put(
        f"{WIZARD}/drafts/{draft_id}",
        json={"current_step": 2, "expected_revision": 99},
    )
    error = _assert_unified_error(response, 409, "wizard_revision_conflict")
    assert error["details"] == {"draft_id": draft_id, "current_revision": 1}
    assert client.get(f"{WIZARD}/drafts/{draft_id}").json()["revision"] == 1


def test_submit_incomplete_draft_and_missing_resources(
    client: TestClient, tmp_settings
) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    draft = _create_draft(
        client, {"project": payload["project"]}
    )
    draft_id = draft["draft_id"]

    step2 = client.post(f"{WIZARD}/drafts/{draft_id}/validate/step/2")
    assert step2.status_code == 200
    assert step2.json()["status"] == "incomplete"
    assert step2.json()["complete"] is False
    assert step2.json()["missing_fields"]

    final = client.post(f"{WIZARD}/drafts/{draft_id}/validate")
    assert final.status_code == 200
    assert final.json()["status"] == "incomplete"
    assert final.json()["can_submit"] is False
    assert final.json()["assessment"] is None
    assert final.json()["workload_profile"] is None
    assert final.json()["missing_fields"]

    submit_error = _assert_unified_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/submit"),
        409,
        "wizard_draft_incomplete",
    )
    assert submit_error["details"]["status"] == "incomplete"
    assert submit_error["details"]["missing_fields"]
    assert _row_counts(tmp_settings.db_path) == (0, 0)
    assert client.get(f"{WIZARD}/drafts/{draft_id}").json()["status"] == "editing"

    _assert_unified_error(
        client.get(f"{WIZARD}/drafts/{draft_id}/snapshot"),
        404,
        "wizard_snapshot_not_found",
    )
    _assert_unified_error(
        client.get(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        404,
        "wizard_recommendation_not_found",
    )
    _assert_unified_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        409,
        "wizard_not_submitted",
    )
    _assert_unified_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/recommendation", json={}),
        409,
        "wizard_not_submitted",
    )

    # An unsaved override can be validated without mutating the stored draft.
    override = _draft_data(payload)
    validated = client.post(
        f"{WIZARD}/drafts/{draft_id}/validate", json={"draft_data": override}
    )
    assert validated.status_code == 200
    assert validated.json()["status"] == "ready"
    assert client.get(f"{WIZARD}/drafts/{draft_id}").json()["revision"] == 1
    assert client.get(f"{WIZARD}/drafts/{draft_id}").json()["draft_data"] == {
        "project": payload["project"]
    }


def test_draft_save_endpoint_and_existing_profile_api_still_work(
    client: TestClient,
) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    draft = _create_draft(client)
    draft_id = draft["draft_id"]
    save = client.post(
        f"{WIZARD}/drafts/{draft_id}/save",
        json={
            "draft_data": {"workload": payload["workload"]},
            "current_step": 3,
        },
    )
    assert save.status_code == 200
    assert save.json()["current_step"] == 3
    assert save.json()["revision"] == 2
    assert list(save.json()["draft_data"]) == ["workload"]

    # Existing stage 1-3 API: bare CompanyProfile save/read + recommend.
    profile = CompanyProfile.model_validate(payload)
    save_profile = client.post(
        PROFILES_PATH, json=profile.model_dump(mode="json")
    )
    assert save_profile.status_code == 201
    trace_id = profile.trace_id
    recommendation = client.post(
        RECOMMENDATIONS_PATH, json={"trace_id": trace_id}
    )
    assert recommendation.status_code == 201
    assert recommendation.json()["references"]["input_trace_id"] == trace_id
    read_back = client.get(f"{PROFILES_PATH}/{trace_id}")
    assert read_back.status_code == 200
    assert read_back.json() == save_profile.json()
