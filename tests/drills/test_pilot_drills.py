"""Stage 8 end-to-end desensitized pilot drills (offline, no external services).

Each test is one drill path required by the stage-8 acceptance plan:

1. normal path
2. conservative branch (unknown egress -> explicit confirmation -> new input version)
3. no feasible solution
4. PoC calibration (simulated rejected, qualified measured run calibrates)
5. security negative controls (injection, path traversal, malicious files, egress)

These are internal drills. They never stand in for formal enterprise acceptance,
and they never use real company data.
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.case_loader import load_case_bundle  # noqa: E402
from app.services.catalog_loader import build_catalog_snapshot  # noqa: E402
from app.services.profile_store import save_company_profile  # noqa: E402
from app.services.report_store import generate_and_save_report  # noqa: E402
from tests.e2e.test_benchmark_api import _calibration_body, _install_library  # noqa: E402
from tests.fixtures.stage5.corpus import (  # noqa: E402
    build_malicious_corpus,
    build_real_corpus,
    snapshot_tree,
)
from tests.unit.test_stage7_calibration import (  # noqa: E402
    LATENCY_FIELD,
    QUALITY_FIELD,
    SNAPSHOT_AT,
    TEST_CATALOG_ROOT,
    external_document,
    external_observation,
    import_run,
    raw_report_rows,
)
from tools.analyze_documents import main as analyze_main  # noqa: E402

WIZARD = "/api/v1/wizard"
REPORTS = "/api/v1/reports"
PROFILES = "/api/v1/company-profiles"
RECOMMENDATIONS = "/api/v1/recommendations"
BENCHMARKS = "/api/v1/benchmarks"

GROUPS = (
    "project",
    "documents",
    "workload",
    "security",
    "deployment",
    "budget_preferences",
    "sample",
)
EGRESS_FIELDS = (
    "raw_documents_egress_allowed",
    "retrieval_chunks_egress_allowed",
    "user_query_egress_allowed",
    "model_output_egress_allowed",
)


# --------------------------------------------------------------------------- helpers


def _load_profile(case_id: str, *, variant_id: str | None = None) -> dict[str, Any]:
    bundle = load_case_bundle(case_id)
    variant = next(
        item
        for item in bundle.variants
        if variant_id is None or item.variant_id == variant_id
    )
    return variant.input.model_dump(mode="json")


def _draft_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = {group: copy.deepcopy(payload[group]) for group in GROUPS}
    data["assumptions"] = copy.deepcopy(payload.get("assumptions", []))
    data["confidence"] = payload.get("confidence", "medium")
    return data


def _create_draft(
    client: Any, data: dict[str, Any], *, title: str, current_step: int = 8
) -> dict[str, Any]:
    response = client.post(
        f"{WIZARD}/drafts",
        json={"title": title, "draft_data": data, "current_step": current_step},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _validated(client: Any, draft_id: str) -> dict[str, Any]:
    response = client.post(f"{WIZARD}/drafts/{draft_id}/validate")
    assert response.status_code == 200, response.text
    return response.json()


def _submit(
    client: Any, draft_id: str, expected_revision: int
) -> dict[str, Any]:
    response = client.post(
        f"{WIZARD}/drafts/{draft_id}/submit",
        json={"expected_revision": expected_revision},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _codes(items: list[dict[str, Any]]) -> set[str]:
    return {item["code"] for item in items}


def _assert_error(response: Any, code: str) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert error["code"] == code
    return error


def _script_json(page_text: str, block_id: str) -> Any:
    marker = f'<script id="{block_id}" type="application/json">'
    start = page_text.index(marker) + len(marker)
    end = page_text.index("</script>", start)
    return json.loads(page_text[start:end])


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _run_recompute_cli(db_path: Path, report_id: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            "app.cli.recompute",
            "--report-id",
            report_id,
            "--db-path",
            str(db_path),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        env=_subprocess_env(),
    )


# --------------------------------------------------------------------------- drill 1


def test_drill1_normal_path_from_draft_to_recomputed_report(
    client: Any, tmp_settings: Any, offline_guard: list[Any], tmp_path: Path
) -> None:
    """正常路径：新建→八步→保存恢复→提交快照→文档分析→估算→成本评分→三档→报告→复算。"""
    payload = _load_profile("case_01_low_risk_low_load_low_budget")
    payload["project"]["project_name"] = "t5-演练-正常路径-脱敏样本"
    data = _draft_data(payload)

    # 1. create a draft at step 1 with only the project group, then restore it.
    created = _create_draft(
        client,
        {"project": copy.deepcopy(data["project"])},
        title="t5-e2e-drill1-正常路径",
        current_step=1,
    )
    draft_id = created["draft_id"]
    deleted_id = created["draft_id"]

    restored = client.get(f"{WIZARD}/drafts/{draft_id}")
    assert restored.status_code == 200, restored.text
    assert restored.json()["current_step"] == 1
    assert restored.json()["draft_data"]["project"] == data["project"]

    # 2. save the complete eight-step draft (whole-draft save), then restore again.
    saved = client.post(
        f"{WIZARD}/drafts/{draft_id}/save",
        json={
            "draft_data": data,
            "current_step": 8,
            "expected_revision": restored.json()["revision"],
        },
    )
    assert saved.status_code == 200, saved.text
    saved_body = saved.json()
    assert saved_body["current_step"] == 8
    assert saved_body["draft_data"] == data
    re_restored = client.get(f"{WIZARD}/drafts/{draft_id}")
    assert re_restored.status_code == 200, re_restored.text
    assert re_restored.json()["draft_data"] == data
    assert re_restored.json()["current_step"] == 8

    # 3. validate the eight-step draft and submit an immutable snapshot.
    validated = _validated(client, draft_id)
    assert validated["status"] == "ready"
    assert validated["can_submit"] is True
    first = _submit(client, draft_id, re_restored.json()["revision"])
    assert first["status"] == "submitted"
    assert first["state"] == "current"
    snapshot_v1 = first["snapshot_trace_id"]
    rec_v1 = first["recommendation_id"]
    assert first["snapshot"]["profile"]["trace_id"] == snapshot_v1
    assert first["recommendation"]["id"] == rec_v1
    tier_names = [tier["tier"] for tier in first["recommendation"]["tiers"]]
    assert len(tier_names) == 3
    assert len(set(tier_names)) == 3
    assert first["binding"]["document_analysis_id"] is None

    # 4. local desensitized document sample analysis via the real CLI.
    workdir = tmp_path / "drill1-work"
    corpus_info = build_real_corpus(workdir)
    assert corpus_info["corpus"] == workdir / "corpus"
    assert len(corpus_info["expected_selected"]) == 18
    env = _subprocess_env()
    cli = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(ROOT / "tools" / "analyze_documents.py"),
            "--directory",
            "corpus",
            "--output",
            "out/profile_v1.json",
            "--workdir",
            str(workdir),
            "--seed",
            "7",
            "--strategy",
            "full",
            "--max-selected-files",
            "100",
            "--source-label",
            "脱敏演练样本 v1",
            "--created-at",
            "2026-12-15T00:00:00Z",
        ],
        cwd=str(ROOT),
        capture_output=True,
        timeout=180,
        env=env,
    )
    assert cli.returncode == 0, cli.stderr.decode("utf-8", "replace")
    assert cli.stderr == b""
    cli_summary = json.loads(cli.stdout.decode("utf-8"))
    assert cli_summary["ok"] is True
    profile_path = workdir / "out" / "profile_v1.json"
    profile_bytes = profile_path.read_bytes()
    profile_doc = json.loads(profile_bytes.decode("utf-8"))
    analysis_id = profile_doc["envelope"]["analysis_id"]

    # 5. import the analyzed profile into the submitted draft; old snapshot stays.
    current_draft = client.get(f"{WIZARD}/drafts/{draft_id}").json()
    imported = client.post(
        f"{WIZARD}/drafts/{draft_id}/document-profiles/import"
        f"?expected_revision={current_draft['revision']}",
        content=profile_bytes,
        headers={"content-type": "application/json"},
    )
    assert imported.status_code == 201, imported.text
    imported_text = imported.text
    import_body = imported.json()
    assert import_body["analysis_id"] == analysis_id
    assert import_body["source_label"] == "脱敏演练样本 v1"
    assert "profile" not in import_body
    assert import_body["draft"]["status"] == "editing"
    assert import_body["draft"]["submission"]["stale"] is True
    assert import_body["draft"]["submission"]["stale_reason"] == "document_analysis_imported"
    assert import_body["draft"]["submission"]["snapshot_trace_id"] == snapshot_v1
    for forbidden in (
        "OUTSIDE_SECRET",
        "Annual leave policy",
        "季度运营报告",
        "SCRIPT_TOKEN_MUST_NOT_APPEAR",
        str(workdir),
    ):
        assert forbidden not in imported_text, forbidden

    # old snapshot and recommendation remain readable and immutable.
    old_profile = client.get(f"{PROFILES}/{snapshot_v1}")
    assert old_profile.status_code == 200
    assert old_profile.json()["profile"] == first["snapshot"]["profile"]
    old_recommendation = client.get(f"{RECOMMENDATIONS}/{rec_v1}")
    assert old_recommendation.status_code == 200
    assert old_recommendation.json() == first["recommendation"]

    # 6. validate picks up the document analysis; resubmit creates input v2.
    validated2 = _validated(client, draft_id)
    assert validated2["can_submit"] is True
    block = validated2["workload_profile"]["document_analysis"]
    assert block["analysis_id"] == analysis_id
    assert block["analysis_trace_id"] == profile_doc["envelope"]["trace_id"]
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
        assert estimate["value_range"]["lower"] <= estimate["value_range"]["upper"]
        assert estimate["formula_id"].startswith("doc_analysis_")
    second = _submit(client, draft_id, import_body["draft"]["revision"])
    snapshot_v2 = second["snapshot_trace_id"]
    rec_v2 = second["recommendation_id"]
    assert snapshot_v2 != snapshot_v1
    assert rec_v2 != rec_v1
    assert (
        second["snapshot"]["profile"]["sample"]["analysis_result_confirmation"]["measured"][
            "failed_file_count"
        ]
        == 2
    )
    assert second["binding"]["document_analysis_id"] == analysis_id
    assert second["binding"]["document_analysis_completion_status"] == "partial_failure"
    recommendation = second["recommendation"]
    assert recommendation["id"] == rec_v2
    assert recommendation["status"] in {"recommended", "partial"}
    assert len(recommendation["tiers"]) == 3
    assert recommendation["confidence"] is not None
    assert isinstance(recommendation["soft_scores"], list)
    generated_tiers = [
        tier for tier in recommendation["tiers"] if tier["status"] == "generated"
    ]
    assert generated_tiers
    for tier in generated_tiers:
        solution = tier["solution"]
        assert solution is not None
        assert solution["architecture_template_id"]
        assert solution["components"]
        assert solution["cost_estimate"] is not None
        assert solution["quality_gate"] is not None

    # 7. generate report, download JSON/HTML, verify manifest digests.
    report_response = client.post(REPORTS, json={"trace_id": snapshot_v2})
    assert report_response.status_code == 201, report_response.text
    view = report_response.json()
    report_id = view["report_id"]
    report = view["report"]
    assert view["freshness"]["stale"] is False
    assert view["freshness"]["is_latest_for_input"] is True
    assert report["trace_id"] == snapshot_v2
    assert report["recommendation_id"] == rec_v2
    assert report["status"] == "complete" or report["status"] == "partial_with_rationale"
    assert len(report["sections"]) == 13
    assert len(report["tiers"]) == 3
    assert report["input_snapshot"] is not None
    repeat_report = client.post(REPORTS, json={"trace_id": snapshot_v2})
    assert repeat_report.status_code == 201
    assert repeat_report.json()["report_id"] == report_id

    json_download = client.get(f"{REPORTS}/{report_id}/download?format=json")
    html_download = client.get(f"{REPORTS}/{report_id}/download?format=html")
    assert json_download.status_code == 200, json_download.text
    assert html_download.status_code == 200, html_download.text
    assert json_download.headers["x-report-stale"] == "false"
    assert html_download.headers["x-report-stale"] == "false"
    exported = json.loads(json_download.content.decode("utf-8"))
    assert exported == report
    assert "manifest" not in exported
    html_text = html_download.content.decode("utf-8")
    assert html_text.startswith("<!DOCTYPE html>")
    assert report_id in html_text
    assert "本阶段未执行 PoC 实测" in html_text
    assert "不构成合规认证" in html_text
    assert "<script" not in html_text.lower()
    assert 'http-equiv="Content-Security-Policy"' in html_text
    assert "default-src 'none'" in html_text
    assert snapshot_v2 in html_text or rec_v2 in html_text

    manifest_json = client.get(f"{REPORTS}/{report_id}/manifest?format=json")
    assert manifest_json.status_code == 200, manifest_json.text
    manifest = manifest_json.json()
    assert manifest["report_id"] == report_id
    assert manifest["trace_id"] == snapshot_v2
    assert manifest["report_digest"] == view["report_digest"]
    assert (
        manifest["artifact_digest"]
        == "sha256:" + hashlib.sha256(json_download.content).hexdigest()
    )
    assert manifest["byte_size"] == len(json_download.content)
    manifest_html = client.get(f"{REPORTS}/{report_id}/manifest?format=html")
    assert manifest_html.status_code == 200, manifest_html.text
    assert (
        manifest_html.json()["artifact_digest"]
        == "sha256:" + hashlib.sha256(html_download.content).hexdigest()
    )
    assert manifest_html.json()["byte_size"] == len(html_download.content)

    current = client.get(f"{WIZARD}/drafts/{draft_id}/recommendation").json()
    assert current["state"] == "current"
    assert current["recommendation_id"] == rec_v2

    # 8. fixed-command recomputation twice: deterministic and matched.
    db_path = Path(tmp_settings.db_path)
    first_cli = _run_recompute_cli(db_path, report_id)
    second_cli = _run_recompute_cli(db_path, report_id)
    assert first_cli.returncode == 0, first_cli.stderr
    assert second_cli.returncode == 0, second_cli.stderr
    assert first_cli.stdout == second_cli.stdout
    comparison = json.loads(first_cli.stdout)
    assert comparison["status"] == "matched"
    assert comparison["differences"] == []
    assert comparison["compared_field_count"] >= 1
    assert comparison["report_id"] == report_id
    assert json.loads(second_cli.stdout) == comparison
    assert offline_guard == []

    print(
        "DRILL1_TRACE_IDS "
        + json.dumps(
            {
                "draft_id": deleted_id,
                "snapshot_v1": snapshot_v1,
                "recommendation_v1": rec_v1,
                "analysis_id": analysis_id,
                "analysis_trace_id": profile_doc["envelope"]["trace_id"],
                "snapshot_v2": snapshot_v2,
                "recommendation_v2": rec_v2,
                "report_id": report_id,
            },
            ensure_ascii=False,
        )
    )


# --------------------------------------------------------------------------- drill 2


def test_drill2_unknown_egress_confirmation_new_input_and_stale_report(
    client: Any, offline_guard: list[Any]
) -> None:
    """保守分支：unknown 出域→待确认→公共 API 不视为可用→补充确认→新输入版本→旧报告过期保留。"""
    payload = _load_profile("case_09_unknown_boundary_public_api")
    payload["project"]["project_name"] = "t5-演练-保守分支-脱敏样本"
    data = _draft_data(payload)
    created = _create_draft(client, data, title="t5-e2e-drill2-保守分支")
    draft_id = created["draft_id"]

    # 1. unknown egress is flagged for explicit confirmation.
    validated = _validated(client, draft_id)
    assert validated["status"] == "ready"
    assert validated["can_submit"] is True
    assert "security.retrieval_chunks_egress_allowed" in validated["assessment"]["unknown_fields"]
    codes_before = _codes(validated["assessment"]["required_confirmations"])
    assert "unknown_data_boundary_public_api_confirmation" in codes_before

    # 2. submit: unknown is NOT treated as allowed; public API is not usable.
    first = _submit(client, draft_id, created["revision"])
    snapshot_v1 = first["snapshot_trace_id"]
    rec1 = first["recommendation"]
    rec1_id = first["recommendation_id"]
    assert first["snapshot"]["profile"]["security"]["retrieval_chunks_egress_allowed"] == "unknown"
    assert "unknown_data_boundary_public_api_confirmation" in _codes(rec1["required_confirmations"])
    generated1 = [t for t in rec1["tiers"] if t["status"] == "generated" and t["solution"]]
    assert generated1
    for tier in generated1:
        for component in tier["solution"]["components"]:
            assert component["component_id"] != "public_llm_api"
            assert component["configuration"]["placement"] != "external_service"

    # 3. first report is fresh for input v1.
    report1_response = client.post(REPORTS, json={"trace_id": snapshot_v1})
    assert report1_response.status_code == 201, report1_response.text
    report1_view = report1_response.json()
    report1_id = report1_view["report_id"]
    report1_text = report1_view["report"]
    assert report1_view["freshness"]["stale"] is False
    report1_json = client.get(f"{REPORTS}/{report1_id}/download?format=json")
    report1_html = client.get(f"{REPORTS}/{report1_id}/download?format=html")
    assert report1_json.status_code == 200
    assert report1_html.status_code == 200
    assert report1_json.headers["x-report-stale"] == "false"

    # 4. user confirms the data boundary explicitly (no egress, local deployment).
    confirmed = copy.deepcopy(data)
    for field in EGRESS_FIELDS:
        confirmed["security"][field] = False
    confirmed["security"]["external_service_permission"] = "not_allowed"
    confirmed["security"]["external_service_regions"] = None
    confirmed["deployment"]["deployment_mode"] = "enterprise_local"
    patched = client.patch(
        f"{WIZARD}/drafts/{draft_id}",
        json={
            "draft_data": {
                "security": confirmed["security"],
                "deployment": confirmed["deployment"],
            },
            "expected_revision": created["revision"],
        },
    )
    assert patched.status_code == 200, patched.text
    patched_body = patched.json()
    assert patched_body["status"] == "editing"
    assert patched_body["submission"]["stale"] is True
    assert patched_body["submission"]["stale_reason"] == "draft_modified"
    assert patched_body["submission"]["snapshot_trace_id"] == snapshot_v1
    revision2 = patched_body["revision"]

    # 5. draft edits alone do not mark the report stale; a new submitted input
    # version will (checked in step 8 below).
    still_fresh = client.get(f"{REPORTS}/{report1_id}")
    assert still_fresh.status_code == 200
    assert still_fresh.json()["freshness"]["stale"] is False

    # 6. validate + submit creates a new immutable input version (v2).
    validated2 = _validated(client, draft_id)
    assert validated2["status"] == "ready"
    assert validated2["can_submit"] is True
    assert "security.retrieval_chunks_egress_allowed" not in validated2["assessment"]["unknown_fields"]
    assert "unknown_data_boundary_public_api_confirmation" not in _codes(
        validated2["assessment"]["required_confirmations"]
    )
    second = _submit(client, draft_id, revision2)
    snapshot_v2 = second["snapshot_trace_id"]
    rec2 = second["recommendation"]
    rec2_id = second["recommendation_id"]
    assert snapshot_v2 != snapshot_v1
    assert rec2_id != rec1_id
    sec2 = second["snapshot"]["profile"]["security"]
    for field in EGRESS_FIELDS:
        assert sec2[field] is False
    assert sec2["external_service_permission"] == "not_allowed"
    assert "unknown_data_boundary_public_api_confirmation" not in _codes(rec2["required_confirmations"])
    generated2 = [t for t in rec2["tiers"] if t["status"] == "generated" and t["solution"]]
    assert generated2
    for tier in generated2:
        for component in tier["solution"]["components"]:
            assert component["configuration"]["placement"] != "external_service"

    # 7. v1 snapshot/recommendation are intact; new state points at v2.
    old_profile = client.get(f"{PROFILES}/{snapshot_v1}")
    assert old_profile.status_code == 200
    assert old_profile.json()["profile"] == first["snapshot"]["profile"]
    old_rec = client.get(f"{RECOMMENDATIONS}/{rec1_id}")
    assert old_rec.status_code == 200
    assert old_rec.json() == rec1
    current = client.get(f"{WIZARD}/drafts/{draft_id}/recommendation").json()
    assert current["state"] == "current"
    assert current["recommendation_id"] == rec2_id

    # 8. old report is stale because a newer input version exists; still readable.
    old_after = client.get(f"{REPORTS}/{report1_id}").json()
    assert old_after["freshness"]["stale"] is True
    assert old_after["freshness"]["stale_reason"] == "newer_input_snapshot_available"
    assert old_after["freshness"]["current_input_trace_id"] == snapshot_v2
    assert old_after["report"] == report1_text
    refused = client.get(f"{REPORTS}/{report1_id}/download?format=json")
    assert refused.status_code == 409, refused.text
    refused_error = _assert_error(refused, "report_stale")
    assert refused_error["details"]["report_id"] == report1_id
    stale_json = client.get(f"{REPORTS}/{report1_id}/download?format=json&allow_stale=true")
    assert stale_json.status_code == 200
    assert stale_json.headers["x-report-freshness"] == "stale"
    assert json.loads(stale_json.content) == report1_text
    stale_html = client.get(f"{REPORTS}/{report1_id}/download?format=html&allow_stale=true")
    assert stale_html.status_code == 200
    assert stale_html.headers["x-report-stale"] == "true"
    stale_manifest = client.get(f"{REPORTS}/{report1_id}/manifest?format=json")
    assert stale_manifest.status_code == 409
    assert _assert_error(stale_manifest, "report_stale")["details"]["report_id"] == report1_id
    assert client.get(f"{REPORTS}/{report1_id}/manifest?format=json&allow_stale=true").status_code == 200
    stale_after = client.get(f"{REPORTS}/{report1_id}/download?format=json&allow_stale=true")
    assert stale_after.status_code == 200
    assert stale_after.headers["x-report-stale"] == "true"
    assert stale_after.headers["x-report-stale-reason"] == "newer_input_snapshot_available"
    assert json.loads(stale_after.content) == report1_text
    default_list = client.get(REPORTS)
    assert default_list.status_code == 200
    assert report1_id not in {item["report_id"] for item in default_list.json()["reports"]}
    all_list = client.get(f"{REPORTS}?include_stale=true")
    assert all_list.status_code == 200
    assert report1_id in {item["report_id"] for item in all_list.json()["reports"]}

    # 9. a new report is generated for v2 and is not affected by old staleness.
    report2_response = client.post(REPORTS, json={"trace_id": snapshot_v2})
    assert report2_response.status_code == 201, report2_response.text
    report2_view = report2_response.json()
    report2_id = report2_view["report_id"]
    assert report2_id != report1_id
    assert report2_view["freshness"]["stale"] is False
    assert report2_view["freshness"]["is_latest_for_input"] is True
    assert report2_view["report"]["trace_id"] == snapshot_v2
    assert report2_view["report"]["recommendation_id"] == rec2_id
    latest_list = client.get(REPORTS)
    assert report2_id in {item["report_id"] for item in latest_list.json()["reports"]}
    assert offline_guard == []

    print(
        "DRILL2_TRACE_IDS "
        + json.dumps(
            {
                "draft_id": draft_id,
                "snapshot_v1": snapshot_v1,
                "recommendation_v1": rec1_id,
                "report_v1": report1_id,
                "snapshot_v2": snapshot_v2,
                "recommendation_v2": rec2_id,
                "report_v2": report2_id,
            },
            ensure_ascii=False,
        )
    )


# --------------------------------------------------------------------------- drill 3


def test_drill3_no_feasible_solution_explains_exclusions_and_never_forces_a_plan(
    client: Any, offline_guard: list[Any]
) -> None:
    """无可行方案：真实硬约束冲突→无合适方案→排除原因与解除条件→不改价/不强行出方案。"""
    payload = _load_profile(
        "case_10_hard_budget_or_missing_info", variant_id="hard_budget_no_candidate"
    )
    payload["project"]["project_name"] = "t5-演练-无可行方案-脱敏样本"
    data = _draft_data(payload)
    created = _create_draft(client, data, title="t5-e2e-drill3-无可行方案")
    draft_id = created["draft_id"]

    validated = _validated(client, draft_id)
    assert validated["status"] == "ready"
    assert validated["can_submit"] is True
    submitted = _submit(client, draft_id, created["revision"])
    snapshot_v1 = submitted["snapshot_trace_id"]
    rec1 = submitted["recommendation"]
    rec1_id = submitted["recommendation_id"]

    assert rec1["status"] == "no_suitable_solution"
    assert rec1["no_solution"] is not None
    assert rec1["no_solution"]["summary"]
    assert rec1["no_solution"]["reasons"]
    for tier in rec1["tiers"]:
        assert tier["status"] == "not_generated"
        assert tier["solution"] is None
        assert tier["not_generated_reason"]
        assert tier["unlock_conditions"]
    assert rec1["excluded_options"]
    reason_codes = set()
    for excluded in rec1["excluded_options"]:
        assert excluded["candidate"]["candidate_id"]
        assert excluded["reason_code"]
        assert excluded["message"]
        assert excluded["rule_id"]
        assert excluded["rule_version"]
        assert "field_paths" in excluded
        reason_codes.add(excluded["reason_code"])
    assert "budget_exceeded" in reason_codes
    for excluded in rec1["excluded_options"]:
        if excluded["reason_code"] == "budget_exceeded":
            assert excluded["rule_id"] == "zero_hard_budget_cap"
    # The budget is not silently changed: no plan was produced through scoring/repricing.
    assert rec1["tiers"] == [
        {"tier": tier["tier"], "status": "not_generated", "solution": None,
         "not_generated_reason": tier["not_generated_reason"],
         "unlock_conditions": tier["unlock_conditions"]}
        for tier in rec1["tiers"]
    ]

    # Report carries the same no-solution conclusion and unlock conditions.
    report_response = client.post(REPORTS, json={"trace_id": snapshot_v1})
    assert report_response.status_code == 201, report_response.text
    view = report_response.json()
    report_id = view["report_id"]
    report = view["report"]
    assert report["status"] == "no_solution"
    assert report["no_solution"] is not None
    assert report["no_solution"]["summary"]
    for tier in report["tiers"]:
        assert tier["status"] == "not_generated"
        assert tier["solution"] is None
        assert tier["not_generated_reason"]
        assert tier["unlock_conditions"]
    assert report["excluded_options"]
    assert {item["reason_code"] for item in report["excluded_options"]} >= {"budget_exceeded"}
    json_download = client.get(f"{REPORTS}/{report_id}/download?format=json")
    assert json_download.status_code == 200
    assert json.loads(json_download.content) == report
    html_download = client.get(f"{REPORTS}/{report_id}/download?format=html")
    assert html_download.status_code == 200
    html_text = html_download.content.decode("utf-8")
    assert "本阶段未执行 PoC 实测" in html_text
    assert "不构成合规认证" in html_text
    assert "解除条件" in html_text
    assert "budget_exceeded" in html_text
    assert "<script" not in html_text.lower()

    # Reordering preferences cannot turn an infeasible problem into a plan.
    reordered = copy.deepcopy(data)
    reordered["budget_preferences"]["preference_ranking"] = {
        "value_status": "known",
        "order": ["quality", "latency", "ops_simplicity", "cost"],
    }
    created2 = _create_draft(client, reordered, title="t5-e2e-drill3-偏好重排")
    _validated(client, created2["draft_id"])
    submitted2 = _submit(client, created2["draft_id"], created2["revision"])
    rec2 = submitted2["recommendation"]
    assert rec2["status"] == "no_suitable_solution"
    assert rec2["no_solution"] is not None
    for tier in rec2["tiers"]:
        assert tier["status"] == "not_generated"
        assert tier["solution"] is None
        assert tier["not_generated_reason"]
        assert tier["unlock_conditions"]
    assert {item["reason_code"] for item in rec2["excluded_options"]} >= {"budget_exceeded"}
    assert rec2["id"] != rec1_id
    assert offline_guard == []

    print(
        "DRILL3_TRACE_IDS "
        + json.dumps(
            {
                "draft_id": draft_id,
                "snapshot_v1": snapshot_v1,
                "recommendation_v1": rec1_id,
                "report_id": report_id,
                "snapshot_reordered": submitted2["snapshot_trace_id"],
                "recommendation_reordered": submitted2["recommendation_id"],
            },
            ensure_ascii=False,
        )
    )


# --------------------------------------------------------------------------- drill 4


def test_drill4_poc_calibration_only_qualified_measured_run_calibrates(
    client: Any, tmp_settings: Any, offline_guard: list[Any]
) -> None:
    """PoC 校准：模拟结果不校准→导入合格实测→条件校验→新推荐与报告→追溯与复算。"""
    db_path = Path(tmp_settings.db_path)
    project_root = Path(tmp_settings.project_root)
    profile = load_case_bundle("case_01_low_risk_low_load_low_budget").variants[0].input
    save_company_profile(db_path, profile)
    snapshot = build_catalog_snapshot(
        TEST_CATALOG_ROOT,
        snapshot_id="stage8-drill-snapshot",
        created_at=SNAPSHOT_AT,
        trace_id=profile.trace_id,
    )
    baseline_record = generate_and_save_report(
        db_path,
        profile.trace_id,
        engine_catalog_snapshot=snapshot,
    )
    baseline = {
        "baseline_report_id": baseline_record["report_id"],
        "db_path": db_path,
        "project_root": project_root,
    }
    _install_library(project_root)
    baseline_rows = raw_report_rows(db_path, baseline["baseline_report_id"])

    # 1. simulated results can never calibrate.
    import_run(
        db_path,
        "run-sim",
        document=external_document(
            import_id="import-sim",
            origin="simulated",
            trace_id="trace-sim",
            observations=[external_observation(simulated=True)],
        ),
    )
    sim_sources = client.get(f"{BENCHMARKS}/runs/run-sim/metric-sources")
    assert sim_sources.status_code == 200, sim_sources.text
    assert sim_sources.json()["simulated"] is True
    assert sim_sources.json()["origin"] == "simulated"
    assert any(
        "simulated" in note and "不参与正式校准" in note
        for note in sim_sources.json()["notes"]
    )
    sim_response = client.post(
        f"{BENCHMARKS}/calibrations",
        json=_calibration_body(
            baseline, run_id="run-sim", version_id="calver-sim"
        ),
    )
    assert sim_response.status_code == 201, sim_response.text
    sim_outcome = sim_response.json()
    assert sim_outcome["status"] == "needs_new_test"
    assert {reason["code"] for reason in sim_outcome["reasons"]} == {"simulated_origin"}
    assert sim_outcome["recalculation"] is None
    assert sim_outcome["version"]["new_report_id"] is None
    assert sim_outcome["version"]["new_recommendation_id"] is None
    assert sim_outcome["links"].get("report") is None
    assert sim_outcome["version"]["estimates"][LATENCY_FIELD]["lower"] == pytest.approx(180.0)
    assert raw_report_rows(db_path, baseline["baseline_report_id"]) == baseline_rows
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1

    # 2. import a qualified real measured run and verify comparability conditions.
    import_run(db_path, "run-cal-1")
    run = client.get(f"{BENCHMARKS}/runs/run-cal-1")
    assert run.status_code == 200
    run_data = run.json()
    assert run_data["simulated"] is False
    run_sources = client.get(f"{BENCHMARKS}/runs/run-cal-1/metric-sources")
    assert run_sources.status_code == 200
    assert run_sources.json()["origin"] == "external_real"
    assert run_sources.json()["simulated"] is False
    comparability = client.get(
        f"{BENCHMARKS}/runs/run-cal-1/comparability?other_run_id=run-sim"
    )
    assert comparability.status_code == 200
    comp = comparability.json()
    assert comp["comparable"] is False
    assert {"origin_mismatch", "simulated_flag_mismatch"} <= {
        reason["code"] for reason in comp["reasons"]
    }

    # 3. calibration after explicit confirmation: conditions checked, new version created.
    response = client.post(f"{BENCHMARKS}/calibrations", json=_calibration_body(baseline))
    assert response.status_code == 201, response.text
    outcome = response.json()
    assert outcome["status"] == "calibrated"
    assert outcome["reasons"] == []
    assert outcome["run_id"] == "run-cal-1"
    assert outcome["trace_id"] == "trace-import-1"
    version = outcome["version"]
    assert version["version_id"] == "calver-1"
    assert version["status"] == "calibrated"
    assert version["baseline_report_id"] == baseline["baseline_report_id"]
    assert version["applied_fields"] == [LATENCY_FIELD, QUALITY_FIELD]
    assert version["rejected_fields"] == []
    latency_records = [
        record
        for record in outcome["records"]
        if record["estimate_field"] == LATENCY_FIELD and record["applied"]
    ]
    assert latency_records
    checks = latency_records[0]["condition_checks"]
    assert [check["condition_id"] for check in checks] == ["cond-hardware"]
    assert checks[0]["satisfied"] is True
    assert checks[0]["observed"] == "hw-1"
    new_report_id = version["new_report_id"]
    new_rec_id = version["new_recommendation_id"]
    assert new_report_id and new_rec_id
    assert version["estimates"][LATENCY_FIELD]["lower"] == pytest.approx(100.0)
    assert version["estimates"][QUALITY_FIELD]["lower"] == pytest.approx(1.0)
    assert outcome["links"]["report"] == f"{REPORTS}/{new_report_id}"
    assert outcome["links"]["report_provenance"] == (
        f"{BENCHMARKS}/reports/{new_report_id}/provenance"
    )
    assert outcome["links"]["recommendation"] == f"{RECOMMENDATIONS}/{new_rec_id}"

    # baseline report immutable; a second report exists.
    assert raw_report_rows(db_path, baseline["baseline_report_id"]) == baseline_rows
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 2

    # 4. trace back the benchmark run and recompute the new report.
    trace = client.get(f"{BENCHMARKS}/traces/trace-import-1")
    assert trace.status_code == 200
    trace_data = trace.json()
    assert trace_data["counts"] == {"runs": 1, "calibrations": 1}
    assert trace_data["runs"][0]["run_id"] == "run-cal-1"
    by_run = client.get(f"{BENCHMARKS}/calibrations?run_id=run-cal-1")
    assert by_run.status_code == 200
    assert by_run.json()["count"] == 1
    by_run_payload = by_run.json()["calibrations"][0]
    assert by_run_payload["version_id"] == "calver-1"
    assert by_run_payload["new_report_id"] == new_report_id
    provenance_response = client.get(f"{BENCHMARKS}/reports/{new_report_id}/provenance")
    assert provenance_response.status_code == 200
    prov = provenance_response.json()
    assert prov["has_provenance"] is True
    provenance = prov["provenance"]
    assert provenance["calibration_version_id"] == "calver-1"
    assert provenance["run_ids"] == ["run-cal-1"]
    assert provenance["benchmark_trace_ids"] == ["trace-import-1"]
    assert provenance["baseline_report_id"] == baseline["baseline_report_id"]
    assert provenance["mapping_id"] == "map-1"
    changes = {change["estimate_field"]: change for change in prov["metric_changes"]}
    latency_change = changes[LATENCY_FIELD]
    assert latency_change["source_before"] == "estimate"
    assert latency_change["source_after"] == "poc_measured"
    assert latency_change["applied"] is True
    assert latency_change["measured"]["value"] == pytest.approx(100.0)
    assert latency_change["calibrated_estimate"]["lower"] == pytest.approx(100.0)
    assert latency_change["run_id"] == "run-cal-1"
    assert latency_change["trace_id"] == "trace-import-1"
    assert changes[QUALITY_FIELD]["applied"] is True
    assert LATENCY_FIELD in prov["metric_source_summary"]["poc_measured"]
    assert QUALITY_FIELD in prov["metric_source_summary"]["poc_measured"]
    assert prov["benchmark_runs"][0]["run_id"] == "run-cal-1"
    assert prov["benchmark_runs"][0]["found"] is True
    assert prov["calibrations"][0]["version_id"] == "calver-1"
    assert prov["ranking_impact"]["summary"]

    old_report = client.get(f"{REPORTS}/{baseline['baseline_report_id']}")
    assert old_report.status_code == 200
    old_view = old_report.json()
    assert old_view["report"]["provenance"] is None
    new_report = client.get(f"{REPORTS}/{new_report_id}")
    assert new_report.status_code == 200
    new_view = new_report.json()
    assert new_view["report"]["provenance"]["calibration_version_id"] == "calver-1"
    assert new_view["report"]["provenance"]["run_ids"] == ["run-cal-1"]
    new_rec_response = client.get(f"{RECOMMENDATIONS}/{new_rec_id}")
    assert new_rec_response.status_code == 200
    new_rec = new_rec_response.json()
    assert new_rec["provenance"]["calibration_version_id"] == "calver-1"
    assert new_rec["provenance"]["run_ids"] == ["run-cal-1"]
    rec_trace = client.get(f"{BENCHMARKS}/traces/trace-import-1")
    assert rec_trace.status_code == 200

    # 5. new report HTML shows provenance and traceability links.
    report_html = client.get(f"{REPORTS}/{new_report_id}/download?format=html")
    assert report_html.status_code == 200
    html_text = report_html.content.decode("utf-8")
    assert "阶段 7 PoC 实测来源与校准追溯" in html_text
    assert "run-cal-1" in html_text
    assert "trace-import-1" in html_text
    assert "poc_measured" in html_text
    assert "estimate" in html_text
    ranking_summary = prov["ranking_impact"]["summary"]
    assert ranking_summary in html_text
    if prov["ranking_impact"]["affects_ranking"]:
        assert "影响推荐排序" in html_text
    else:
        assert "不影响推荐排序" in html_text
    assert "<script" not in html_text.lower()

    # 6. API recompute and fixed-command CLI recompute both match, with provenance.
    api_recompute = client.post(f"{BENCHMARKS}/reports/{new_report_id}/recompute")
    assert api_recompute.status_code == 200, api_recompute.text
    api_payload = api_recompute.json()
    assert api_payload["status"] == "matched"
    assert api_payload["differences"] == []
    assert api_payload["report_id"] == new_report_id
    calibration_source = api_payload["calibration_source"]
    assert calibration_source is not None
    assert calibration_source["calibration_version_id"] == "calver-1"
    assert calibration_source["run_ids"] == ["run-cal-1"]
    assert calibration_source["metric_sources"][LATENCY_FIELD] == "poc_measured"
    cli_result = _run_recompute_cli(db_path, new_report_id)
    assert cli_result.returncode == 0, cli_result.stderr
    cli_payload = json.loads(cli_result.stdout)
    assert cli_payload["status"] == "matched"
    assert cli_payload["differences"] == []
    assert cli_payload["report_id"] == new_report_id
    assert cli_payload["calibration_source"]["calibration_version_id"] == "calver-1"
    assert cli_payload["calibration_source"]["run_ids"] == ["run-cal-1"]
    assert offline_guard == []

    print(
        "DRILL4_TRACE_IDS "
        + json.dumps(
            {
                "baseline_report_id": baseline["baseline_report_id"],
                "simulated_version_id": sim_outcome["version"]["version_id"],
                "calibration_version_id": "calver-1",
                "run_id": "run-cal-1",
                "benchmark_trace_id": "trace-import-1",
                "new_report_id": new_report_id,
                "new_recommendation_id": new_rec_id,
            },
            ensure_ascii=False,
        )
    )


# --------------------------------------------------------------------------- drill 5


HOSTILE_TITLE = "<script>alert('drill-page')</script>"
HOSTILE_PROJECT = "<img src=x onerror=alert(1)>"
HOSTILE_ASSUMPTION = "<svg onload=alert(2)>"


def test_drill5_security_negative_controls(
    client: Any, tmp_settings: Any, offline_guard: list[Any], tmp_path: Path, capsys: Any
) -> None:
    """安全负控：注入、越界路径、恶意文件、未授权外发均被阻止。"""
    # ---- 1. injection into wizard page / API / report is escaped, never executed.
    payload = _load_profile("case_02_no_egress_no_gpu")
    data = _draft_data(payload)
    data["project"]["project_name"] = HOSTILE_PROJECT
    data["assumptions"] = [HOSTILE_ASSUMPTION]
    created = _create_draft(client, data, title=HOSTILE_TITLE)
    draft_id = created["draft_id"]
    revision = created["revision"]

    for path in ("/wizard", f"/wizard/{draft_id}"):
        page = client.get(path)
        assert page.status_code == 200
        for value in (HOSTILE_TITLE, HOSTILE_PROJECT, HOSTILE_ASSUMPTION):
            assert value not in page.text, (path, value)
        assert "<script>alert(" not in page.text
        assert "<img src=x" not in page.text
        assert "<svg onload=" not in page.text
    list_page = client.get("/wizard").text
    assert "\\u003c" in list_page
    drafts_block = _script_json(list_page, "wizard-drafts")
    matched = [item for item in drafts_block if item.get("draft_id") == draft_id]
    assert matched and matched[0]["title"] == HOSTILE_TITLE
    detail_page = client.get(f"/wizard/{draft_id}").text
    assert f'data-draft-id="{draft_id}"' in detail_page
    assert HOSTILE_ASSUMPTION not in detail_page

    validated = _validated(client, draft_id)
    assert validated["status"] == "ready"
    assert validated["can_submit"] is True
    submitted = _submit(client, draft_id, revision)
    snapshot_trace = submitted["snapshot_trace_id"]
    report_response = client.post(REPORTS, json={"trace_id": snapshot_trace})
    assert report_response.status_code == 201, report_response.text
    report_view = report_response.json()
    report_id = report_view["report_id"]
    report = report_view["report"]
    assert HOSTILE_PROJECT in json.dumps(report, ensure_ascii=False)
    report_json = client.get(f"{REPORTS}/{report_id}/download?format=json")
    assert report_json.status_code == 200
    exported = json.loads(report_json.content)
    assert HOSTILE_PROJECT in json.dumps(exported, ensure_ascii=False)
    assert HOSTILE_ASSUMPTION in json.dumps(exported, ensure_ascii=False)
    report_html = client.get(f"{REPORTS}/{report_id}/download?format=html")
    assert report_html.status_code == 200
    html_text = report_html.content.decode("utf-8")
    for value in (HOSTILE_TITLE, HOSTILE_PROJECT, HOSTILE_ASSUMPTION):
        assert value not in html_text, value
    assert html.escape(HOSTILE_PROJECT, quote=True) in html_text
    assert "<script" not in html_text.lower()
    assert "<img src=x" not in html_text
    assert "<svg onload=" not in html_text
    assert 'http-equiv="Content-Security-Policy"' in html_text
    assert "default-src 'none'" in html_text

    # ---- 2. path traversal / output overlap are refused by the document CLI.
    guard = tmp_path / "path_guard"
    (guard / "input").mkdir(parents=True)
    (guard / "outside").mkdir()
    (guard / "input" / "sample.txt").write_text("safe drill sample", encoding="utf-8")
    (guard / "outside" / "secret.txt").write_text(
        "OUTSIDE_SECRET_DO_NOT_READ", encoding="utf-8"
    )
    attempts = [
        (
            ["--directory", "../outside/secret.txt", "--output", "out/profile.json"],
            "path_traversal_rejected",
        ),
        (
            ["--directory", "input", "--output", "input/profile.json"],
            "output_inside_input_directory",
        ),
        (
            ["--input", "input/sample.txt", "--output", "input/sample.txt"],
            "output_overlaps_input_file",
        ),
    ]
    capsys.readouterr()
    for args_tail, expected_code in attempts:
        out = guard / "out" / "profile.json"
        if out.exists():
            out.unlink()
        code = analyze_main(
            [
                *args_tail,
                "--workdir",
                str(guard),
                "--seed",
                "7",
                "--strategy",
                "full",
                "--max-selected-files",
                "100",
                "--source-label",
                "path_guard",
                "--created-at",
                "2026-12-15T00:00:00Z",
            ]
        )
        captured = capsys.readouterr()
        assert code == 2, (args_tail, captured.err)
        lines = [line for line in captured.err.splitlines() if line.strip()]
        assert lines
        error_payload = json.loads(lines[-1])
        error_code = error_payload.get("error", {}).get("code") or error_payload.get("code")
        assert error_code == expected_code, (args_tail, captured.err)
        assert "OUTSIDE_SECRET_DO_NOT_READ" not in captured.out + captured.err
        assert not out.exists()
    assert (guard / "input" / "sample.txt").read_text(encoding="utf-8") == "safe drill sample"
    assert (guard / "outside" / "secret.txt").exists()

    # ---- 3. malicious file corpus is quarantined: no execution, no side effects, no leaks.
    malicious_workdir = tmp_path / "malicious_work"
    malicious_info = build_malicious_corpus(malicious_workdir)
    malicious_root = Path(malicious_info["root"])
    before_tree = snapshot_tree(malicious_root)
    capsys.readouterr()
    code = analyze_main(
        [
            "--directory",
            str(malicious_root),
            "--output",
            str(malicious_workdir / "out" / "profile.json"),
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
    captured = capsys.readouterr()
    assert code == 0, captured.err
    raw_output = (malicious_workdir / "out" / "profile.json").read_text(encoding="utf-8")
    for token in (
        "PWNED_BY_MALICIOUS_SAMPLE",
        "SCRIPT_TOKEN_MUST_NOT_APPEAR",
        "127.0.0.1",
    ):
        assert token not in raw_output, token
    assert snapshot_tree(malicious_root) == before_tree
    assert "PWNED_BY_MALICIOUS_SAMPLE" not in captured.out + captured.err

    # ---- 4. unauthorized egress stays blocked: no external placement, no outbound call.
    egress_payload = _load_profile("case_09_unknown_boundary_public_api")
    egress_payload["project"]["project_name"] = "t5-演练-负控-禁止外发-脱敏样本"
    for field in EGRESS_FIELDS:
        egress_payload["security"][field] = False
    egress_payload["security"]["external_service_permission"] = "not_allowed"
    egress_payload["security"]["external_service_regions"] = None
    egress_data = _draft_data(egress_payload)
    created_egress = _create_draft(
        client, egress_data, title="t5-e2e-drill5-未授权外发负控"
    )
    validated_egress = _validated(client, created_egress["draft_id"])
    # No-egress external-service input stays blocked: no formal recommendation
    # may be generated while the deployment requirement cannot be met.
    assert validated_egress["status"] == "blocked"
    assert validated_egress["can_submit"] is False
    assert validated_egress["assessment"]["hard_conflicts"]
    blocked_submit = client.post(
        f"{WIZARD}/drafts/{created_egress['draft_id']}/submit",
        json={"expected_revision": created_egress["revision"]},
    )
    assert blocked_submit.status_code == 409
    blocked_error = _assert_error(blocked_submit, "wizard_draft_blocked")
    assert blocked_error["details"]["assessment"]["status"] == "blocked"
    assert client.get(
        f"{WIZARD}/drafts/{created_egress['draft_id']}/recommendation"
    ).status_code == 404
    assert offline_guard == []
    assert "unexpected outbound attempt" not in json.dumps(offline_guard, default=str)

    print(
        "DRILL5_TRACE_IDS "
        + json.dumps(
            {
                "draft_id": draft_id,
                "snapshot_trace": snapshot_trace,
                "report_id": report_id,
                "egress_blocked_draft_id": created_egress["draft_id"],
                "egress_hard_conflict_codes": sorted(
                    _codes(validated_egress["assessment"]["hard_conflicts"])
                ),
            },
            ensure_ascii=False,
        )
    )
