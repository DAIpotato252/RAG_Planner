"""End-to-end tests for stage-5 document profile import via the wizard API."""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.services.case_loader import load_case_bundle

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
CASE_ID = "case_01_low_risk_low_load_low_budget"
EXAMPLE_PATH = (
    Path(__file__).resolve().parents[2]
    / "examples"
    / "document_profiles"
    / "document_profile.example.json"
)
SECRET_MARKER = "SECRET-MARKER-stage5-9f2c"


@pytest.fixture
def client(tmp_settings: Settings) -> TestClient:
    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client


def _example_profile() -> dict[str, Any]:
    return json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))


def _second_profile() -> dict[str, Any]:
    profile = _example_profile()
    profile["envelope"]["analysis_id"] = "analysis-20261215-0002"
    profile["envelope"]["trace_id"] = "trace-stage5-example-0002"
    profile["sample"]["source_label"] = "kb_docs_sample_v2"
    profile["chunk_trial"]["total_chunks"] = 1200
    profile["chunk_trial"]["chunks_per_file_mean"] = 400.0
    profile["chunk_trial"]["token_estimate"].update(
        {
            "total_tokens_lower": 500000,
            "total_tokens_estimate": 650000,
            "total_tokens_upper": 800000,
        }
    )
    return profile


def _ready_draft_data() -> dict[str, Any]:
    payload = load_case_bundle(CASE_ID).variants[0].input.model_dump(mode="json")
    data = {group: copy.deepcopy(payload[group]) for group in GROUPS}
    data["assumptions"] = copy.deepcopy(payload.get("assumptions", []))
    data["confidence"] = payload.get("confidence", "medium")
    return data


def _create_ready_draft(client: TestClient) -> dict[str, Any]:
    response = client.post(
        f"{WIZARD}/drafts",
        json={"title": "阶段5导入草稿", "draft_data": _ready_draft_data(), "current_step": 7},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _import_raw(client: TestClient, draft_id: str, body: bytes, *, expected_revision: int | None = None):
    query = f"?expected_revision={expected_revision}" if expected_revision is not None else ""
    return client.post(
        f"{WIZARD}/drafts/{draft_id}/document-profiles/import{query}",
        content=body,
        headers={"content-type": "application/json"},
    )


def _import_profile(
    client: TestClient, draft_id: str, profile: dict[str, Any], *, expected_revision: int | None = None
):
    return _import_raw(
        client,
        draft_id,
        json.dumps(profile, ensure_ascii=False).encode("utf-8"),
        expected_revision=expected_revision,
    )


def _assert_error(response: Any, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "details", "trace_id"}
    assert error["code"] == code
    return error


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


def test_import_maps_measured_preserves_manual_and_is_immutable(client: TestClient, tmp_settings: Settings) -> None:
    draft = _create_ready_draft(client)
    draft_id = draft["draft_id"]
    sample = copy.deepcopy(draft["draft_data"]["sample"])
    manual = {"page_count": _known_range(20, 30, "pages"), "failed_file_count": 3}
    sample["analysis_result_confirmation"] = {
        "confirmed": True,
        "manual_estimate": manual,
    }
    patched = client.patch(
        f"{WIZARD}/drafts/{draft_id}",
        json={"draft_data": {"sample": sample}},
    )
    assert patched.status_code == 200, patched.text
    revision_before = patched.json()["revision"]

    response = _import_profile(
        client, draft_id, _example_profile(), expected_revision=revision_before
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["draft_id"] == draft_id
    assert body["revision"] == revision_before + 1
    assert body["analysis_id"] == "analysis-20261215-0001"
    assert body["trace_id"] == "trace-stage5-example-0001"
    assert body["status"] == "partial_failure"
    assert body["confidence"] == "medium"
    assert body["source_label"] == "kb_docs_sample"
    assert body["manual_estimate_preserved"] is True
    assert body["measured"]["failed_file_count"] == 1
    assert body["measured"]["languages"] == ["chinese", "english", "chinese_english_mixed"]
    assert body["measured"]["page_count"]["lower"] == 162
    assert body["completion"]["failed_files"] == 1
    assert body["completion"]["warnings_count"] == 2

    updated_draft = body["draft"]
    assert updated_draft["revision"] == revision_before + 1
    assert updated_draft["status"] == "editing"
    updated_sample = updated_draft["draft_data"]["sample"]
    assert updated_sample["sample_provided"] == "import_now"
    assert updated_sample["sample_source"] == {
        "selection_mode": "directory",
        "path": "kb_docs_sample",
    }
    # The sanitized label is stored; no filesystem path or raw document text is
    # written anywhere in the draft.
    serialized_draft = json.dumps(updated_draft, ensure_ascii=False)
    assert "C:\\" not in serialized_draft
    assert "kb_docs_sample" in serialized_draft
    assert updated_sample["local_processing_acknowledged"] is True
    assert updated_sample["sample_representativeness"] == "covers_main_types"
    assert updated_sample["sample_selection_method"] == "stratified_sampling"
    confirmation = updated_sample["analysis_result_confirmation"]
    assert confirmation["confirmed"] is True
    assert confirmation["measured"] == body["measured"]
    assert confirmation["manual_estimate"] == manual

    record = body["analysis"]
    assert record["analysis_id"] == "analysis-20261215-0001"
    assert record["trace_id"] == "trace-stage5-example-0001"
    assert record["schema_version"] == "1.0.0"
    assert record["tool_version"] == "0.1.0"
    assert record["source_label"] == "kb_docs_sample"
    assert record["current"] is True
    assert record["summary"] == body["measured"]
    # The import response stays summary-only; the full immutable profile is
    # fetched through the detail endpoint below.
    assert "profile" not in record

    listing = client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles")
    assert listing.status_code == 200, listing.text
    listed = listing.json()
    assert listed["draft_id"] == draft_id
    assert listed["revision"] == revision_before + 1
    assert listed["latest_analysis_id"] == "analysis-20261215-0001"
    assert len(listed["items"]) == 1
    assert listed["items"][0]["current"] is True
    assert "profile" not in listed["items"][0]

    detail = client.get(
        f"{WIZARD}/drafts/{draft_id}/document-profiles/analysis-20261215-0001"
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["profile"] == _example_profile()
    assert detail.json()["draft_revision"] == revision_before + 1

    # Persisted analysis records are append-only: UPDATE and DELETE are refused
    # by the database triggers, not just by the service layer.
    connection = sqlite3.connect(tmp_settings.db_path)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute(
                "UPDATE document_analysis_records SET source_label = 'tampered'"
            )
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute("DELETE FROM document_analysis_records")
        connection.rollback()
        count = connection.execute(
            "SELECT COUNT(*) FROM document_analysis_records WHERE draft_id = ?",
            (draft_id,),
        ).fetchone()[0]
        assert count == 1
    finally:
        connection.close()

    # A duplicate analysis_id is rejected without changing the draft revision.
    duplicate = _import_profile(client, draft_id, _example_profile())
    error = _assert_error(duplicate, 409, "document_analysis_conflict")
    assert error["message"]
    after = client.get(f"{WIZARD}/drafts/{draft_id}").json()
    assert after["revision"] == revision_before + 1
    assert (
        client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles").json()["items"][0][
            "analysis_id"
        ]
        == "analysis-20261215-0001"
    )


def test_import_flows_into_workload_recommendation_and_stale_resubmit(
    client: TestClient, tmp_settings: Settings
) -> None:
    draft = _create_ready_draft(client)
    draft_id = draft["draft_id"]
    first_import = _import_profile(client, draft_id, _example_profile())
    assert first_import.status_code == 201, first_import.text
    first_import_body = first_import.json()

    validation = client.post(f"{WIZARD}/drafts/{draft_id}/validate")
    assert validation.status_code == 200, validation.text
    validated = validation.json()
    assert validated["can_submit"] is True, validated
    workload = validated["workload_profile"]
    assert workload["document_analysis"] is not None
    assert workload["document_analysis"]["analysis_id"] == "analysis-20261215-0001"
    assert validated["complete"] is True

    submitted_response = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert submitted_response.status_code == 201, submitted_response.text
    first = submitted_response.json()
    assert first["status"] == "submitted"
    assert first["state"] == "current"
    first_trace = first["snapshot_trace_id"]
    first_recommendation_id = first["recommendation_id"]
    first_profile = first["snapshot"]["profile"]
    # Measured summary made it into the immutable snapshot's sample group.
    assert (
        first_profile["sample"]["analysis_result_confirmation"]["measured"][
            "failed_file_count"
        ]
        == 1
    )
    block = first["workload_profile"]["document_analysis"]
    assert block["analysis_id"] == "analysis-20261215-0001"
    assert block["analysis_trace_id"] == "trace-stage5-example-0001"
    assert block["snapshot_id"] == first["snapshot"]["input_snapshot_id"]
    assert block["trace_id"] == first_profile["trace_id"]
    for metric, unit in (
        ("chunk_count", "chunks"),
        ("token_count", "tokens"),
        ("index_storage_bytes", "bytes"),
        ("total_storage_bytes", "bytes"),
    ):
        estimate = block[metric]
        assert estimate["value_status"] == "known"
        assert estimate["unit"] == unit
        assert estimate["source"] == "extrapolated"
        assert estimate["formula_id"].startswith("doc_analysis_")
        assert estimate["formula_version"] == "1.1.0"
        assert estimate["snapshot_id"] == first["snapshot"]["input_snapshot_id"]
        assert estimate["trace_id"] == first_profile["trace_id"]
        assert estimate["confidence"] == "medium"
        assert estimate["value_range"]["lower"] <= estimate["value_range"]["upper"]
        assert estimate["assumptions"]
    # Old manual documents estimates remain present and distinct.
    assert first["workload_profile"]["documents"] is not None
    assert first["binding"]["document_analysis_id"] == "analysis-20261215-0001"
    assert (
        first["binding"]["document_analysis_trace_id"]
        == "trace-stage5-example-0001"
    )
    assert first["binding"]["document_analysis_completion_status"] == "partial_failure"

    # Importing a new analysis version creates a new draft revision while leaving
    # the submitted snapshot and recommendation immutable.
    second_import = _import_profile(
        client,
        draft_id,
        _second_profile(),
        expected_revision=first_import_body["draft"]["revision"],
    )
    assert second_import.status_code == 201, second_import.text
    second_import_body = second_import.json()
    assert second_import_body["revision"] == first_import_body["draft"]["revision"] + 1
    assert second_import_body["draft"]["status"] == "editing"
    assert second_import_body["draft"]["submission"]["stale"] is True
    assert (
        second_import_body["draft"]["submission"]["stale_reason"]
        == "document_analysis_imported"
    )
    assert second_import_body["draft"]["submission"]["snapshot_trace_id"] == first_trace
    # The measured summary was replaced, but no manual estimate was present.
    assert second_import_body["manual_estimate_preserved"] is False
    assert second_import_body["analysis_id"] == "analysis-20261215-0002"
    assert second_import_body["source_label"] == "kb_docs_sample_v2"
    assert second_import_body["draft"]["draft_data"]["sample"]["sample_source"] == {
        "selection_mode": "directory",
        "path": "kb_docs_sample_v2",
    }

    listing = client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles").json()
    assert listing["latest_analysis_id"] == "analysis-20261215-0002"
    assert [item["analysis_id"] for item in listing["items"]] == [
        "analysis-20261215-0002",
        "analysis-20261215-0001",
    ]
    assert [item["current"] for item in listing["items"]] == [True, False]
    assert "profile" not in listing["items"][1]  # list stays summary-only

    # Stale reads expose the old immutable binding instead of silently reusing it.
    stale_read = client.get(f"{WIZARD}/drafts/{draft_id}/recommendation")
    assert stale_read.status_code == 200, stale_read.text
    stale = stale_read.json()
    assert stale["state"] == "stale"
    assert stale["stale"] is True
    assert stale["stale_reason"] == "document_analysis_imported"
    assert stale["recommendation_id"] == first_recommendation_id
    stale_error = _assert_error(
        client.post(f"{WIZARD}/drafts/{draft_id}/recommendation"),
        409,
        "wizard_recommendation_stale",
    )
    assert stale_error["details"]["snapshot_trace_id"] == first_trace

    # Old snapshot and recommendation remain readable and unchanged.
    old_profile_response = client.get(f"{PROFILES_PATH}/{first_trace}")
    assert old_profile_response.status_code == 200, old_profile_response.text
    assert old_profile_response.json()["profile"] == first_profile
    old_recommendation_response = client.get(
        f"{RECOMMENDATIONS_PATH}/{first_recommendation_id}"
    )
    assert old_recommendation_response.status_code == 200, old_recommendation_response.text
    assert old_recommendation_response.json() == first["recommendation"]
    assert first["binding"]["snapshot_trace_id"] == first_trace

    second_submit = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
    assert second_submit.status_code == 201, second_submit.text
    second = second_submit.json()
    assert second["state"] == "current"
    assert second["snapshot_trace_id"] != first_trace
    assert second["snapshot_trace_id"].endswith(
        f"_r{second_import_body['revision']}"
    )
    assert second["recommendation_id"] != first_recommendation_id
    assert (
        second["snapshot"]["profile"]["sample"]["analysis_result_confirmation"][
            "measured"
        ]
        == second_import_body["measured"]
    )
    second_block = second["workload_profile"]["document_analysis"]
    assert second_block["analysis_id"] == "analysis-20261215-0002"
    assert second_block["analysis_trace_id"] == "trace-stage5-example-0002"
    assert second_block["snapshot_id"] == second["snapshot"]["input_snapshot_id"]
    assert second_block["chunk_count"]["value_range"]["lower"] >= 0
    assert second["binding"]["document_analysis_id"] == "analysis-20261215-0002"

    # Old snapshot still holds the first analysis version, untouched by the
    # second submission and by the recomputation.
    old_again = client.get(f"{PROFILES_PATH}/{first_trace}")
    assert old_again.status_code == 200
    assert old_again.json()["profile"] == first_profile
    assert old_recommendation_response.json() == first["recommendation"]

    connection = sqlite3.connect(tmp_settings.db_path)
    try:
        profiles = connection.execute("SELECT COUNT(*) FROM company_profiles").fetchone()[0]
        recommendations = connection.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0]
        analyses = connection.execute(
            "SELECT COUNT(*) FROM document_analysis_records WHERE draft_id = ?", (draft_id,)
        ).fetchone()[0]
    finally:
        connection.close()
    assert (profiles, recommendations, analyses) == (2, 2, 2)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda p: p.update({"unexpected_field": SECRET_MARKER}),
        lambda p: p["counts"].update({"discovered": -1}),
        lambda p: p["sample"].update({"representativeness": "not_a_real_option"}),
        lambda p: p["sample"].update({"source_mode": "raw_full_path"}),
        lambda p: p["chunk_trial"]["token_estimate"].update(
            {"total_tokens_lower": 900000, "total_tokens_upper": 100}
        ),
        lambda p: p["extrapolation"].update({"confidence": "certain"}),
    ],
)
def test_invalid_profiles_are_rejected_atomically_and_safely(
    client: TestClient, tmp_settings: Settings, mutator: Any
) -> None:
    draft = _create_ready_draft(client)
    draft_id = draft["draft_id"]
    revision_before = draft["revision"]
    before = client.get(f"{WIZARD}/drafts/{draft_id}").json()
    profile = _example_profile()
    mutator(profile)
    response = _import_profile(client, draft_id, profile)
    error = _assert_error(response, 422, "document_profile_invalid")
    assert error["message"]
    assert SECRET_MARKER not in response.text
    assert "C:\\\\" not in response.text
    assert "<script" not in response.text
    # Nothing was persisted and the draft was not touched.
    after = client.get(f"{WIZARD}/drafts/{draft_id}").json()
    assert after["revision"] == revision_before
    assert after["status"] == "editing"
    assert after["draft_data"] == before["draft_data"]
    assert client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles").json()["items"] == []
    connection = sqlite3.connect(tmp_settings.db_path)
    try:
        count = connection.execute(
            "SELECT COUNT(*) FROM document_analysis_records WHERE draft_id = ?", (draft_id,)
        ).fetchone()[0]
    finally:
        connection.close()
    assert count == 0


def test_malformed_deep_and_oversized_bodies_do_not_kill_the_server(
    client: TestClient, tmp_settings: Settings
) -> None:
    draft = _create_ready_draft(client)
    draft_id = draft["draft_id"]
    revision_before = draft["revision"]

    for raw in (b"", b"{", b"not-json", b"[]", b'"text"', b"null"):
        response = _import_raw(client, draft_id, raw)
        error = _assert_error(response, 422, "document_profile_invalid")
        assert error["message"]

    # Deep JSON (below the global request-limit depth but above the profile
    # contract depth) is rejected by the strict profile parser.
    deep = ("{" + '"nested":' * 20 + "0" + "}" * 20).encode("utf-8")
    deep_error = _assert_error(_import_raw(client, draft_id, deep), 422, "document_profile_invalid")
    assert deep_error["message"]

    # Missing / non-JSON content type is refused without echoing the body.
    wrong_type = client.post(
        f"{WIZARD}/drafts/{draft_id}/document-profiles/import",
        content=json.dumps({"profile": SECRET_MARKER}).encode("utf-8"),
        headers={"content-type": "text/plain"},
    )
    wrong_error = _assert_error(wrong_type, 415, "document_profile_invalid")
    assert SECRET_MARKER not in wrong_type.text
    assert wrong_error["message"]

    # Request bodies over the platform limit are rejected by size, not parsed.
    oversized = json.dumps({"padding": "a" * 1_100_000}).encode("utf-8")
    oversized_response = _import_raw(client, draft_id, oversized)
    oversized_error = _assert_error(oversized_response, 413, "payload_too_large")
    assert oversized_error["details"]["max_bytes"] == 1_000_000

    # Raw JSON with NaN/Infinity literals is refused.
    raw_text = EXAMPLE_PATH.read_text(encoding="utf-8")
    for replacement in ('"coverage_ratio": NaN', '"coverage_ratio": Infinity'):
        corrupted = raw_text.replace('"coverage_ratio": 0.8333', replacement)
        assert corrupted != raw_text
        error = _assert_error(
            _import_raw(client, draft_id, corrupted.encode("utf-8")),
            422,
            "document_profile_invalid",
        )
        assert error["message"]

    # No rejected request changed the draft or stored a record; the process is
    # still healthy and a valid import succeeds afterwards.
    after = client.get(f"{WIZARD}/drafts/{draft_id}").json()
    assert after["revision"] == revision_before
    assert after["draft_data"] == draft["draft_data"]
    assert client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles").json()["items"] == []

    healthy = _import_profile(client, draft_id, _example_profile())
    assert healthy.status_code == 201, healthy.text
    assert client.get("/healthz").status_code == 200


def test_unknown_draft_analysis_and_revision_conflicts(client: TestClient) -> None:
    missing_import = _import_profile(client, "draft-missing", _example_profile())
    _assert_error(missing_import, 404, "wizard_draft_not_found")
    _assert_error(
        client.get(f"{WIZARD}/drafts/draft-missing/document-profiles"),
        404,
        "wizard_draft_not_found",
    )

    draft = _create_ready_draft(client)
    draft_id = draft["draft_id"]
    _assert_error(
        client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles/analysis-missing"),
        404,
        "document_analysis_not_found",
    )

    # Optimistic concurrency: a stale expected_revision is rejected with the
    # existing revision-conflict contract and stores nothing.
    stale_revision = _import_profile(
        client,
        draft_id,
        _example_profile(),
        expected_revision=draft["revision"] + 5,
    )
    _assert_error(stale_revision, 409, "wizard_revision_conflict")
    assert client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles").json()["items"] == []

    # A supplied wrong content type is rejected; omitted content type on the
    # JSON body is accepted (TestClient default).
    accepted = _import_profile(client, draft_id, _example_profile())
    assert accepted.status_code == 201, accepted.text
    assert client.get(f"{WIZARD}/drafts/{draft_id}").json()["revision"] == draft["revision"] + 1
