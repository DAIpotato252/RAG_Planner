"""Stage-5 end-to-end flow from real local documents to wizard estimates.

This is the executable version of the user-facing experience path:

1. a temporary directory with representative local documents is analyzed by
   the real offline CLI (``tools/analyze_documents.py``);
2. the resulting DocumentProfile JSON is uploaded unchanged to the wizard
   draft import endpoint;
3. the imported measurements flow into workload/storage estimates and the
   recommendation without mixing manual, measured and extrapolated values;
4. a second analysis import leaves the old snapshot/recommendation immutable
   and marks the draft submission and recommendation stale.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.document_profile_validation import parse_document_profile_json
from app.main import create_app
from app.services.case_loader import load_case_bundle
from tests.fixtures.stage5.corpus import build_real_corpus, snapshot_tree

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools" / "analyze_documents.py"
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
SCHEMA = json.loads(
    (ROOT / "contracts" / "document_profile.schema.json").read_text(encoding="utf-8")
)


def _ready_draft_data() -> dict[str, Any]:
    payload = load_case_bundle(CASE_ID).variants[0].input.model_dump(mode="json")
    data = {group: copy.deepcopy(payload[group]) for group in GROUPS}
    data["assumptions"] = copy.deepcopy(payload.get("assumptions", []))
    data["confidence"] = payload.get("confidence", "medium")
    return data


def _run_cli(workdir: Path, *, output: str, source_label: str, seed: int) -> bytes:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    completed = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "--directory",
            "corpus",
            "--output",
            output,
            "--workdir",
            str(workdir),
            "--strategy",
            "full",
            "--max-selected-files",
            "100",
            "--seed",
            str(seed),
            "--source-label",
            source_label,
            "--created-at",
            "2026-12-15T00:00:00Z",
            "--full-file-count",
            "500",
            "--full-total-bytes",
            "5000000",
            "--full-pages-min",
            "1000",
            "--full-pages-max",
            "2000",
        ],
        cwd=str(ROOT),
        capture_output=True,
        env=env,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    assert completed.stderr == b""
    summary = json.loads(completed.stdout.decode("utf-8"))
    assert summary["ok"] is True
    return (workdir / output).read_bytes()


@pytest.fixture(scope="module")
def cli_profiles(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    workdir = tmp_path_factory.mktemp("stage5_flow")
    manifest = build_real_corpus(workdir)
    before = {
        "corpus": snapshot_tree(manifest["corpus"]),
        "outside": snapshot_tree(manifest["outside"]),
    }
    first = _run_cli(workdir, output="out/profile_v1.json", source_label="验收样本 v1", seed=7)
    second = _run_cli(workdir, output="out/profile_v2.json", source_label="验收样本 v2", seed=11)
    after = {
        "corpus": snapshot_tree(manifest["corpus"]),
        "outside": snapshot_tree(manifest["outside"]),
    }
    return {
        "workdir": workdir,
        "manifest": manifest,
        "before": before,
        "after": after,
        "first": first,
        "second": second,
        "first_profile": json.loads(first.decode("utf-8")),
        "second_profile": json.loads(second.decode("utf-8")),
    }


def _import_raw(client: TestClient, draft_id: str, body: bytes, *, expected_revision: int | None = None):
    query = f"?expected_revision={expected_revision}" if expected_revision is not None else ""
    return client.post(
        f"{WIZARD}/drafts/{draft_id}/document-profiles/import{query}",
        content=body,
        headers={"content-type": "application/json"},
    )


def _assert_error(response: Any, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    error = response.json()["error"]
    assert error["code"] == code
    return error


def test_cli_to_wizard_import_estimates_and_recommendation_then_stale(
    cli_profiles: dict[str, Any], tmp_settings: Settings
) -> None:
    first_bytes = cli_profiles["first"]
    second_bytes = cli_profiles["second"]
    first_profile = cli_profiles["first_profile"]
    second_profile = cli_profiles["second_profile"]

    # The CLI artifacts are contract-valid and distinct analysis versions.
    from jsonschema import Draft202012Validator

    Draft202012Validator.check_schema(SCHEMA)
    for raw in (first_bytes, second_bytes):
        assert list(Draft202012Validator(SCHEMA).iter_errors(json.loads(raw.decode("utf-8")))) == []
        parse_document_profile_json(raw)
    assert first_profile["counts"]["succeeded"] == 14
    assert first_profile["counts"]["failed"] == 2
    assert first_profile["envelope"]["analysis_id"] != second_profile["envelope"]["analysis_id"]
    assert first_profile["sample"]["source_label"] == "验收样本 v1"
    assert second_profile["sample"]["source_label"] == "验收样本 v2"
    # Read-only: the source directory and everything outside it are untouched.
    assert cli_profiles["after"] == cli_profiles["before"]

    workdir = cli_profiles["workdir"]
    with TestClient(create_app(tmp_settings)) as client:
        created = client.post(
            f"{WIZARD}/drafts",
            json={
                "title": "阶段5真实流程",
                "draft_data": _ready_draft_data(),
                "current_step": 7,
            },
        )
        assert created.status_code == 201, created.text
        draft = created.json()
        draft_id = draft["draft_id"]

        # --- 1. import the real CLI output -------------------------------
        imported = _import_raw(client, draft_id, first_bytes)
        assert imported.status_code == 201, imported.text
        first_body = imported.json()
        assert first_body["draft_id"] == draft_id
        assert first_body["analysis_id"] == first_profile["envelope"]["analysis_id"]
        assert first_body["source_label"] == "验收样本 v1"
        assert first_body["status"] == "partial_failure"
        assert first_body["manual_estimate_preserved"] is False
        assert first_body["measured"]["failed_file_count"] == 2
        assert first_body["measured"]["languages"] == [
            "chinese",
            "english",
            "chinese_english_mixed",
        ]
        assert first_body["measured"]["page_count"]["lower"] == first_body["measured"]["page_count"]["upper"]
        # Import response is summary-only; the detail endpoint returns the profile.
        assert "profile" not in first_body["analysis"]
        revision_1 = first_body["draft"]["revision"]
        assert first_body["analysis"]["current"] is True

        # No local path, raw document text or file names leak into the draft or
        # the import response; only the sanitized label is persisted.
        serialized = json.dumps(first_body, ensure_ascii=False)
        for token in (
            str(workdir),
            str(workdir / "corpus"),
            "OUTSIDE_SECRET",
            "Annual leave policy",
            "季度运营报告",
            "SCRIPT_TOKEN_MUST_NOT_APPEAR",
        ):
            assert token not in serialized, f"import response leaked {token!r}"
        assert first_body["draft"]["draft_data"]["sample"]["sample_source"] == {
            "selection_mode": "directory",
            "path": "验收样本 v1",
        }

        detail = client.get(
            f"{WIZARD}/drafts/{draft_id}/document-profiles/{first_profile['envelope']['analysis_id']}"
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["profile"] == first_profile

        listing = client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles").json()
        assert listing["latest_analysis_id"] == first_profile["envelope"]["analysis_id"]
        assert [item["current"] for item in listing["items"]] == [True]
        assert "profile" not in listing["items"][0]

        # --- 2. measured values flow into estimates ----------------------
        validated_response = client.post(f"{WIZARD}/drafts/{draft_id}/validate")
        assert validated_response.status_code == 200, validated_response.text
        validated = validated_response.json()
        assert validated["can_submit"] is True, validated
        workload = validated["workload_profile"]
        block = workload["document_analysis"]
        assert block is not None
        assert block["analysis_id"] == first_profile["envelope"]["analysis_id"]
        assert block["analysis_trace_id"] == first_profile["envelope"]["trace_id"]
        for metric in (
            "chunk_count",
            "token_count",
            "index_storage_bytes",
            "total_storage_bytes",
        ):
            estimate = block[metric]
            assert estimate["source"] == "extrapolated"
            assert estimate["value_status"] == "known"
            assert estimate["formula_id"].startswith("doc_analysis_")
            assert estimate["formula_version"] == "1.1.0"
            assert estimate["value_range"]["lower"] <= estimate["value_range"]["upper"]
            assert estimate["assumptions"]
        # The pre-existing manual documents block is still present and explicitly
        # manual, not overwritten by the analysis block.
        documents = workload["documents"]
        assert documents is not None
        manual_file_count = documents["file_count"]["manual"]
        assert manual_file_count["source"] in {"manual", "derived"}
        assert manual_file_count["source"] != "extrapolated"
        assert documents["file_count"]["sample_extrapolated"] is None
        assert block["chunk_count"]["source"] == "extrapolated" != manual_file_count["source"]
        # The measured values themselves are tagged measured in the sample group.
        draft_after_validate = client.get(f"{WIZARD}/drafts/{draft_id}").json()
        confirmation = draft_after_validate["draft_data"]["sample"]["analysis_result_confirmation"]
        assert confirmation["measured"]["failed_file_count"] == 2
        assert confirmation["measured"]["text_density_chars_per_page"] > 0

        # --- 3. submit creates snapshot + recommendation ------------------
        submitted_response = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
        assert submitted_response.status_code == 201, submitted_response.text
        first = submitted_response.json()
        assert first["status"] == "submitted"
        assert first["state"] == "current"
        first_trace = first["snapshot_trace_id"]
        first_recommendation_id = first["recommendation_id"]
        first_snapshot_profile = first["snapshot"]["profile"]
        assert first_snapshot_profile["sample"]["analysis_result_confirmation"]["measured"] == first_body["measured"]
        assert first["binding"]["document_analysis_id"] == first_profile["envelope"]["analysis_id"]
        assert first["binding"]["document_analysis_completion_status"] == "partial_failure"
        assert first["recommendation_id"]
        assert first["workload_profile"]["document_analysis"]["analysis_id"] == first_profile["envelope"]["analysis_id"]

        # --- 4. import a new analysis: old artifacts immutable, stale -----
        second_import = _import_raw(
            client, draft_id, second_bytes, expected_revision=revision_1
        )
        assert second_import.status_code == 201, second_import.text
        second_body = second_import.json()
        assert second_body["analysis_id"] == second_profile["envelope"]["analysis_id"]
        assert second_body["source_label"] == "验收样本 v2"
        assert second_body["draft"]["revision"] == revision_1 + 1
        assert second_body["draft"]["status"] == "editing"
        submission = second_body["draft"]["submission"]
        assert submission["stale"] is True
        assert submission["stale_reason"] == "document_analysis_imported"
        assert submission["snapshot_trace_id"] == first_trace
        assert second_body["draft"]["draft_data"]["sample"]["analysis_result_confirmation"]["measured"] == second_body["measured"]
        assert second_body["measured"] != first_body["measured"]

        # Stale recommendation read + stale submit rejection.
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
        # Revision conflict when importing with an outdated expected_revision.
        conflict = _import_raw(client, draft_id, first_bytes, expected_revision=revision_1)
        _assert_error(conflict, 409, "wizard_revision_conflict")

        # Old snapshot and old recommendation are byte-for-byte unchanged.
        old_snapshot = client.get(f"{PROFILES_PATH}/{first_trace}")
        assert old_snapshot.status_code == 200, old_snapshot.text
        assert old_snapshot.json()["profile"] == first_snapshot_profile
        old_recommendation = client.get(f"{RECOMMENDATIONS_PATH}/{first_recommendation_id}")
        assert old_recommendation.status_code == 200, old_recommendation.text
        assert old_recommendation.json() == first["recommendation"]
        # New analysis does not mutate the previous analysis record either.
        detail_old = client.get(
            f"{WIZARD}/drafts/{draft_id}/document-profiles/{first_profile['envelope']['analysis_id']}"
        )
        assert detail_old.status_code == 200
        assert detail_old.json()["profile"] == first_profile
        assert detail_old.json()["current"] is False

        # --- 5. resubmit: new snapshot/recommendation from new analysis ---
        resubmitted_response = client.post(f"{WIZARD}/drafts/{draft_id}/submit")
        assert resubmitted_response.status_code == 201, resubmitted_response.text
        second = resubmitted_response.json()
        assert second["state"] == "current"
        assert second["snapshot_trace_id"] != first_trace
        assert second["recommendation_id"] != first_recommendation_id
        assert second["binding"]["document_analysis_id"] == second_profile["envelope"]["analysis_id"]
        assert second["snapshot"]["profile"]["sample"]["analysis_result_confirmation"]["measured"] == second_body["measured"]
        current_workload = second["workload_profile"]["document_analysis"]
        assert current_workload["analysis_id"] == second_profile["envelope"]["analysis_id"]
        assert current_workload["chunk_count"]["source"] == "extrapolated"
        assert current_workload["analysis_trace_id"] == second_profile["envelope"]["trace_id"]


def test_malicious_and_broken_inputs_do_not_reach_the_draft(
    tmp_path: Path, tmp_settings: Settings
) -> None:
    """Degraded imports are rejected without changing draft state or echoing values."""
    with TestClient(create_app(tmp_settings)) as client:
        created = client.post(
            f"{WIZARD}/drafts",
            json={"title": "阶段5坏输入", "draft_data": _ready_draft_data(), "current_step": 7},
        )
        assert created.status_code == 201, created.text
        draft = created.json()
        draft_id = draft["draft_id"]
        revision = draft["revision"]

        bad_bodies = [
            (b'{"x": NaN}', "document_profile_invalid"),
            (b'{"x": "SECRET_MARKER_VALUE_123456"}', "document_profile_invalid"),
            (b"not json at all", "document_profile_invalid"),
            # Deeply nested bodies are stopped by the global request-depth guard
            # before they reach the profile parser.
            (b"[" * 80 + b"]" * 80, "wizard_draft_invalid"),
            (b"\xff\xfe\x00", "document_profile_invalid"),
        ]
        for body, expected_code in bad_bodies:
            response = _import_raw(client, draft_id, body)
            error = _assert_error(response, 422, expected_code)
            dumped = json.dumps(error, ensure_ascii=False)
            assert "SECRET_MARKER_VALUE_123456" not in dumped
            assert "not json at all" not in dumped
            assert len(dumped) < 4000

        after = client.get(f"{WIZARD}/drafts/{draft_id}").json()
        assert after["revision"] == revision
        listing = client.get(f"{WIZARD}/drafts/{draft_id}/document-profiles").json()
        assert listing["items"] == []
        assert listing["latest_analysis_id"] is None
