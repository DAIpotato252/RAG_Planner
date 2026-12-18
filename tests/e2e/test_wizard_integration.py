"""Independent integration tests for the stage-4 eight-step wizard loop.

These tests complement ``test_wizard_api.py`` and ``test_wizard_pages.py`` by
walking the complete experience path at the HTTP contract level (HTML shell,
static script, draft creation, eight step saves, refresh restore, validation,
immutable snapshot, workload profile, traceable recommendation) and by
cross-checking the frontend metadata against backend validation.  No browser
runtime is available in the test environment; frontend-only behaviour is
locked through metadata/static-script contracts.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.core.config import Settings
from app.services.case_loader import load_case_bundle
from app.web.forms import build_wizard_meta

WIZARD = "/api/v1/wizard"
PROFILES_PATH = "/api/v1/company-profiles"
RECOMMENDATIONS_PATH = "/api/v1/recommendations"
GROUPS = (
    "project",
    "documents",
    "workload",
    "security",
    "deployment",
    "budget_preferences",
    "sample",
)
HOSTILE = '<script>alert("x")</script>'
SECRET_MARKER = "SECRET-MARKER-7c1f"

# Keys that legitimately differ between two equivalent runs (identifiers and
# timestamps).  Everything else in the compared subtrees must be identical.
VOLATILE_KEYS = frozenset(
    {
        "id",
        "trace_id",
        "created_at",
        "updated_at",
        "saved_at",
        "recommendation_id",
        "snapshot_id",
        "input_snapshot_id",
        "input_trace_id",
        "source_versions",
        "references",
        "binding",
        "snapshot_trace_id",
        "price_snapshot_id",
        "rule_snapshot_id",
        "catalog_snapshot_id",
        "calculation_snapshot_id",
        "state",
        "stale",
        "stale_reason",
        "draft_id",
        "revision",
        "draft_revision",
        "snapshot_draft_revision",
        "draft_content_digest",
    }
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
@pytest.fixture
def client(tmp_settings: Any) -> TestClient:
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


def _profile_payload(case_id: str, variant: int = 0) -> dict[str, Any]:
    profile = load_case_bundle(case_id).variants[variant].input
    return profile.model_dump(mode="json")


def _draft_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = {group: copy.deepcopy(payload[group]) for group in GROUPS}
    data["assumptions"] = copy.deepcopy(payload.get("assumptions", []))
    data["confidence"] = payload.get("confidence", "medium")
    return data


def _case_data(case_id: str, variant: int = 0) -> dict[str, Any]:
    return _draft_data(_profile_payload(case_id, variant))


def _assert_error(response: Any, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "details", "trace_id"}
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    assert error["trace_id"]
    assert response.headers["x-request-id"] == error["trace_id"]
    return error


def _create_draft(
    client: TestClient,
    draft_data: dict[str, Any] | None = None,
    title: str = "集成验收草稿",
) -> dict[str, Any]:
    response = client.post(
        f"{WIZARD}/drafts",
        json={"title": title, "draft_data": draft_data or {}, "current_step": 1},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _get_draft(client: TestClient, draft_id: str) -> dict[str, Any]:
    response = client.get(f"{WIZARD}/drafts/{draft_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _fill_all_steps(
    client: TestClient, draft_id: str, data: dict[str, Any]
) -> dict[str, Any]:
    """Save the seven form groups and the envelope, as the wizard script does."""
    last: dict[str, Any] | None = None
    for index, group in enumerate(GROUPS):
        response = client.patch(
            f"{WIZARD}/drafts/{draft_id}",
            json={
                "draft_data": {group: copy.deepcopy(data[group])},
                "current_step": min(index + 2, 8),
            },
        )
        assert response.status_code == 200, response.text
        last = response.json()
        assert last["draft_data"][group] == data[group]
    final = client.patch(
        f"{WIZARD}/drafts/{draft_id}",
        json={
            "draft_data": {
                "assumptions": copy.deepcopy(data.get("assumptions", [])),
                "confidence": data.get("confidence", "medium"),
            },
            "current_step": 8,
        },
    )
    assert final.status_code == 200, final.text
    return final.json()


def _submit_ready_draft(
    client: TestClient, case_id: str, variant: int = 0
) -> dict[str, Any]:
    data = _case_data(case_id, variant)
    draft = _create_draft(client, data)
    response = client.post(f"{WIZARD}/drafts/{draft['draft_id']}/submit")
    assert response.status_code == 201, response.text
    return {
        "draft": draft,
        "data": data,
        "response": response.json(),
    }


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


def _walk_fields(fields: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for field in fields:
        yield field
        for child in field.get("fields") or []:
            yield from _walk_fields([child])


def _field_map(meta: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    meta = meta or build_wizard_meta()
    fields: list[dict[str, Any]] = []
    for step in meta["steps"]:
        fields.extend(_walk_fields(step["fields"]))
    return {field["path"]: field for field in fields}


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _scrub(item)
            for key, item in value.items()
            if key not in VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


def _known_range(lower: Any, upper: Any, unit: str) -> dict[str, Any]:
    return {
        "value_status": "known",
        "preset": None,
        "lower": lower,
        "upper": upper,
        "lower_inclusive": True,
        "upper_inclusive": True,
        "unit": unit,
    }


def _analysis_import() -> dict[str, Any]:
    return {
        "confirmed": True,
        "measured": {
            "file_formats": ["pdf", "word"],
            "languages": ["chinese", "english"],
            "scan_ratio": _known_range(0, 10, "percent"),
            "table_ratio": _known_range(0, 5, "percent"),
            "page_count": _known_range(10, 20, "pages"),
            "text_density_chars_per_page": 800,
            "failed_file_count": 1,
        },
        "manual_estimate": {"page_count": _known_range(20, 30, "pages")},
    }


def _blocked_data() -> dict[str, Any]:
    payload = _profile_payload("case_02_no_egress_no_gpu")
    payload["deployment"]["deployment_mode"] = "public_model_api"
    payload["security"]["external_service_permission"] = "allowed_specific"
    payload["security"]["external_service_regions"] = ["domestic_only"]
    return _draft_data(payload)


def _js() -> str:
    path = Path(__file__).resolve().parents[2] / "app" / "static" / "wizard" / "wizard.js"
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Complete loop: HTML shell -> eight steps -> refresh -> snapshot -> result
# ---------------------------------------------------------------------------
def test_full_loop_through_pages_with_custom_range_other_text_and_traceability(
    client: TestClient, tmp_settings: Any
) -> None:
    # Entry points: / redirects to the wizard landing page with embedded meta.
    root = client.get("/", follow_redirects=False)
    assert root.status_code == 307
    assert root.headers["location"] == "/wizard"

    landing = client.get("/wizard")
    assert landing.status_code == 200
    assert landing.headers["content-type"].startswith("text/html")
    assert '<script src="/static/wizard/wizard.js"></script>' in landing.text
    assert 'id="wizard-meta"' in landing.text
    meta = json.loads(
        landing.text.split('<script id="wizard-meta" type="application/json">', 1)[1]
        .split("</script>", 1)[0]
    )
    assert [step["step"] for step in meta["steps"]] == list(range(1, 9))
    script = client.get("/static/wizard/wizard.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]

    # Create a draft with a hostile title and fill steps 1..7 with a custom
    # range and an "other" free-text value.
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    custom_users = _known_range(15, 45, "people")
    payload["project"]["industry"] = "other"
    payload["project"]["industry_other"] = "集成测试行业 " + HOSTILE
    payload["project"]["project_name"] = "集成验收项目"
    payload["workload"]["daily_active_users"] = copy.deepcopy(custom_users)
    data = _draft_data(payload)

    draft = _create_draft(client, title="集成验收草稿 " + HOSTILE)
    draft_id = draft["draft_id"]
    assert draft["status"] == "editing"
    assert draft["revision"] == 1
    assert draft["submission"] is None

    page = client.get(f"/wizard/{draft_id}")
    assert page.status_code == 200
    assert f'data-draft-id="{draft_id}"' in page.text

    # Landing page lists the draft (recents) and escapes the hostile title.
    listing = client.get("/wizard")
    assert "\\u003cscript\\u003e" in listing.text
    assert HOSTILE not in listing.text
    drafts_raw = listing.text.split(
        '<script id="wizard-drafts" type="application/json">', 1
    )[1].split("</script>", 1)[0]
    drafts = json.loads(drafts_raw)
    row = next(row for row in drafts if row["draft_id"] == draft_id)
    assert row["title"] == "集成验收草稿 " + HOSTILE
    assert row["status"] == "editing"

    # Per-step save: each PUT updates revision and the next GET (as a page
    # refresh would do) restores exactly what was saved.
    expected_revision = 1
    for index, group in enumerate(GROUPS):
        response = client.patch(
            f"{WIZARD}/drafts/{draft_id}",
            json={
                "draft_data": {group: copy.deepcopy(data[group])},
                "current_step": min(index + 2, 8),
                "expected_revision": expected_revision,
            },
        )
        assert response.status_code == 200, response.text
        saved = response.json()
        expected_revision += 1
        assert saved["revision"] == expected_revision
        assert saved["draft_data"][group] == data[group]
        # Page refresh: HTML shell is re-served and the API reads the draft.
        refreshed = client.get(f"/wizard/{draft_id}")
        assert refreshed.status_code == 200
        restored = _get_draft(client, draft_id)
        assert restored["draft_data"][group] == data[group]
        assert restored["revision"] == expected_revision
    final_save = client.patch(
        f"{WIZARD}/drafts/{draft_id}",
        json={
            "draft_data": {
                "assumptions": data["assumptions"],
                "confidence": data["confidence"],
            },
            "current_step": 8,
        },
    )
    assert final_save.status_code == 200
    expected_revision += 1
    assert final_save.json()["revision"] == expected_revision
    assert final_save.json()["current_step"] == 8

    # Step-by-step validation: all seven input steps are complete.
    for step in range(1, 8):
        validated_step = client.post(f"{WIZARD}/drafts/{draft_id}/validate/step/{step}")
        assert validated_step.status_code == 200, validated_step.text
        assert validated_step.json()["status"] == "complete", (
            step,
            validated_step.json(),
        )
        assert validated_step.json()["complete"] is True

    final_validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate")
    assert final_validation.status_code == 200
    validation = final_validation.json()
    assert validation["status"] == "ready"
    assert validation["complete"] is True
    assert validation["can_submit"] is True
    assert validation["revision"] == expected_revision
    assert validation["errors"] == []
    assert validation["missing_fields"] == []
    assert validation["assessment"]["status"] == "ready"
    assert [item["step"] for item in validation["step_results"]] == list(range(1, 9))
    assert all(item["status"] == "complete" for item in validation["step_results"])
    snapshot_trace_id = validation["snapshot_trace_id"]
    assert snapshot_trace_id.startswith("wiz_")
    workload = validation["workload_profile"]
    assert workload is not None
    assert workload["trace_id"] == snapshot_trace_id
    assert workload["snapshot_id"].startswith("profile_")
    assert workload["formula_registry_version"] == "1.0.0"
    # Custom range 15..45 flows into the daily request volume formula.
    questions = payload["workload"]["questions_per_user_per_day"]
    requests_range = workload["request_volume"]["daily_requests"]["value_range"]
    assert requests_range["lower"] == pytest.approx(15 * questions["lower"])
    assert requests_range["upper"] == pytest.approx(45 * questions["upper"])

    # Submit: 201 with immutable snapshot, workload profile and recommendation.
    submitted_response = client.post(
        f"{WIZARD}/drafts/{draft_id}/submit",
        json={"expected_revision": expected_revision},
    )
    assert submitted_response.status_code == 201, submitted_response.text
    submitted = submitted_response.json()
    assert submitted["status"] == "submitted"
    assert submitted["state"] == "current"
    assert submitted["stale"] is False
    assert submitted["snapshot_trace_id"] == snapshot_trace_id
    assert submitted["snapshot"]["trace_id"] == snapshot_trace_id
    snapshot_profile = submitted["snapshot"]["profile"]
    assert snapshot_profile["trace_id"] == snapshot_trace_id
    assert snapshot_profile["project"]["project_name"] == "集成验收项目"
    assert snapshot_profile["project"]["industry"] == "other"
    assert snapshot_profile["project"]["industry_other"] == "集成测试行业 " + HOSTILE
    assert snapshot_profile["workload"]["daily_active_users"]["lower"] == 15
    assert snapshot_profile["workload"]["daily_active_users"]["upper"] == 45
    assert snapshot_profile["workload"]["daily_active_users"]["preset"] is None

    recommendation = submitted["recommendation"]
    recommendation_id = submitted["recommendation_id"]
    assert recommendation["id"] == recommendation_id
    assert recommendation["trace_id"] == snapshot_trace_id
    assert recommendation["status"] in {"recommended", "partial"}
    tiers = {tier["tier"]: tier for tier in recommendation["tiers"]}
    assert set(tiers) == {"economic", "balanced", "high_quality"}
    assert any(tier["status"] == "generated" for tier in tiers.values())
    for tier in tiers.values():
        assert tier["status"] in {"generated", "not_generated"}
        if tier["status"] == "generated":
            solution = tier["solution"]
            assert solution is not None
            for key in (
                "architecture_template_id",
                "architecture_template_version",
                "components",
                "cost_estimate",
                "quality_gate",
                "rationale",
                "resource_requirements",
                "risks",
                "summary",
            ):
                assert key in solution, key
            assert solution["cost_estimate"]["status"] == "unknown"
        else:
            assert tier["solution"] is None
    for key in (
        "required_confirmations",
        "excluded_options",
        "risks",
        "missing_information",
        "assumptions",
        "confidence",
    ):
        assert key in recommendation, key

    # Result binding: trace id, snapshot, rules, architecture and catalog
    # versions are all pinned and consistent.
    binding = submitted["binding"]
    assert binding["draft_id"] == draft_id
    assert binding["draft_revision"] == expected_revision
    assert binding["snapshot_draft_revision"] == expected_revision
    assert binding["snapshot_trace_id"] == snapshot_trace_id
    assert binding["trace_id"] == snapshot_trace_id
    assert binding["recommendation_id"] == recommendation_id
    assert binding["input_trace_id"] == snapshot_trace_id
    assert binding["input_snapshot_id"] == submitted["snapshot"]["input_snapshot_id"]
    assert binding["input_reference_snapshot_id"]
    assert binding["workload_trace_id"] == snapshot_trace_id
    assert binding["workload_snapshot_id"] == workload["snapshot_id"]
    assert binding["workload_formula_registry_version"] == "1.0.0"
    for key in (
        "rule_set_id",
        "rule_set_version",
        "rule_snapshot_id",
        "catalog_snapshot_id",
        "calculation_snapshot_id",
        "draft_content_digest",
        "rule_versions",
        "catalog_versions",
        "architecture_versions",
    ):
        assert binding[key], key
    assert binding["stale"] is False
    references = recommendation["references"]
    assert references["input_trace_id"] == snapshot_trace_id
    assert references["input_snapshot_id"] == binding["input_snapshot_id"]
    assert references["rule_snapshot_id"] == binding["rule_snapshot_id"]
    assert references["catalog_snapshot_id"] == binding["catalog_snapshot_id"]
    assert references["calculation_snapshot_id"] == binding["calculation_snapshot_id"]
    assert references["rule_set_version"] == binding["rule_set_version"]

    # Traceable reads: wizard endpoints and stage 1-3 APIs agree verbatim.
    refreshed_draft = _get_draft(client, draft_id)
    assert refreshed_draft["status"] == "submitted"
    assert refreshed_draft["submission"]["stale"] is False
    assert refreshed_draft["submission"]["snapshot_trace_id"] == snapshot_trace_id
    stored_recommendation = client.get(
        f"{WIZARD}/drafts/{draft_id}/recommendation"
    )
    assert stored_recommendation.status_code == 200
    assert stored_recommendation.json()["state"] == "current"
    assert stored_recommendation.json()["recommendation_id"] == recommendation_id
    snapshot_read = client.get(f"{WIZARD}/drafts/{draft_id}/snapshot")
    assert snapshot_read.status_code == 200
    assert snapshot_read.json()["snapshot_trace_id"] == snapshot_trace_id
    profile_read = client.get(f"{PROFILES_PATH}/{snapshot_trace_id}")
    assert profile_read.status_code == 200
    assert profile_read.json()["profile"] == snapshot_profile
    recommendation_read = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}")
    assert recommendation_read.status_code == 200
    assert recommendation_read.json() == recommendation
    trace_read = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}/trace")
    assert trace_read.status_code == 200
    assert _row_counts(tmp_settings.db_path) == (1, 1)

    # Duplicate submit of an unmodified submitted draft is rejected.
    duplicate = _assert_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/submit"),
        409,
        "wizard_already_submitted",
    )
    assert duplicate["details"]["snapshot_trace_id"] == snapshot_trace_id

    # Edit after submission: the old result is explicitly stale, not silently
    # reused, and remains immutable for traceability.
    cleanup_project = copy.deepcopy(payload["project"])
    cleanup_project["industry"] = "retail"
    cleanup_project["industry_other"] = None
    edited = client.patch(
        f"{WIZARD}/drafts/{draft_id}",
        json={
            "draft_data": {"project": cleanup_project},
            "expected_revision": expected_revision,
        },
    )
    assert edited.status_code == 200, edited.text
    edited_body = edited.json()
    edited_revision = edited_body["revision"]
    assert edited_revision == expected_revision + 1
    assert edited_body["status"] == "editing"
    assert edited_body["submission"]["stale"] is True
    assert edited_body["submission"]["stale_reason"] == "draft_modified"

    stale_read = client.get(f"{WIZARD}/drafts/{draft_id}/recommendation")
    assert stale_read.status_code == 200
    stale = stale_read.json()
    assert stale["state"] == "stale"
    assert stale["stale"] is True
    assert stale["recommendation_id"] == recommendation_id
    stale_error = _assert_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        409,
        "wizard_recommendation_stale",
    )
    assert stale_error["details"]["snapshot_trace_id"] == snapshot_trace_id
    assert _row_counts(tmp_settings.db_path) == (1, 1)
    # Old snapshot/recommendation stay readable and unchanged.
    assert client.get(f"{PROFILES_PATH}/{snapshot_trace_id}").json()[
        "profile"
    ] == snapshot_profile
    assert (
        client.get(f"{RECOMMENDATIONS_PATH}/{recommendation_id}").json()
        == recommendation
    )

    # Re-submitting the edited revision creates a new immutable snapshot and
    # recommendation; the input cleanup is reflected.
    second_response = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert second_response.status_code == 201, second_response.text
    second = second_response.json()
    assert second["state"] == "current"
    assert second["snapshot_trace_id"] != snapshot_trace_id
    assert second["snapshot_trace_id"].endswith(f"_r{edited_revision}")
    assert second["recommendation_id"] != recommendation_id
    assert second["snapshot"]["profile"]["project"]["industry"] == "retail"
    assert second["snapshot"]["profile"]["project"]["industry_other"] is None
    assert second["binding"]["snapshot_trace_id"] == second["snapshot_trace_id"]
    assert _row_counts(tmp_settings.db_path) == (2, 2)


# ---------------------------------------------------------------------------
# Frontend metadata <-> backend validation consistency
# ---------------------------------------------------------------------------
def test_metadata_constraints_match_backend_validation(client: TestClient) -> None:
    fields = _field_map()

    # ---- text: max_length / pattern -------------------------------------
    name_field = fields["project.project_name"]
    max_length = name_field["max_length"]
    assert max_length == 100
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    draft = _create_draft(client)
    draft_id = draft["draft_id"]

    def patch_group(group: str, value: dict[str, Any]) -> Any:
        return client.patch(
            f"{WIZARD}/drafts/{draft_id}",
            json={"draft_data": {group: value}},
        )

    too_long = copy.deepcopy(payload["project"])
    too_long["project_name"] = "a" * (max_length + 1)
    error = _assert_error(patch_group("project", too_long), 422, "wizard_draft_invalid")
    assert any(
        item["field"].startswith("project.project_name")
        for item in error["details"]["errors"]
    )
    blank = copy.deepcopy(payload["project"])
    blank["project_name"] = "   "
    error = _assert_error(patch_group("project", blank), 422, "wizard_draft_invalid")
    assert any(
        item["field"].startswith("project.project_name")
        for item in error["details"]["errors"]
    )
    newline = copy.deepcopy(payload["project"])
    newline["project_name"] = "第一行\n第二行"
    _assert_error(patch_group("project", newline), 422, "wizard_draft_invalid")
    exact = copy.deepcopy(payload["project"])
    exact["project_name"] = "a" * max_length
    accepted = patch_group("project", exact)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["draft_data"]["project"]["project_name"] == "a" * max_length

    # ---- range: integer bounds, min/max and allow_zero ------------------
    users_field = fields["workload.daily_active_users"]
    allowed = users_field["allowed_range"]
    assert allowed == {"min": 0, "max": 1_000_000_000, "integer": True, "allow_zero": True}
    for bad_lower, bad_upper in (
        (-1, 10),
        (0, allowed["max"] + 1),
        (1.5, 10),
    ):
        range_value = copy.deepcopy(payload["workload"])
        range_value["daily_active_users"] = _known_range(bad_lower, bad_upper, "people")
        range_value["daily_active_users"]["lower_inclusive"] = True
        response = patch_group("workload", range_value)
        error = _assert_error(response, 422, "wizard_draft_invalid")
        assert error["details"]["errors"], (bad_lower, bad_upper)
        assert all(
            item["field"].startswith("workload.") for item in error["details"]["errors"]
        ), error["details"]["errors"]
        assert SECRET_MARKER not in response.text
    for good_lower, good_upper in (
        (allowed["min"], 10),
        (allowed["max"] - 10, allowed["max"]),
    ):
        range_value = copy.deepcopy(payload["workload"])
        range_value["daily_active_users"] = _known_range(good_lower, good_upper, "people")
        accepted = patch_group("workload", range_value)
        assert accepted.status_code == 200, accepted.text
        saved = accepted.json()["draft_data"]["workload"]["daily_active_users"]
        assert (saved["lower"], saved["upper"]) == (good_lower, good_upper)
        assert saved["value_status"] == "known"
        assert saved["preset"] is None

    # ---- enum options: choice list matches backend ----------------------
    industry_field = fields["project.industry"]
    option_values = [option["value"] for option in industry_field["options"]]
    assert "other" in option_values
    assert "not_an_option" not in option_values
    bad_industry = copy.deepcopy(payload["project"])
    bad_industry["industry"] = "not_an_option"
    error = _assert_error(
        patch_group("project", bad_industry), 422, "wizard_draft_invalid"
    )
    assert any(
        item["field"] == "project.industry" for item in error["details"]["errors"]
    )

    # The "other" companion field is shown only when industry == "other"; a
    # leftover hidden value is never silently accepted by validation.
    other_field = fields["project.industry_other"]
    assert other_field["show_when"] == {"path": "project.industry", "equals": "other"}
    with_other = copy.deepcopy(payload["project"])
    with_other["industry"] = "other"
    with_other["industry_other"] = "自定义行业"
    assert patch_group("project", with_other).status_code == 200
    stale_other = copy.deepcopy(payload["project"])
    stale_other["industry"] = "retail"
    stale_other["industry_other"] = "残留的隐藏字段"
    response = patch_group("project", stale_other)
    if response.status_code == 200:
        validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate").json()
        assert validation["status"] == "invalid"
        assert validation["can_submit"] is False
        assert any(
            item["field"].startswith("project") for item in validation["errors"]
        )
    else:
        error = _assert_error(response, 422, "wizard_draft_invalid")
        assert any(
            item["field"].startswith("project") for item in error["details"]["errors"]
        )
    cleaned = copy.deepcopy(payload["project"])
    cleaned["industry"] = "retail"
    cleaned["industry_other"] = None
    accepted = patch_group("project", cleaned)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["draft_data"]["project"]["industry_other"] is None

    # ---- priority rank: four unique options, default order --------------
    rank_field = fields["budget_preferences.preference_ranking"]
    assert sorted(option["value"] for option in rank_field["options"]) == sorted(
        rank_field["default_order"]
    )
    valid_ranking = copy.deepcopy(payload["budget_preferences"]["preference_ranking"])
    assert valid_ranking["value_status"] == "known"
    rank_order = valid_ranking["order"]
    assert sorted(rank_order) == sorted(rank_field["default_order"])
    duplicate = copy.deepcopy(payload["budget_preferences"])
    duplicate["preference_ranking"] = copy.deepcopy(valid_ranking)
    duplicate["preference_ranking"]["order"] = [
        rank_order[0],
        rank_order[0],
        rank_order[1],
        rank_order[2],
    ]
    error = _assert_error(
        patch_group("budget_preferences", duplicate), 422, "wizard_draft_invalid"
    )
    assert any(
        item["field"].startswith("budget_preferences.preference_ranking")
        for item in error["details"]["errors"]
    )
    short = copy.deepcopy(payload["budget_preferences"])
    short["preference_ranking"] = copy.deepcopy(valid_ranking)
    short["preference_ranking"]["order"] = rank_order[:2]
    error = _assert_error(
        patch_group("budget_preferences", short), 422, "wizard_draft_invalid"
    )
    assert any(
        item["field"].startswith("budget_preferences.preference_ranking")
        for item in error["details"]["errors"]
    )
    accepted = patch_group("budget_preferences", copy.deepcopy(payload["budget_preferences"]))
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["draft_data"]["budget_preferences"]["preference_ranking"] == (
        valid_ranking
    )

    # ---- tri-state: unknown is a first-class value, not coerced ---------
    tri_field = fields["security.must_acl_prefilter"]
    assert tri_field["options"] is not None
    assert [option["value"] for option in tri_field["options"]] == [True, False, "unknown"]
    unknown_security = copy.deepcopy(payload["security"])
    unknown_security["must_acl_prefilter"] = "unknown"
    accepted = patch_group("security", unknown_security)
    assert accepted.status_code == 200, accepted.text
    saved = _get_draft(client, draft_id)["draft_data"]["security"]
    assert saved["must_acl_prefilter"] == "unknown"
    assert saved["must_acl_prefilter"] is not False
    bad_security = copy.deepcopy(payload["security"])
    bad_security["must_acl_prefilter"] = "maybe"
    _assert_error(patch_group("security", bad_security), 422, "wizard_draft_invalid")

    # ---- analysis limits: numeric boundaries match metadata -------------
    size_field = fields["sample.analysis_limits.max_file_size_mb"]
    count_field = fields["sample.analysis_limits.max_file_count"]
    assert (size_field["min_value"], size_field["max_value"], size_field["integer"]) == (
        1,
        1_000_000,
        True,
    )
    assert (count_field["min_value"], count_field["max_value"], count_field["integer"]) == (
        1,
        1_000_000_000_000,
        True,
    )
    for path, bad_value in (
        ("max_file_size_mb", 0),
        ("max_file_size_mb", 1_000_001),
        ("max_file_size_mb", 1.5),
        ("max_file_count", 0),
        ("max_file_count", 1_000_000_000_001),
        ("max_file_count", 1.5),
    ):
        sample = copy.deepcopy(payload["sample"])
        sample["analysis_limits"] = {"max_file_size_mb": 100, "max_file_count": 10}
        sample["analysis_limits"][path] = bad_value
        error = _assert_error(patch_group("sample", sample), 422, "wizard_draft_invalid")
        assert any(
            item["field"] == f"sample.analysis_limits.{path}"
            for item in error["details"]["errors"]
        ), (path, bad_value, error["details"]["errors"])
    for max_size, max_count in ((1, 1), (1_000_000, 1_000_000_000_000)):
        sample = copy.deepcopy(payload["sample"])
        sample["analysis_limits"] = {
            "max_file_size_mb": max_size,
            "max_file_count": max_count,
        }
        accepted = patch_group("sample", sample)
        assert accepted.status_code == 200, accepted.text


# ---------------------------------------------------------------------------
# Multi-device / GPU groups and unknown / blocked / no-solution semantics
# ---------------------------------------------------------------------------
def test_multi_device_and_gpu_groups_roundtrip_through_snapshot(
    client: TestClient,
) -> None:
    fields = _field_map()
    servers_field = fields["deployment.servers"]
    assert servers_field["control"] == "device_group_list"
    assert servers_field["max_items"] == 64
    server_child_paths = {
        child["path"] for child in _walk_fields(servers_field["fields"])
    }
    gpu_field = fields["deployment.servers[].gpu"]
    assert gpu_field["control"] == "catalog_picker"
    cards_field = fields["deployment.servers[].gpu.cards"]
    assert cards_field["control"] == "device_group_list"
    assert cards_field["max_items"] == 16
    assert "deployment.servers[].gpu.cards[].catalog_id" in server_child_paths
    storage_field = fields["deployment.servers[].storage_groups"]
    assert storage_field["control"] == "device_group_list"
    assert storage_field["max_items"] == 16

    # Multiple server groups (case 06 has two server entries with counts 2/3).
    multi = _case_data("case_06_high_concurrency_service")
    payload = _profile_payload("case_06_high_concurrency_service")
    servers = payload["deployment"]["servers"]
    assert len(servers) == 2
    draft = _create_draft(client, multi)
    draft_id = draft["draft_id"]
    restored = _get_draft(client, draft_id)
    assert restored["draft_data"]["deployment"]["servers"] == servers
    validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate").json()
    assert validation["status"] == "ready"
    submitted = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert submitted.status_code == 201, submitted.text
    snapshot_servers = submitted.json()["snapshot"]["profile"]["deployment"]["servers"]
    assert snapshot_servers == servers
    assert [entry["count"] for entry in snapshot_servers] == [2, 3]

    # GPU groups: catalog GPU model with per-model cards survive the snapshot.
    gpu_data = _case_data("case_03_single_gpu_private")
    gpu_payload = _profile_payload("case_03_single_gpu_private")
    gpu_servers = gpu_payload["deployment"]["servers"]
    gpu = gpu_servers[0]["gpu"]
    assert gpu["mode"] == "catalog"
    assert gpu["cards"][0]["catalog_id"] == "nvidia-l40s-48g"
    gpu_field = _create_draft(client, gpu_data)
    gpu_draft_id = gpu_field["draft_id"]
    assert (
        _get_draft(client, gpu_draft_id)["draft_data"]["deployment"]["servers"]
        == gpu_servers
    )
    gpu_validation = client.post(f"{WIZARD}/drafts/{gpu_draft_id}/validate").json()
    assert gpu_validation["status"] == "ready"
    gpu_submit = client.post(f"{WIZARD}/drafts/{gpu_draft_id}/submit")
    assert gpu_submit.status_code == 201, gpu_submit.text
    snapshot_gpu = gpu_submit.json()["snapshot"]["profile"]["deployment"]["servers"][0][
        "gpu"
    ]
    assert snapshot_gpu["mode"] == "catalog"
    assert snapshot_gpu["cards"][0]["catalog_id"] == "nvidia-l40s-48g"
    assert snapshot_gpu["cards"][0]["count"] == 1
    assert snapshot_gpu["cards"][0]["memory_per_card_gb"] == 48.0


def test_blocked_draft_cannot_submit_even_with_tiny_workload(
    client: TestClient, tmp_settings: Any
) -> None:
    data = _blocked_data()
    # Make the workload tiny so a "conversion bypass" would be tempting.
    data["workload"]["daily_active_users"] = _known_range(1, 2, "people")
    draft = _create_draft(client, data, title="阻塞草稿")
    draft_id = draft["draft_id"]
    page = client.get(f"/wizard/{draft_id}")
    assert page.status_code == 200
    assert f'data-draft-id="{draft_id}"' in page.text
    listing = client.get("/wizard").text
    drafts_raw = listing.split(
        '<script id="wizard-drafts" type="application/json">', 1
    )[1].split("</script>", 1)[0]
    assert draft_id in {row["draft_id"] for row in json.loads(drafts_raw)}

    validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate")
    assert validation.status_code == 200
    validated = validation.json()
    assert validated["status"] == "blocked"
    assert validated["complete"] is True
    assert validated["can_submit"] is False
    assert validated["assessment"]["status"] == "blocked"
    conflict_codes = [
        item["code"] for item in validated["assessment"]["hard_conflicts"]
    ]
    assert "data_egress_public_api_conflict" in conflict_codes
    assert validated["workload_profile"] is not None  # estimates exist but...
    assert _row_counts(tmp_settings.db_path) == (0, 0)  # ...no formal result

    error = _assert_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/submit"),
        409,
        "wizard_draft_blocked",
    )
    details = error["details"]
    assert details["draft_id"] == draft_id
    assert details["assessment"]["status"] == "blocked"
    assert "data_egress_public_api_conflict" in [
        item["code"] for item in details["assessment"]["hard_conflicts"]
    ]
    assert _row_counts(tmp_settings.db_path) == (0, 0)

    # Still editable, and no snapshot/recommendation got created.
    after = _get_draft(client, draft_id)
    assert after["status"] == "editing"
    assert after["submission"] is None
    _assert_error(
        client.get(f"{WIZARD}/drafts/{draft_id}/snapshot"),
        404,
        "wizard_snapshot_not_found",
    )
    _assert_error(
        client.get(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        404,
        "wizard_recommendation_not_found",
    )
    _assert_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        409,
        "wizard_not_submitted",
    )

    # The page script carries the blocked-state UI markers and labels.
    script = _js()
    for marker in (
        "wizard_draft_blocked",
        "存在硬冲突，草稿被阻塞",
        "硬冲突（必须解决，否则不能提交）",
        "硬冲突",
    ):
        assert marker in script, marker
    meta = build_wizard_meta()
    assert meta["labels"]["recommendation_status"]["blocked_by_hard_conflict"]


def test_unknown_values_are_preserved_and_require_confirmation(
    client: TestClient,
) -> None:
    payload = _profile_payload("case_09_unknown_boundary_public_api")
    data = _draft_data(payload)
    draft = _create_draft(client, data, title="未知项草稿")
    draft_id = draft["draft_id"]
    assert client.get(f"/wizard/{draft_id}").status_code == 200

    validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate").json()
    assert validation["status"] == "ready"
    assert validation["can_submit"] is True
    assessment = validation["assessment"]
    assert "security.retrieval_chunks_egress_allowed" in assessment["unknown_fields"]
    confirmation_codes = [
        item.get("code") if isinstance(item, dict) else item
        for item in assessment["required_confirmations"]
    ]
    assert "unknown_data_boundary_public_api_confirmation" in confirmation_codes

    submit = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert submit.status_code == 201, submit.text
    submitted = submit.json()
    profile = submitted["snapshot"]["profile"]
    # The unknown value is stored verbatim, never downgraded to False/None.
    assert profile["security"]["retrieval_chunks_egress_allowed"] == "unknown"
    assert submitted["snapshot"]["assessment"]["unknown_fields"] == [
        "security.retrieval_chunks_egress_allowed"
    ]
    recommendation = submitted["recommendation"]
    assert recommendation["status"] == "recommended"
    assert recommendation["required_confirmations"]
    for tier in recommendation["tiers"]:
        solution = tier["solution"]
        if solution is None:
            continue
        for period in ("one_time", "monthly"):
            amount = solution["cost_estimate"][period]["amount"]
            assert amount["value_status"] == "unknown"
            assert amount["lower"] is None
            assert amount["upper"] is None

    # Egress permissions marked unknown are not silently treated as allowed:
    # they surface as required confirmations before/alongside the result.
    egress_unknown = _case_data("case_01_low_risk_low_load_low_budget")
    egress_unknown["deployment"]["deployment_mode"] = "public_model_api"
    egress_unknown["deployment"]["device_path"] = "unknown"
    egress_unknown["deployment"]["servers"] = None
    egress_unknown["security"]["external_service_permission"] = "allowed_specific"
    egress_unknown["security"]["external_service_regions"] = ["domestic_only"]
    for key in (
        "raw_documents_egress_allowed",
        "retrieval_chunks_egress_allowed",
        "user_query_egress_allowed",
        "model_output_egress_allowed",
    ):
        egress_unknown["security"][key] = "unknown"
    unknown_draft = _create_draft(client, egress_unknown)
    unknown_id = unknown_draft["draft_id"]
    unknown_validation = client.post(f"{WIZARD}/drafts/{unknown_id}/validate").json()
    assert unknown_validation["status"] == "ready"
    assert unknown_validation["can_submit"] is True
    unknown_codes = [
        item.get("code") if isinstance(item, dict) else item
        for item in unknown_validation["assessment"]["required_confirmations"]
    ]
    assert "unknown_data_boundary_public_api_confirmation" in unknown_codes
    unknown_submit = client.post(f"{WIZARD}/drafts/{unknown_id}/submit")
    assert unknown_submit.status_code == 201, unknown_submit.text
    unknown_profile = unknown_submit.json()["snapshot"]["profile"]
    for key in (
        "raw_documents_egress_allowed",
        "retrieval_chunks_egress_allowed",
        "user_query_egress_allowed",
        "model_output_egress_allowed",
    ):
        assert unknown_profile["security"][key] == "unknown", key
    assert unknown_submit.json()["recommendation"]["required_confirmations"]

    # The script renders unknown markers and never shows amounts for unknown
    # cost; keyword presence locks the page-side contract.
    script = _js()
    for marker in (
        "待确认事项",
        "标记为“不确定 / 未填写”的字段",
        "不展示金额",
        "成本未估算（状态：unknown）",
        "请勾选确认分析结果",
    ):
        assert marker in script, marker


def test_no_suitable_solution_is_preserved_and_rendered_contract(
    client: TestClient,
) -> None:
    data = _case_data("case_10_hard_budget_or_missing_info")
    draft = _create_draft(client, data, title="无方案草稿")
    draft_id = draft["draft_id"]
    assert client.get(f"/wizard/{draft_id}").status_code == 200
    validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate").json()
    assert validation["status"] == "ready"

    submit = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert submit.status_code == 201, submit.text
    submitted = submit.json()
    recommendation = submitted["recommendation"]
    assert recommendation["status"] == "no_suitable_solution"
    assert recommendation["no_solution"]
    assert all(tier["solution"] is None for tier in recommendation["tiers"])
    assert all(
        tier["status"] == "not_generated" for tier in recommendation["tiers"]
    )
    assert all(tier["not_generated_reason"] for tier in recommendation["tiers"])
    assert all(tier["unlock_conditions"] for tier in recommendation["tiers"])
    assert submitted["binding"]["recommendation_id"] == recommendation["id"]
    # The result is still traceable through the wizard and stage 1-3 APIs.
    read = client.get(f"{WIZARD}/drafts/{draft_id}/recommendation")
    assert read.status_code == 200
    assert read.json()["state"] == "current"
    stored = client.get(f"{RECOMMENDATIONS_PATH}/{recommendation['id']}")
    assert stored.status_code == 200
    assert stored.json()["status"] == "no_suitable_solution"

    script = _js()
    for marker in ("无合适方案", "解除条件", "未生成原因"):
        assert marker in script, marker


# ---------------------------------------------------------------------------
# Structured analysis-result import
# ---------------------------------------------------------------------------
def test_analysis_result_import_is_validated_persisted_and_snapshotted(
    client: TestClient,
) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    data = _draft_data(payload)
    confirmation = _analysis_import()
    data["sample"]["analysis_result_confirmation"] = copy.deepcopy(confirmation)

    draft = _create_draft(client, data)
    draft_id = draft["draft_id"]
    restored = _get_draft(client, draft_id)
    assert (
        restored["draft_data"]["sample"]["analysis_result_confirmation"]
        == confirmation
    )
    validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate").json()
    assert validation["status"] == "ready"
    assert validation["errors"] == []
    submit = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert submit.status_code == 201, submit.text
    stored = submit.json()["snapshot"]["profile"]["sample"][
        "analysis_result_confirmation"
    ]
    assert stored["confirmed"] is True
    measured = stored["measured"]
    assert measured["file_formats"] == ["pdf", "word"]
    assert measured["languages"] == ["chinese", "english"]
    assert measured["scan_ratio"]["value_status"] == "known"
    assert (measured["scan_ratio"]["lower"], measured["scan_ratio"]["upper"]) == (
        0.0,
        10.0,
    )
    assert (measured["table_ratio"]["lower"], measured["table_ratio"]["upper"]) == (
        0.0,
        5.0,
    )
    assert (measured["page_count"]["lower"], measured["page_count"]["upper"]) == (
        10,
        20,
    )
    assert measured["text_density_chars_per_page"] == 800.0
    assert measured["failed_file_count"] == 1
    manual = stored["manual_estimate"]
    assert (manual["page_count"]["lower"], manual["page_count"]["upper"]) == (20, 30)
    assert manual["failed_file_count"] is None  # absent means unknown, not 0
    assert stored["measured"] != stored["manual_estimate"]
    # The import is kept on the snapshot but not consumed by the workload
    # formulas yet (stage-5 hook).
    assert submit.json()["workload_profile"]["documents"]["sampling"] is None

    # Invalid formats / ranges / types / unknown keys are rejected with
    # field-addressed errors and never echo the input value.
    invalid_cases: list[tuple[str, Any, str]] = [
        (
            "format",
            lambda sample: sample["analysis_result_confirmation"]["measured"].__setitem__(
                "file_formats", ["exe"]
            ),
            "sample.analysis_result_confirmation.measured.file_formats",
        ),
        (
            "language",
            lambda sample: sample["analysis_result_confirmation"]["measured"].__setitem__(
                "languages", ["klingon"]
            ),
            "sample.analysis_result_confirmation.measured.languages",
        ),
        (
            "scan_lower",
            lambda sample: sample["analysis_result_confirmation"]["measured"][
                "scan_ratio"
            ].__setitem__("lower", -1),
            "sample.analysis_result_confirmation.measured.scan_ratio",
        ),
        (
            "scan_upper",
            lambda sample: sample["analysis_result_confirmation"]["measured"][
                "scan_ratio"
            ].__setitem__("upper", 101),
            "sample.analysis_result_confirmation.measured.scan_ratio",
        ),
        (
            "page_non_integer",
            lambda sample: sample["analysis_result_confirmation"]["measured"][
                "page_count"
            ].__setitem__("lower", 1.5),
            "sample.analysis_result_confirmation.measured.page_count",
        ),
        (
            "failed_negative",
            lambda sample: sample["analysis_result_confirmation"]["measured"].__setitem__(
                "failed_file_count", -1
            ),
            "sample.analysis_result_confirmation.measured.failed_file_count",
        ),
        (
            "density_negative",
            lambda sample: sample["analysis_result_confirmation"]["measured"].__setitem__(
                "text_density_chars_per_page", -1
            ),
            "sample.analysis_result_confirmation.measured.text_density_chars_per_page",
        ),
        (
            "unknown_key",
            lambda sample: sample["analysis_result_confirmation"]["measured"].__setitem__(
                "raw_text", SECRET_MARKER
            ),
            "sample.analysis_result_confirmation.measured.raw_text",
        ),
        (
            "empty_confirmation",
            lambda sample: sample.__setitem__(
                "analysis_result_confirmation", {"confirmed": True}
            ),
            "sample.analysis_result_confirmation",
        ),
        (
            "both_missing",
            lambda sample: sample.__setitem__(
                "analysis_result_confirmation",
                {"confirmed": True, "measured": None, "manual_estimate": None},
            ),
            "sample.analysis_result_confirmation",
        ),
        (
            "limits_size_zero",
            lambda sample: sample.__setitem__(
                "analysis_limits",
                {"max_file_size_mb": 0, "max_file_count": 1000},
            ),
            "sample.analysis_limits.max_file_size_mb",
        ),
        (
            "limits_count_over",
            lambda sample: sample.__setitem__(
                "analysis_limits",
                {"max_file_size_mb": 100, "max_file_count": 1_000_000_000_001},
            ),
            "sample.analysis_limits.max_file_count",
        ),
    ]
    for name, mutate, expected_field in invalid_cases:
        bad = copy.deepcopy(data)
        mutate(bad["sample"])
        response = client.post(
            f"{WIZARD}/drafts",
            json={"title": name, "draft_data": bad, "current_step": 1},
        )
        error = _assert_error(response, 422, "wizard_draft_invalid")
        assert any(
            item["field"].startswith(expected_field)
            for item in error["details"]["errors"]
        ), (name, expected_field, error["details"]["errors"])
        assert SECRET_MARKER not in response.text, name

    # The schema accepts confirmed=false (the checkbox is enforced by the
    # page script before saving); lock both halves of that contract.
    unchecked = copy.deepcopy(data)
    unchecked["sample"]["analysis_result_confirmation"]["confirmed"] = False
    unchecked_draft = _create_draft(client, unchecked)
    unchecked_validation = client.post(
        f"{WIZARD}/drafts/{unchecked_draft['draft_id']}/validate"
    ).json()
    assert unchecked_validation["status"] == "ready"
    script = _js()
    assert "请勾选确认分析结果" in script
    assert "analysis_result_confirmation" in script
    assert "/validate/step/7" in script
    assert "draft_data" in script


# ---------------------------------------------------------------------------
# Request size / depth limits and scope
# ---------------------------------------------------------------------------
def test_wizard_payload_size_and_depth_limits(client: TestClient, tmp_settings: Any) -> None:
    draft = _create_draft(client, title="限制草稿")
    draft_id = draft["draft_id"]
    baseline_revision = draft["revision"]

    oversized = json.dumps(
        {"draft_data": {"project": {"project_name": SECRET_MARKER + "a" * 1_050_000}}}
    ).encode("utf-8")
    assert len(oversized) > 1_000_000
    response = client.put(
        f"{WIZARD}/drafts/{draft_id}",
        content=oversized,
        headers={"content-type": "application/json"},
    )
    error = _assert_error(response, 413, "payload_too_large")
    assert error["details"] == {"max_bytes": 1_000_000}
    assert SECRET_MARKER not in response.text
    unchanged = _get_draft(client, draft_id)
    assert unchanged["revision"] == baseline_revision
    assert unchanged["draft_data"] == {}

    # Deep nesting: depth 33 total (root + 32 arrays) is rejected with the
    # fixed body error, depth 32 total reaches model validation instead.
    def nested(depth: int) -> Any:
        value: Any = SECRET_MARKER
        for _ in range(depth):
            value = [value]
        return value

    too_deep = json.dumps({"title": "deep", "draft_data": nested(32)}).encode("utf-8")
    response = client.post(
        f"{WIZARD}/drafts",
        content=too_deep,
        headers={"content-type": "application/json"},
    )
    error = _assert_error(response, 422, "wizard_draft_invalid")
    assert error["details"]["errors"] == [
        {
            "field": "body",
            "message": "Request body nesting exceeds the supported depth.",
            "type": "value_error",
        }
    ]
    assert SECRET_MARKER not in response.text

    at_limit = json.dumps({"title": "deep", "draft_data": nested(31)}).encode("utf-8")
    response = client.post(
        f"{WIZARD}/drafts",
        content=at_limit,
        headers={"content-type": "application/json"},
    )
    error = _assert_error(response, 422, "validation_error")
    # Depth guard did not fire: errors point at the payload model, not "body".
    assert all(item["field"] != "body" for item in error["details"])
    assert not any(
        "nesting" in item["message"] for item in error["details"]
    )

    # Limits are scoped to wizard writes only: other routes keep their own
    # response even for oversized bodies.
    for path in ("/api/v1/does-not-exist", "/api/v1/wizardx", "/api/v1/company-profiles/limits"):
        response = client.post(
            path,
            content=oversized,
            headers={"content-type": "application/json"},
        )
        expected = 405 if path.endswith("/limits") else 404
        assert response.status_code == expected, (path, response.status_code)
        assert response.status_code != 413, path
        assert response.headers["content-type"].startswith("application/json")
    # Malformed JSON under the wizard API still uses the shared 422 handler.
    response = client.post(
        f"{WIZARD}/drafts",
        content="{not-json",
        headers={"content-type": "application/json"},
    )
    _assert_error(response, 422, "validation_error")
    assert _row_counts(tmp_settings.db_path) == (0, 0)


# ---------------------------------------------------------------------------
# Escaping, stale references, state transitions and determinism
# ---------------------------------------------------------------------------
def test_user_input_is_escaped_in_pages_and_preserved_in_api(
    client: TestClient,
) -> None:
    payload = _profile_payload("case_01_low_risk_low_load_low_budget")
    payload["project"]["industry"] = "other"
    payload["project"]["industry_other"] = "输入 " + HOSTILE
    payload["project"]["project_name"] = HOSTILE + " 企业 & \"知识库\""
    data = _draft_data(payload)
    title = "标题 " + HOSTILE + " & 引号"
    draft = _create_draft(client, data, title=title)
    draft_id = draft["draft_id"]

    landing = client.get("/wizard")
    assert landing.status_code == 200
    assert HOSTILE not in landing.text
    assert "\\u003cscript\\u003ealert" in landing.text
    assert landing.text.count("</script>") == 3
    raw_drafts = landing.text.split(
        '<script id="wizard-drafts" type="application/json">', 1
    )[1].split("</script>", 1)[0]
    rows = json.loads(raw_drafts)
    row = next(row for row in rows if row["draft_id"] == draft_id)
    assert row["title"] == title
    assert "</script>" not in raw_drafts

    draft_page = client.get(f"/wizard/{draft_id}")
    assert draft_page.status_code == 200
    assert f'data-draft-id="{draft_id}"' in draft_page.text
    assert HOSTILE not in draft_page.text
    assert draft_page.text.count("</script>") == 3
    assert "\\u003c/script\\u003e" in draft_page.text

    # A hostile path parameter is autoescaped by Jinja.
    hostile_id = '%22%3E%3Cimg%20src=x%20onerror=alert(1)%3E'
    hostile_page = client.get(f"/wizard/{hostile_id}")
    assert hostile_page.status_code == 200
    assert '"><img' not in hostile_page.text
    assert "&lt;img" in hostile_page.text

    # JSON APIs keep the raw text (no HTML escaping) in draft and snapshot.
    restored = _get_draft(client, draft_id)
    assert restored["draft_data"]["project"]["project_name"] == payload["project"][
        "project_name"
    ]
    assert restored["draft_data"]["project"]["industry_other"] == "输入 " + HOSTILE
    assert restored["title"] == title
    submit = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert submit.status_code == 201, submit.text
    snapshot_project = submit.json()["snapshot"]["profile"]["project"]
    assert snapshot_project["project_name"] == payload["project"]["project_name"]
    assert snapshot_project["industry_other"] == "输入 " + HOSTILE
    # Recommendation JSON also carries no script-relevant markup from input.
    rec_json = json.dumps(submit.json()["recommendation"], ensure_ascii=False)
    assert "</script>" not in rec_json


def test_reference_errors_state_transitions_and_stale_rules(
    client: TestClient, tmp_settings: Any
) -> None:
    first_data = _case_data("case_01_low_risk_low_load_low_budget")
    second_data = _case_data("case_01_low_risk_low_load_low_budget")
    first = _create_draft(client, first_data, title="第一份")
    second = _create_draft(client, second_data, title="第二份")
    first_id = first["draft_id"]
    second_id = second["draft_id"]

    # "status" is server-managed: clients cannot force a state transition.
    response = client.patch(
        f"{WIZARD}/drafts/{first_id}", json={"status": "submitted"}
    )
    _assert_error(response, 422, "validation_error")
    assert _get_draft(client, first_id)["status"] == "editing"

    submitted = client.post(
        f"{WIZARD}/drafts/{first_id}/submit",
        json={"expected_revision": 1},
    )
    assert submitted.status_code == 201, submitted.text
    first_body = submitted.json()
    first_trace = first_body["snapshot_trace_id"]
    first_recommendation = first_body["recommendation_id"]
    first_revision = _get_draft(client, first_id)["revision"]

    # Stale expected_revision on submit -> revision conflict, no new row.
    conflict = _assert_error(
        client.post(
            f"{WIZARD}/drafts/{second_id}/submit",
            json={"expected_revision": 99},
        ),
        409,
        "wizard_revision_conflict",
    )
    assert conflict["details"]["draft_id"] == second_id
    # Duplicate submit of the unchanged submitted revision is rejected.
    duplicate = _assert_error(
        client.post(f"{WIZARD}/drafts/{first_id}/submit"),
        409,
        "wizard_already_submitted",
    )
    assert duplicate["details"]["snapshot_trace_id"] == first_trace

    # Invalid step numbers are rejected with the unified draft error.
    for bad_step in (0, 9):
        _assert_error(
            client.post(f"{WIZARD}/drafts/{first_id}/validate/step/{bad_step}"),
            422,
            "wizard_draft_invalid",
        )

    # Snapshots/recommendations are draft-scoped: other drafts cannot read
    # the first draft's snapshot/recommendation or attach it to themselves.
    _assert_error(
        client.get(
            f"{WIZARD}/drafts/{second_id}/snapshot",
            params={"snapshot_trace_id": first_trace},
        ),
        403,
        "wizard_snapshot_mismatch",
    )
    _assert_error(
        client.get(
            f"{WIZARD}/drafts/{second_id}/recommendation",
            params={"snapshot_trace_id": first_trace},
        ),
        404,
        "wizard_recommendation_not_found",
    )
    _assert_error(
        client.post(
            f"{WIZARD}/drafts/{second_id}/recommendation",
            json={"snapshot_trace_id": first_trace},
        ),
        409,
        "wizard_not_submitted",
    )
    _assert_error(
        client.get(
            f"{WIZARD}/drafts/{second_id}/snapshot",
            params={"snapshot_trace_id": "wiz_missing_r1"},
        ),
        404,
        "wizard_snapshot_not_found",
    )
    _assert_error(
        client.get(f"{WIZARD}/drafts/wizd_missing"),
        404,
        "wizard_draft_not_found",
    )
    missing_page = client.get("/wizard/wizd_missing")
    assert missing_page.status_code == 200
    assert 'data-draft-id="wizd_missing"' in missing_page.text

    # The second draft has no snapshot yet.
    _assert_error(
        client.post(f"{WIZARD}/drafts/{second_id}/recommendation"),
        409,
        "wizard_not_submitted",
    )
    assert _row_counts(tmp_settings.db_path) == (1, 1)

    # Old recommendation remains immutable and readable after later edits.
    second_submit = client.post(f"{WIZARD}/drafts/{second_id}/submit")
    assert second_submit.status_code == 201, second_submit.text
    second_body = second_submit.json()
    assert second_body["recommendation_id"] != first_recommendation
    # A submitted draft also refuses a snapshot trace from another draft.
    _assert_error(
        client.get(
            f"{WIZARD}/drafts/{second_id}/recommendation",
            params={"snapshot_trace_id": first_trace},
        ),
        403,
        "wizard_snapshot_mismatch",
    )
    _assert_error(
        client.post(
            f"{WIZARD}/drafts/{second_id}/recommendation",
            json={"snapshot_trace_id": first_trace},
        ),
        403,
        "wizard_snapshot_mismatch",
    )
    assert (
        client.get(f"{RECOMMENDATIONS_PATH}/{first_recommendation}").json()
        == first_body["recommendation"]
    )
    assert _row_counts(tmp_settings.db_path) == (2, 2)


def test_same_input_and_versions_produce_deterministic_results(
    tmp_settings: Any,
) -> None:
    first_settings = tmp_settings
    second_root = tmp_settings.project_root / "second"
    (second_root / "data").mkdir(parents=True, exist_ok=True)
    second_settings = Settings(
        db_path=second_root / "data" / "rag_planner_second.sqlite3",
        log_level="INFO",
        env="test",
        project_root=second_root,
    )

    results = []
    for settings in (first_settings, second_settings):
        with TestClient(create_app(settings)) as client:
            data = _case_data("case_01_low_risk_low_load_low_budget")
            draft = _create_draft(client, data)
            submit = client.post(f"{WIZARD}/drafts/{draft['draft_id']}/submit")
            assert submit.status_code == 201, submit.text
            results.append(submit.json())

    first_body, second_body = results
    assert first_body["snapshot_trace_id"] != second_body["snapshot_trace_id"]
    assert first_body["recommendation_id"] != second_body["recommendation_id"]

    # Versions pinned into the result are identical across runs.
    assert (
        first_body["workload_profile"]["formula_registry_version"]
        == second_body["workload_profile"]["formula_registry_version"]
        == "1.0.0"
    )
    for key in (
        "rule_set_id",
        "rule_set_version",
        "rule_versions",
        "catalog_versions",
        "architecture_versions",
        "workload_formula_registry_version",
    ):
        assert first_body["binding"][key] == second_body["binding"][key], key
    assert first_body["recommendation"]["schema_version"] == second_body[
        "recommendation"
    ]["schema_version"]
    assert first_body["recommendation"]["source_versions"] == second_body[
        "recommendation"
    ]["source_versions"]

    # Numerical workload outputs and recommendation tiers are deterministic
    # once volatile ids/timestamps are removed.
    assert _scrub(first_body["workload_profile"]) == _scrub(
        second_body["workload_profile"]
    )
    assert _scrub(first_body["recommendation"]["tiers"]) == _scrub(
        second_body["recommendation"]["tiers"]
    )
    assert _scrub(first_body["recommendation"]["excluded_options"]) == _scrub(
        second_body["recommendation"]["excluded_options"]
    )
    assert _scrub(first_body["recommendation"]["risks"]) == _scrub(
        second_body["recommendation"]["risks"]
    )

    # Unknown values never become 0/False: check a known-unknown metric and a
    # tri-state unknown field through the snapshot.
    workload = first_body["workload_profile"]
    assert workload["request_volume"]["monthly_requests"]["value_status"] == "unknown"
    assert workload["request_volume"]["monthly_requests"]["value_range"] is None
    assert workload["latency"]["queue_wait_p95"]["value_status"] == "unknown"
    assert workload["latency"]["queue_wait_p95"]["value_range"] is None
    assert workload["latency"]["queue_wait_p95"]["input_fields"][0]["value"] is None


def test_wizard_script_contract_for_navigation_conditions_and_groups() -> None:
    """Static contract for frontend-only behaviour (no JS runtime available)."""
    script = _js()
    for marker in (
        # Eight-step navigation and saving.
        "上一步",
        "下一步",
        "校验本步",
        "保存草稿",
        "scheduleSave",
        # Conditional display and hidden-value pruning.
        "function conditionSatisfied",
        "function pruneFields",
        "function pruneHidden",
        "function cleanupEmpty",
        "f.show_when",
        "f.required_when",
        # Custom ranges, unknown ranges, "other" free text and group lists.
        "自定义范围",
        "不确定 / 暂不清楚",
        "f.fields",
        "model_list",
        "catalog_picker",
        "priority_rank",
        "analysis_result_confirmation",
        # Stale-result / error reporting and unified errors.
        "草稿已修改 · 旧结果已过期",
        "当前草稿已修改（或尚未重新提交）",
        "trace_id",
        "wizard_revision_conflict",
        # Safe rendering: no string-built HTML.
        "textContent",
        "createElement",
    ):
        assert marker in script, marker
    for sink in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert sink not in script, sink
