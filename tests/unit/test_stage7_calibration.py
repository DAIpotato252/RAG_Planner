"""Stage 7 calibration: qualified real measurements -> new estimate version,
new recommendation/report, fixed recomputation, with old objects untouched."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.db.init_db import init_db
from app.services.benchmark_calibration import (
    APPLIED_REPLACEMENT_REASON,
    CalibrationError,
    apply_calibration,
    get_calibration_version,
    get_latest_calibration_version,
    list_calibration_versions,
)
from app.services.benchmark_contracts import eval_set_content_digest
from app.services.benchmark_runner import import_external_benchmark_run
from app.services.case_loader import load_case_bundle
from app.services.catalog_loader import build_catalog_snapshot
from app.services.profile_store import save_company_profile
from app.services.recompute import recompute_report
from app.services.report_store import (
    generate_and_save_report,
    get_report_record,
    load_report_context,
)
from app.schemas.benchmark import (
    BenchmarkProtocol,
    EvalSet,
    EstimateValue,
    MeasurementOrigin,
    MetricToEstimateMapping,
)

ROOT = Path(__file__).resolve().parents[2]
TEST_CATALOG_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
SNAPSHOT_AT = "2026-12-16T00:00:00Z"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Strict-schema fixture builders
# ---------------------------------------------------------------------------
def protocol_payload(
    *,
    concurrency: int = 1,
    request_count: int = 10,
    repeats: int = 1,
    threshold: float = 0.0,
    pass_metric: str = "recall_at_k@2",
) -> dict:
    return {
        "protocol_id": "proto-1",
        "protocol_version": "1.0.0",
        "title": "Stage 7 calibration protocol",
        "objective": "Verify qualified real measurement calibration.",
        "scope_in": ["internal docs QA"],
        "scope_out": ["multi-tenant scale"],
        "candidates": [
            {
                "candidate_id": "cand-1",
                "display_name": "Candidate cand-1",
                "measurement_scope": "end_to_end",
                "generation_model": {"model_id": "model-a", "provider": "test-provider"},
                "embedding_model": {"model_id": "embed-1", "provider": "test-provider"},
                "vector_store": {"store_type": "local_faiss"},
                "deployment": {"deployment_mode": "local"},
            }
        ],
        "dataset": {
            "eval_set_id": "eval-1",
            "eval_set_version": "1.0.0",
            "source": "internal docs",
            "representativeness": {
                "value_status": "known",
                "description": "Covers the main support topics.",
            },
        },
        "environment": {
            "hardware": [
                {
                    "hardware_id": "hw-1",
                    "role": "server",
                    "description": "8-core test server",
                    "cpu_cores": 8,
                    "memory_gb": 32,
                }
            ],
            "os": "Ubuntu 22.04",
            "runtime": "Python 3.12",
            "dependencies": {"pydantic": "2.10.4", "uvicorn": "0.30.0"},
        },
        "params": {
            "chunk_size_tokens": 512,
            "chunk_overlap_tokens": 64,
            "top_k": 5,
            "rerank_top_k": 3,
            "temperature": 0.0,
        },
        "load": {
            "concurrency": concurrency,
            "request_count": request_count,
            "warmup_requests": 0,
            "measurement_duration_seconds": 120,
            "timeout_seconds": 30,
        },
        "latency_definitions": {
            "unit": "ms",
            "first_token": "from request accepted until first streamed token",
            "full_answer": "from request accepted until the final answer token",
            "queue": "from client send until the request starts executing",
            "residency": "time the request occupies a worker slot",
        },
        "metric_definitions": {
            "retrieval_metrics": [
                {"metric_name": "recall_at_k", "k": 2, "definition": "share of expected documents found in top 2"},
                {"metric_name": "hit_rate_at_k", "k": 2, "definition": "at least one expected document in top 2"},
                {"metric_name": "mrr", "definition": "reciprocal rank of the first relevant document"},
                {"metric_name": "precision_at_k", "k": 2, "definition": "relevant documents divided by top 2"},
                {"metric_name": "ndcg_at_k", "k": 2, "definition": "binary nDCG at top 2"},
            ],
            "answer_metrics": [
                {"metric_name": "key_point_coverage", "definition": "key point coverage", "scoring_method_id": "sm-1"},
                {"metric_name": "citation_presence", "definition": "answer carries at least one citation", "scoring_method_id": "sm-1"},
                {"metric_name": "citation_support", "definition": "citations found in retrieved sources", "scoring_method_id": "sm-1"},
            ],
            "success_rate": {
                "definition": "successful valid requests divided by valid requests",
                "success_criteria": ["HTTP 200 with non-empty answer"],
            },
            "cost": {
                "definition": "total billed cost divided by successful tasks",
                "basis": "per_successful_task",
                "unit": "major_currency_per_task",
                "currency": {"code": "CNY"},
            },
        },
        "scoring_methods": [
            {
                "method_id": "sm-1",
                "method_type": "rule_based",
                "description": "deterministic key point and citation checks",
                "rubric": ["must mention the refund window"],
            }
        ],
        "thresholds": {
            "pass_criteria": [
                {
                    "rule_id": "rule-recall",
                    "metric_name": pass_metric,
                    "statistic": "mean",
                    "comparator": ">=",
                    "threshold": threshold,
                    "unit": "ratio",
                }
            ],
            "failure_conditions": ["any request exceeds the timeout"],
            "invalid_conditions": [
                {
                    "code": "timeout_rule",
                    "description": "timeouts are recorded as invalid samples",
                    "max_invalid_ratio": 0.05,
                }
            ],
        },
        "statistics": {
            "random_seed": 7,
            "repeats": repeats,
            "repeat_aggregation": "mean",
            "percentile_method": "linear_interpolation",
            "confidence_interval": "none",
        },
    }


def make_protocol(**kwargs) -> BenchmarkProtocol:
    return BenchmarkProtocol.model_validate(protocol_payload(**kwargs))


def question_payload(question_id: str = "q-1") -> dict:
    return {
        "question_id": question_id,
        "question_version": "1.0.0",
        "question_text": f"What is the refund window ({question_id})?",
        "question_type": "factoid",
        "expected_document_ids": ["doc-1"],
        "expected_segment_ids": ["seg-1"],
        "reference_answer": "Refunds are accepted within 30 days.",
        "answer_key_points": [{"key_point_id": "kp-1", "text": "30 days", "required": True}],
        "synonyms": ["refund period"],
        "scoring_rules": [
            {
                "rule_id": "qr-1",
                "rule_type": "key_point_match",
                "description": "all required key points must be present",
                "scoring_method_id": "sm-1",
            }
        ],
        "flags": {},
        "source": {"source_type": "sme", "source_reference": "SME interview"},
        "desensitization_status": "not_applicable",
        "ground_truth_origin": "domain_expert",
        "tags": ["refund"],
    }


def make_eval_set(*, question_ids: tuple[str, ...] = ("q-1",)) -> EvalSet:
    return EvalSet.model_validate(
        {
            "eval_set_id": "eval-1",
            "eval_set_version": "1.0.0",
            "title": "Stage 7 calibration eval set",
            "source": {"source_type": "internal_docs", "source_name": "Internal docs"},
            "desensitization": {"status": "not_applicable"},
            "domain_tags": ["support"],
            "languages": ["zh-CN"],
            "representativeness": {
                "value_status": "known",
                "description": "Covers the main support topics.",
            },
            "ground_truth_policy": {"allowed_origins": ["human", "domain_expert", "model_assisted"]},
            "questions": [question_payload(qid) for qid in question_ids],
        }
    )


def price_snapshot():
    from app.services.benchmark_metrics import PriceSnapshot

    return PriceSnapshot.model_validate(
        {
            "snapshot_id": "price-1",
            "currency": {"code": "CNY"},
            "price_unit": "per_1k_units",
            "prices": {"input_tokens": 2.0, "output_tokens": 4.0},
        }
    )


def external_observation(
    question_id: str = "q-1",
    *,
    request_index: int = 0,
    simulated: bool = False,
    **overrides,
) -> dict:
    payload = {
        "observation_id": f"ext-obs-{question_id}-{request_index:04d}",
        "question_id": question_id,
        "repeat_index": 1,
        "request_index": request_index,
        "outcome": "success",
        "latency_unit": "ms",
        "queue_latency": 5.0,
        "first_token_latency": 20.0,
        "full_answer_latency": 100.0,
        "residency_latency": 105.0,
        "retrieval_latency": 3.0,
        "retrieval_status": "ok",
        "retrieved_document_ids": ["doc-1"],
        "retrieved_segment_ids": ["seg-1"],
        "citations": ["doc-1"],
        "answer_text": "Refunds are accepted within 30 days.",
        "simulated": simulated,
        "usage": {"input_tokens": 100, "output_tokens": 50},
        "usage_source": "measured",
    }
    payload.update(overrides)
    return payload


def external_document(**overrides) -> dict:
    payload = {
        "schema_version": "1.0.0",
        "import_id": "import-1",
        "origin": "external_measured",
        "protocol_id": "proto-1",
        "protocol_version": "1.0.0",
        "eval_set_id": "eval-1",
        "eval_set_version": "1.0.0",
        "candidate_id": "cand-1",
        "probe_name": "external-probe",
        "probe_version": "1.0.0",
        "executor": "ci",
        "trace_id": "trace-import-1",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "observations": [external_observation()],
        "notes": ["measured by external harness"],
    }
    payload.update(overrides)
    return payload


def import_run(
    db_path: Path,
    run_id: str = "run-cal-1",
    *,
    protocol: BenchmarkProtocol | None = None,
    eval_set: EvalSet | None = None,
    document: dict | None = None,
):
    protocol = protocol or make_protocol()
    eval_set = eval_set or make_eval_set()
    result = import_external_benchmark_run(
        db_path,
        document if document is not None else external_document(),
        protocol=protocol,
        eval_set=eval_set,
        run_id=run_id,
        price_snapshot=price_snapshot(),
    )
    return result, protocol, eval_set


LATENCY_FIELD = "candidate.lightweight_api.full_answer_latency_p95"
QUALITY_FIELD = "candidate.lightweight_api.recall_at_k"
CAPACITY_FIELD = "candidate.lightweight_api.storage_capacity_gb"
UNKNOWN_FIELD = "candidate.hybrid.unknown_estimate"


def baseline_estimates() -> dict[str, EstimateValue]:
    return {
        LATENCY_FIELD: EstimateValue(
            value_status="known", lower=180.0, upper=240.0, unit="ms"
        ),
        QUALITY_FIELD: EstimateValue(
            value_status="known", lower=0.6, upper=0.6, unit="ratio"
        ),
        CAPACITY_FIELD: EstimateValue(
            value_status="known", lower=50.0, upper=80.0, unit="gb"
        ),
        UNKNOWN_FIELD: EstimateValue(value_status="unknown", unit="ratio"),
    }


def mapping_payload(
    *,
    entries: list[dict] | None = None,
    mapping_id: str = "map-1",
    mapping_version: str = "1.0.0",
) -> dict:
    if entries is None:
        entries = [
            {
                "entry_id": "entry-latency",
                "benchmark_metric": "full_answer_latency",
                "aggregate_statistic": "p95",
                "estimate_field": LATENCY_FIELD,
                "estimate_domain": "latency",
                "source_unit": "ms",
                "estimate_unit": "ms",
                "accepted_origins": ["external_real"],
                "required_conditions": [
                    {
                        "condition_id": "cond-hardware",
                        "protocol_field_path": "environment.hardware[0].hardware_id",
                        "expected": "hw-1",
                        "description": "same measured server class",
                    }
                ],
                "description": "calibrate full-answer P95",
            },
            {
                "entry_id": "entry-quality",
                "benchmark_metric": "recall_at_k",
                "aggregate_statistic": "value",
                "estimate_field": QUALITY_FIELD,
                "estimate_domain": "quality",
                "source_unit": "ratio",
                "estimate_unit": "ratio",
                "accepted_origins": ["external_real"],
                "required_conditions": [],
                "description": "calibrate retrieval quality",
            },
        ]
    return {
        "schema_version": "1.0.0",
        "mapping_id": mapping_id,
        "mapping_version": mapping_version,
        "description": "stage 7 calibration mapping",
        "entries": entries,
    }


def make_mapping(**kwargs) -> MetricToEstimateMapping:
    return MetricToEstimateMapping.model_validate(mapping_payload(**kwargs))


@pytest.fixture
def baseline(tmp_path):
    db_path = tmp_path / "calibration.sqlite3"
    init_db(db_path)
    bundle = load_case_bundle("case_01_low_risk_low_load_low_budget")
    profile = next(v.input for v in bundle.variants if v.variant_id == "default")
    save_company_profile(db_path, profile)
    snapshot = build_catalog_snapshot(
        TEST_CATALOG_ROOT,
        snapshot_id="stage7-cal-snapshot",
        created_at=SNAPSHOT_AT,
        trace_id=profile.trace_id,
    )
    record = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=snapshot
    )
    return {
        "db_path": db_path,
        "profile": profile,
        "baseline_report_id": record["report_id"],
        "baseline_record": record,
    }


def raw_report_rows(db_path: Path, report_id: str) -> tuple:
    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT report_id, recommendation_id, trace_id, status, input_sha256, "
            "input_lineage, report_json, recommendation_json, trace_json, report_digest, "
            "created_at, saved_at FROM reports WHERE report_id = ?",
            (report_id,),
        ).fetchone()
        snapshots = connection.execute(
            "SELECT report_id, kind, snapshot_id, schema_version, content_sha256, snapshot_json, created_at "
            "FROM report_snapshots WHERE report_id = ? ORDER BY kind, snapshot_id",
            (report_id,),
        ).fetchall()
    return row, snapshots


def evidence_for(report_id: str, db_path: Path) -> dict[tuple[str, str], object]:
    context = load_report_context(db_path, report_id)
    result = {}
    for key, evidence in (context["score_evidence"] or {}).items():
        result[(str(getattr(key[0], "value", key[0])), str(getattr(key[1], "value", key[1])))] = evidence
    return result


# ---------------------------------------------------------------------------
# Success path: qualified real run -> new calibration version / recommendation / report
# ---------------------------------------------------------------------------
def test_qualified_real_run_calibrates_new_version_and_recomputes(baseline):
    db_path = baseline["db_path"]
    profile = baseline["profile"]
    baseline_report_id = baseline["baseline_report_id"]
    baseline_record = baseline["baseline_record"]
    run_result, protocol, eval_set = import_run(db_path, "run-cal-1")
    assert run_result.status == "complete"
    assert run_result.origin == "external_real"
    assert run_result.simulated is False

    before_rows = raw_report_rows(db_path, baseline_report_id)
    before_record = get_report_record(db_path, baseline_report_id)
    before_recompute = recompute_report(db_path, baseline_report_id)
    assert before_recompute.status == "matched"

    baseline_estimates_obj = baseline_estimates()
    baseline_snapshot = {
        name: value.model_dump(mode="json") for name, value in baseline_estimates_obj.items()
    }
    mapping = make_mapping()

    outcome = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-cal-1",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates_obj,
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
        created_at="2026-12-16T01:00:00Z",
        version_id="calver-1",
    )

    # --- decision, structured reasons, record content -------------------------
    assert outcome.status == "calibrated", outcome.reasons
    assert outcome.reasons == []
    assert outcome.run_id == "run-cal-1"
    assert outcome.trace_id == "trace-import-1"
    assert outcome.version.version_id == "calver-1"
    assert outcome.version.status == "calibrated"
    assert outcome.version.run_id == "run-cal-1"
    assert outcome.version.trace_id == "trace-import-1"
    assert outcome.version.baseline_report_id == baseline_report_id
    assert outcome.version.baseline_recommendation_id == baseline_record["recommendation_id"]
    assert outcome.version.applied_fields == [LATENCY_FIELD, QUALITY_FIELD]
    assert outcome.version.rejected_fields == []
    assert set(outcome.version.preserved_fields) == {CAPACITY_FIELD, UNKNOWN_FIELD}
    assert outcome.version.estimates[CAPACITY_FIELD] == baseline_estimates_obj[CAPACITY_FIELD]
    assert outcome.version.estimates[UNKNOWN_FIELD] == baseline_estimates_obj[UNKNOWN_FIELD]
    assert outcome.version.estimate_sources[CAPACITY_FIELD] == "baseline"
    assert outcome.version.estimate_sources[UNKNOWN_FIELD] == "baseline"

    latency_new = outcome.version.estimates[LATENCY_FIELD]
    assert latency_new.value_status.value == "known"
    assert latency_new.lower == pytest.approx(100.0)
    assert latency_new.upper == pytest.approx(100.0)
    assert latency_new.unit == "ms"
    quality_new = outcome.version.estimates[QUALITY_FIELD]
    assert quality_new.lower == pytest.approx(1.0)
    assert quality_new.upper == pytest.approx(1.0)
    assert quality_new.unit == "ratio"

    records = {record.estimate_field: record for record in outcome.records}
    assert set(records) == {LATENCY_FIELD, QUALITY_FIELD}
    latency_record = records[LATENCY_FIELD]
    assert latency_record.applied is True
    assert latency_record.rejection_reason is None
    assert latency_record.run_id == "run-cal-1"
    assert latency_record.trace_id == "trace-import-1"
    assert latency_record.origin is MeasurementOrigin.EXTERNAL_REAL
    assert latency_record.mapping_id == "map-1"
    assert latency_record.mapping_version == "1.0.0"
    assert latency_record.previous_estimate == baseline_estimates_obj[LATENCY_FIELD]
    assert latency_record.measured.value == pytest.approx(100.0)
    assert latency_record.measured.unit == "ms"
    assert latency_record.new_estimate.lower == pytest.approx(100.0)
    assert latency_record.new_estimate.upper == pytest.approx(100.0)
    assert latency_record.new_estimate.currency is None
    assert latency_record.applied_at is not None
    assert [check.condition_id for check in latency_record.condition_checks] == ["cond-hardware"]
    assert latency_record.condition_checks[0].satisfied is True
    assert latency_record.condition_checks[0].observed == "hw-1"
    assert any("mapping entry entry-latency" in note for note in latency_record.notes)
    assert outcome.version.replacement_reasons[LATENCY_FIELD] == APPLIED_REPLACEMENT_REASON
    assert outcome.version.estimate_sources[LATENCY_FIELD].startswith("calibration:")
    assert outcome.ledger.trace_id == "trace-import-1"
    assert outcome.ledger.ledger_id == outcome.version.ledger_id
    assert [r.calibration_id for r in outcome.ledger.records] == [
        r.calibration_id for r in outcome.records
    ]

    # --- new recommendation / report / fixed recompute -----------------------
    recalc = outcome.recalculation
    assert recalc is not None
    assert recalc.run_id == "run-cal-1"
    assert recalc.trace_id == "trace-import-1"
    assert recalc.baseline_report_id == baseline_report_id
    assert recalc.new_report_id == outcome.version.new_report_id
    assert recalc.new_report_id != baseline_report_id
    assert recalc.new_recommendation_id == outcome.version.new_recommendation_id
    assert recalc.new_recommendation_id != baseline_record["recommendation_id"]
    assert recalc.recompute_status == "matched"
    assert recalc.recompute_differences == 0
    assert recalc.calibrated_dimensions == [
        "lightweight_api:latency",
        "lightweight_api:quality",
    ]
    assert recalc.phases_rerun == [
        "resource_and_load_validation",
        "cost_estimation",
        "soft_scoring",
        "three_tier_selection",
        "report_generation",
        "fixed_recompute",
    ]
    assert recalc.tier_statuses == {
        "economic": "not_generated",
        "balanced": "generated",
        "high_quality": "generated",
    }
    assert recalc.tier_templates == {
        "economic": None,
        "balanced": "lightweight_api",
        "high_quality": "hybrid",
    }
    assert recalc.calibration_ids == [r.calibration_id for r in outcome.records]
    assert any(entry["architecture_id"] == "lightweight_api" and entry["dimension"] == "latency" for entry in recalc.score_evidence_entries)

    new_record = get_report_record(db_path, recalc.new_report_id)
    assert new_record is not None
    assert new_record["trace_id"] == profile.trace_id
    assert new_record["recommendation_id"] == recalc.new_recommendation_id
    assert new_record["report_digest"] == recalc.recompute_report_digest
    new_report = new_record["report"]
    assert new_report["tiers"][1]["solution"]["architecture_template_id"] == "lightweight_api"
    assert new_report["cost_summary"] is not None
    assert new_report["cost_summary"]["currency"] is not None or new_report["cost_summary"].get("status") in ("not_configured", "unknown")

    # score evidence carries run/trace/calibration sources
    evidence = evidence_for(recalc.new_report_id, db_path)
    latency_evidence = evidence[("lightweight_api", "latency")]
    assert latency_evidence.score == pytest.approx(1.0)
    assert "run:run-cal-1" in latency_evidence.sources
    assert "trace:trace-import-1" in latency_evidence.sources
    assert any(source.startswith("calibration:cal-") for source in latency_evidence.sources)
    assert any(source == f"baseline_report:{baseline_report_id}" for source in latency_evidence.sources)
    assert "run-cal-1" in latency_evidence.basis and "trace-import-1" in latency_evidence.basis
    assert latency_evidence.confidence.value == "high"
    quality_evidence = evidence[("lightweight_api", "quality")]
    assert quality_evidence.score == pytest.approx(0.5)
    assert "run:run-cal-1" in quality_evidence.sources

    # fixed recomputation of the new report matches its stored result
    new_recompute = recompute_report(db_path, recalc.new_report_id)
    assert new_recompute.status == "matched"
    assert list(new_recompute.differences) == []
    assert new_recompute.report_digest == recalc.recompute_report_digest

    # --- old recommendation/report bytes, id and digest unchanged -------------
    after_rows = raw_report_rows(db_path, baseline_report_id)
    assert after_rows == before_rows
    after_record = get_report_record(db_path, baseline_report_id)
    assert after_record["report_digest"] == before_record["report_digest"]
    assert after_record["recommendation_id"] == baseline_record["recommendation_id"]
    assert after_record["report"] == before_record["report"]
    old_recompute = recompute_report(db_path, baseline_report_id)
    assert old_recompute.status == "matched"
    assert old_recompute.report_digest == before_recompute.report_digest

    # --- baseline estimate object passed in is not mutated ---------------------
    assert {
        name: value.model_dump(mode="json") for name, value in baseline_estimates_obj.items()
    } == baseline_snapshot

    # --- calibration version is persisted, readable and append-only -----------
    persisted = get_calibration_version(db_path, "calver-1")
    assert persisted.version == outcome.version
    assert persisted.ledger == outcome.ledger
    assert persisted.recalculation == outcome.recalculation
    assert persisted.status == "calibrated"
    assert [v["version_id"] for v in list_calibration_versions(db_path)] == ["calver-1"]
    assert [v["version_id"] for v in list_calibration_versions(db_path, baseline_report_id=baseline_report_id)] == ["calver-1"]
    assert get_latest_calibration_version(db_path).version.version_id == "calver-1"
    assert get_latest_calibration_version(db_path, baseline_report_id=baseline_report_id).version.version_id == "calver-1"

    with pytest.raises(CalibrationError) as excinfo:
        apply_calibration(
            db_path,
            mapping=mapping,
            protocol=protocol,
            run_id="run-cal-1",
            baseline_report_id=baseline_report_id,
            baseline_estimates=baseline_estimates_obj,
            eval_set=eval_set,
            target_template_id="lightweight_api",
            version_id="calver-1",
        )
    assert excinfo.value.code == "calibration_version_exists"

    with sqlite3.connect(db_path) as connection:
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute(
                "UPDATE benchmark_calibration_versions SET status = 'tampered' WHERE version_id = 'calver-1'"
            )
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute(
                "DELETE FROM benchmark_calibration_versions WHERE version_id = 'calver-1'"
            )


def test_second_calibration_version_keeps_first_version_and_report_intact(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    import_run(db_path, "run-cal-1", protocol=protocol, eval_set=eval_set)
    first = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=protocol,
        run_id="run-cal-1",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
        version_id="calver-1",
        created_at="2026-12-16T01:00:00Z",
    )
    first_report_rows = raw_report_rows(db_path, first.recalculation.new_report_id)
    first_version = get_calibration_version(db_path, "calver-1")

    # A newer qualified real run under the same conditions (finished later).
    import_run(
        db_path,
        "run-cal-2",
        protocol=protocol,
        eval_set=eval_set,
        document=external_document(
            import_id="import-2",
            trace_id="trace-import-2",
            started_at="2026-02-01T00:00:00Z",
            finished_at="2026-02-01T00:01:00Z",
            observations=[external_observation(full_answer_latency=120.0, first_token_latency=30.0)],
        ),
    )
    second = apply_calibration(
        db_path,
        mapping=make_mapping(mapping_version="1.0.1"),
        protocol=protocol,
        run_id="run-cal-2",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
        version_id="calver-2",
        created_at="2026-12-16T02:00:00Z",
    )
    assert second.status == "calibrated", second.reasons
    assert second.version.estimates[LATENCY_FIELD].lower == pytest.approx(120.0)
    assert second.recalculation.new_report_id != first.recalculation.new_report_id
    assert second.recalculation.new_recommendation_id != first.recalculation.new_recommendation_id
    assert second.recalculation.trace_id == "trace-import-2"

    # first version and first new report remain byte-identical
    assert get_calibration_version(db_path, "calver-1") == first_version
    assert raw_report_rows(db_path, first.recalculation.new_report_id) == first_report_rows
    assert [v["version_id"] for v in list_calibration_versions(db_path)] == ["calver-2", "calver-1"]
    assert get_latest_calibration_version(db_path).version.version_id == "calver-2"
    # both new reports recompute and stay traceable to their own runs
    for outcome in (first, second):
        comparison = recompute_report(db_path, outcome.recalculation.new_report_id)
        assert comparison.status == "matched"
        evidence = evidence_for(outcome.recalculation.new_report_id, db_path)
        latency_evidence = evidence[("lightweight_api", "latency")]
        assert f"run:{outcome.run_id}" in latency_evidence.sources


def test_stale_run_is_rejected_after_newer_qualified_run(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    import_run(
        db_path,
        "run-old",
        protocol=protocol,
        eval_set=eval_set,
        document=external_document(
            import_id="import-old",
            trace_id="trace-import-old",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:01:00Z",
        ),
    )
    import_run(
        db_path,
        "run-new",
        protocol=protocol,
        eval_set=eval_set,
        document=external_document(
            import_id="import-new",
            trace_id="trace-import-new",
            started_at="2026-02-01T00:00:00Z",
            finished_at="2026-02-01T00:01:00Z",
        ),
    )
    outcome = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=protocol,
        run_id="run-old",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.recalculation is None
    assert outcome.version.new_report_id is None
    assert outcome.version.estimates == baseline_estimates()
    codes = {reason.code for reason in outcome.reasons}
    assert codes == {"newer_qualified_run_exists"}
    assert outcome.reasons[0].category == "staleness"
    assert outcome.reasons[0].detail["newer_run_ids"] == ["run-new"]
    assert all(not record.applied for record in outcome.records)
    assert all(record.rejection_reason == "stale_run" for record in outcome.records)

    # require_finished_after also rejects an older finished run
    outcome2 = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=protocol,
        run_id="run-old",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        require_finished_after="2026-01-15T00:00:00Z",
    )
    assert outcome2.status == "needs_new_test"
    codes2 = {reason.code for reason in outcome2.reasons}
    assert "run_older_than_required" in codes2
    assert outcome2.version.estimates == baseline_estimates()


# ---------------------------------------------------------------------------
# Comparability / condition mismatches -> structured needs_new_test
# ---------------------------------------------------------------------------
def test_condition_mismatch_refuses_calibration_and_keeps_estimates(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    baseline_record = baseline["baseline_record"]
    before_rows = raw_report_rows(db_path, baseline_report_id)

    # Measured under concurrency=4, current estimate conditions use concurrency=1.
    measured_protocol = make_protocol(concurrency=4)
    current_protocol = make_protocol(concurrency=1)
    eval_set = make_eval_set()
    import_run(db_path, "run-cond", protocol=measured_protocol, eval_set=eval_set)

    outcome = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=current_protocol,
        run_id="run-cond",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.recalculation is None
    assert outcome.version.new_report_id is None
    assert outcome.version.new_recommendation_id is None
    assert outcome.version.estimates == baseline_estimates()
    assert outcome.version.applied_fields == []
    codes = {reason.code for reason in outcome.reasons}
    assert codes == {"protocol_content_mismatch"}
    reason = outcome.reasons[0]
    assert reason.category == "comparability"
    assert reason.detail["changed_fields"], "changed protocol fields must be shown"
    assert any("load.concurrency" in item or "concurrency" in item for item in reason.detail["changed_fields"])
    assert all(not record.applied for record in outcome.records)
    assert all(record.rejection_reason == "unmet_comparability" for record in outcome.records)
    assert all(record.new_estimate is None for record in outcome.records)
    # failure must never turn an estimate into zero
    assert outcome.version.estimates[LATENCY_FIELD].lower == pytest.approx(180.0)
    assert outcome.version.estimates[LATENCY_FIELD].upper == pytest.approx(240.0)

    # old report bytes untouched; no new report row was written
    assert raw_report_rows(db_path, baseline_report_id) == before_rows
    with sqlite3.connect(db_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
    assert count == 1
    assert get_report_record(db_path, baseline_report_id)["recommendation_id"] == baseline_record["recommendation_id"]

    persisted = get_calibration_version(db_path, outcome.version.version_id)
    assert persisted.status == "needs_new_test"
    assert persisted.version.estimates == baseline_estimates()


def test_required_mapping_condition_unmet_rejects_only_that_field(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    import_run(db_path, "run-cond2", protocol=protocol, eval_set=eval_set)
    mapping = make_mapping(
        entries=[
            {
                "entry_id": "entry-latency",
                "benchmark_metric": "full_answer_latency",
                "aggregate_statistic": "p95",
                "estimate_field": LATENCY_FIELD,
                "estimate_domain": "latency",
                "source_unit": "ms",
                "estimate_unit": "ms",
                "accepted_origins": ["external_real"],
                "required_conditions": [
                    {
                        "condition_id": "cond-hardware",
                        "protocol_field_path": "environment.hardware[0].hardware_id",
                        "expected": "hw-other-class",
                        "description": "different measured server class",
                    }
                ],
            },
            {
                "entry_id": "entry-quality",
                "benchmark_metric": "recall_at_k",
                "aggregate_statistic": "value",
                "estimate_field": QUALITY_FIELD,
                "estimate_domain": "quality",
                "source_unit": "ratio",
                "estimate_unit": "ratio",
                "accepted_origins": ["external_real"],
                "required_conditions": [],
            },
        ]
    )
    outcome = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-cond2",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={"quality": 2.0},
    )
    assert outcome.status == "calibrated"  # one field applied, one rejected
    assert outcome.version.applied_fields == [QUALITY_FIELD]
    assert outcome.version.rejected_fields == [LATENCY_FIELD]
    assert outcome.version.estimates[LATENCY_FIELD] == baseline_estimates()[LATENCY_FIELD]
    assert outcome.version.estimates[QUALITY_FIELD].lower == pytest.approx(1.0)
    codes = {reason.code for reason in outcome.reasons}
    assert codes == {"required_condition_unmet"}
    reason = outcome.reasons[0]
    assert reason.estimate_field == LATENCY_FIELD
    assert reason.category == "comparability"
    assert reason.detail["unsatisfied_conditions"][0]["condition_id"] == "cond-hardware"
    assert reason.detail["unsatisfied_conditions"][0]["satisfied"] is False
    latency_record = next(r for r in outcome.records if r.estimate_field == LATENCY_FIELD)
    assert latency_record.applied is False
    assert latency_record.rejection_reason == "unmet_comparability"
    assert latency_record.condition_checks[0].satisfied is False
    assert outcome.recalculation is not None
    assert outcome.recalculation.tier_statuses["balanced"] == "generated"
    # only quality contributed evidence
    evidence = evidence_for(outcome.recalculation.new_report_id, db_path)
    assert ("lightweight_api", "quality") in evidence
    assert ("lightweight_api", "latency") not in evidence


def test_estimate_unit_mismatch_keeps_estimate(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    import_run(db_path, "run-unit", protocol=protocol, eval_set=eval_set)
    mapping = make_mapping(
        entries=[
            {
                "entry_id": "entry-latency",
                "benchmark_metric": "full_answer_latency",
                "aggregate_statistic": "p95",
                "estimate_field": LATENCY_FIELD,
                "estimate_domain": "latency",
                "source_unit": "s",
                "estimate_unit": "s",
                "accepted_origins": ["external_real"],
                "required_conditions": [],
            }
        ]
    )
    outcome = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-unit",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={"latency": 1.0},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.reasons[0].code == "estimate_unit_mismatch"
    assert outcome.reasons[0].detail["previous_unit"] == "ms"
    assert outcome.reasons[0].detail["mapping_estimate_unit"] == "s"
    assert outcome.version.estimates == baseline_estimates()
    assert outcome.recalculation is None


# ---------------------------------------------------------------------------
# simulated / partial / failed / invalid runs are never applied
# ---------------------------------------------------------------------------
def test_simulated_run_is_never_applied(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    result, _, _ = import_run(
        db_path,
        "run-sim",
        protocol=protocol,
        eval_set=eval_set,
        document=external_document(
            import_id="import-sim",
            origin="simulated",
            trace_id="trace-sim",
            observations=[external_observation(simulated=True)],
        ),
    )
    assert result.simulated is True
    assert result.origin == "simulated"

    outcome = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=protocol,
        run_id="run-sim",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.recalculation is None
    assert outcome.version.estimates == baseline_estimates()
    codes = {reason.code for reason in outcome.reasons}
    assert codes == {"simulated_origin"}
    assert outcome.reasons[0].category == "run_eligibility"
    assert all(record.origin is MeasurementOrigin.SIMULATED for record in outcome.records)
    assert all(not record.applied for record in outcome.records)
    assert all(record.rejection_reason == "simulated_origin" for record in outcome.records)
    with sqlite3.connect(db_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
    assert count == 1


def test_partial_run_is_rejected(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set(question_ids=("q-1", "q-2"))
    result, _, _ = import_run(
        db_path,
        "run-partial",
        protocol=protocol,
        eval_set=eval_set,
        document=external_document(
            import_id="import-partial",
            trace_id="trace-partial",
            observations=[external_observation("q-1")],
        ),
    )
    assert result.status == "partial"

    outcome = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=protocol,
        run_id="run-partial",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.recalculation is None
    assert outcome.version.estimates == baseline_estimates()
    codes = {reason.code for reason in outcome.reasons}
    assert codes == {"run_partial"}
    assert outcome.reasons[0].category == "run_eligibility"
    assert outcome.reasons[0].detail["status"] == "partial"
    assert all(record.rejection_reason == "failed_run" for record in outcome.records)
    assert outcome.version.new_report_id is None


def test_failed_verdict_run_is_rejected_and_never_zeroes_estimate(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol(threshold=0.5)
    eval_set = make_eval_set()
    result, _, _ = import_run(
        db_path,
        "run-fail",
        protocol=protocol,
        eval_set=eval_set,
        document=external_document(
            import_id="import-fail",
            trace_id="trace-fail",
            observations=[
                external_observation(
                    retrieved_document_ids=[],
                    retrieved_segment_ids=[],
                    citations=[],
                )
            ],
        ),
    )
    assert result.status == "complete"
    assert result.outcome == "fail"

    outcome = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=protocol,
        run_id="run-fail",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.recalculation is None
    assert outcome.version.estimates == baseline_estimates()
    estimated = outcome.version.estimates[LATENCY_FIELD]
    assert estimated.lower == pytest.approx(180.0)
    assert estimated.upper == pytest.approx(240.0)
    codes = {reason.code for reason in outcome.reasons}
    assert codes == {"verdict_not_pass"}
    assert outcome.reasons[0].category == "run_eligibility"
    assert outcome.reasons[0].detail["verdict_outcome"] == "fail"
    assert all(record.rejection_reason == "failed_run" for record in outcome.records)
    with sqlite3.connect(db_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
    assert count == 1


def test_invalid_verdict_run_is_rejected(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    result, _, _ = import_run(
        db_path,
        "run-invalid",
        protocol=protocol,
        eval_set=eval_set,
        document=external_document(
            import_id="import-invalid",
            trace_id="trace-invalid",
            observations=[
                external_observation(
                    outcome="invalid",
                    answer_text=None,
                    retrieved_document_ids=[],
                    retrieved_segment_ids=[],
                    citations=[],
                    retrieval_status="not_applicable",
                    invalid_rule_code="invalid_sample",
                    invalid_failure_category="invalid_response",
                    invalid_reason="malformed sample",
                )
            ],
        ),
    )
    assert result.status == "complete"
    assert result.outcome == "invalid"

    outcome = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=protocol,
        run_id="run-invalid",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.recalculation is None
    assert outcome.version.estimates == baseline_estimates()
    codes = {reason.code for reason in outcome.reasons}
    assert codes == {"verdict_not_pass"}
    assert outcome.reasons[0].detail["verdict_outcome"] == "invalid"
    assert outcome.version.new_report_id is None


# ---------------------------------------------------------------------------
# Only mapped fields change; unknown/unmapped estimates are preserved
# ---------------------------------------------------------------------------
def test_unmapped_and_missing_fields_are_not_overwritten_or_invented(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    import_run(db_path, "run-unknown", protocol=protocol, eval_set=eval_set)
    missing_field = "candidate.lightweight_api.never_estimated_field"
    mapping = make_mapping(
        entries=[
            {
                "entry_id": "entry-latency",
                "benchmark_metric": "full_answer_latency",
                "aggregate_statistic": "p95",
                "estimate_field": LATENCY_FIELD,
                "estimate_domain": "latency",
                "source_unit": "ms",
                "estimate_unit": "ms",
                "accepted_origins": ["external_real"],
                "required_conditions": [],
            },
            {
                "entry_id": "entry-missing",
                "benchmark_metric": "first_token_latency",
                "aggregate_statistic": "p95",
                "estimate_field": missing_field,
                "estimate_domain": "latency",
                "source_unit": "ms",
                "estimate_unit": "ms",
                "accepted_origins": ["external_real"],
                "required_conditions": [],
            },
        ]
    )
    outcome = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-unknown",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={"latency": 100.0},
    )
    assert outcome.status == "calibrated"
    assert outcome.version.applied_fields == [LATENCY_FIELD]
    assert outcome.version.rejected_fields == [missing_field]
    assert missing_field not in outcome.version.estimates
    assert outcome.version.estimates[CAPACITY_FIELD] == baseline_estimates()[CAPACITY_FIELD]
    assert outcome.version.estimates[UNKNOWN_FIELD].value_status.value == "unknown"
    assert outcome.version.estimates[UNKNOWN_FIELD].lower is None
    assert outcome.version.estimates[QUALITY_FIELD] == baseline_estimates()[QUALITY_FIELD]
    assert outcome.version.estimate_sources[QUALITY_FIELD] == "baseline"
    assert outcome.version.replacement_reasons[missing_field] == "estimate_field_not_estimated"
    missing_reason = next(r for r in outcome.reasons if r.estimate_field == missing_field)
    assert missing_reason.code == "estimate_field_not_estimated"
    assert missing_reason.category == "mapping"
    assert missing_reason.detail["baseline_fields"] == sorted(baseline_estimates())
    assert missing_reason.entry_id == "entry-missing"
    missing_record = next(r for r in outcome.records if r.estimate_field == missing_field)
    assert missing_record.applied is False
    assert missing_record.rejection_reason == "other"
    assert missing_record.new_estimate is None
    assert missing_record.measured.value_status.value == "unknown"
    # only the mapped field changed; quality is not mapped so no quality evidence
    assert outcome.version.estimates[LATENCY_FIELD].lower == pytest.approx(100.0)
    evidence = evidence_for(outcome.recalculation.new_report_id, db_path)
    assert ("lightweight_api", "latency") in evidence
    assert ("lightweight_api", "quality") not in evidence
    assert outcome.recalculation.score_evidence_entries[0]["estimate_fields"] == [LATENCY_FIELD]


def test_all_fields_rejected_returns_needs_new_test_without_new_report(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    import_run(db_path, "run-only-missing", protocol=protocol, eval_set=eval_set)
    mapping = make_mapping(
        entries=[
            {
                "entry_id": "entry-missing",
                "benchmark_metric": "first_token_latency",
                "aggregate_statistic": "p95",
                "estimate_field": "candidate.unestimated.field",
                "estimate_domain": "latency",
                "source_unit": "ms",
                "estimate_unit": "ms",
                "accepted_origins": ["external_real"],
                "required_conditions": [],
            }
        ]
    )
    outcome = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-only-missing",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
    )
    assert outcome.status == "needs_new_test"
    assert outcome.version.estimates == baseline_estimates()
    assert outcome.recalculation is None
    assert outcome.version.new_report_id is None
    assert outcome.version.new_recommendation_id is None
    assert outcome.version.ledger_id == outcome.ledger.ledger_id
    assert outcome.reasons[0].code == "estimate_field_not_estimated"
    assert "new test required" in " ".join(outcome.version.notes)


# ---------------------------------------------------------------------------
# Cost/scoring standard-case invariants + structural errors
# ---------------------------------------------------------------------------
def test_cost_and_scoring_standard_case_still_matches_after_calibration(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    baseline_record = baseline["baseline_record"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    import_run(db_path, "run-cost", protocol=protocol, eval_set=eval_set)
    # cost entry: measured cost_per_successful_task = 0.4 CNY (100*2/1000 + 50*4/1000)
    cost_field = "candidate.lightweight_api.cost_per_successful_task"
    cost_baseline = EstimateValue(
        value_status="known",
        lower=0.6,
        upper=0.9,
        unit="major_currency_per_task",
        currency={"code": "CNY"},
    )
    estimates = {
        **baseline_estimates(),
        cost_field: cost_baseline,
    }
    mapping = make_mapping(
        entries=[
            {
                "entry_id": "entry-cost",
                "benchmark_metric": "cost_per_successful_task",
                "aggregate_statistic": "value",
                "estimate_field": cost_field,
                "estimate_domain": "cost",
                "source_unit": "major_currency_per_task",
                "estimate_unit": "major_currency_per_task",
                "accepted_origins": ["external_real"],
                "required_conditions": [],
            },
            {
                "entry_id": "entry-quality",
                "benchmark_metric": "recall_at_k",
                "aggregate_statistic": "value",
                "estimate_field": QUALITY_FIELD,
                "estimate_domain": "quality",
                "source_unit": "ratio",
                "estimate_unit": "ratio",
                "accepted_origins": ["external_real"],
                "required_conditions": [],
            },
        ]
    )
    outcome = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-cost",
        baseline_report_id=baseline_report_id,
        baseline_estimates=estimates,
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={cost_field: 0.4, "quality": 2.0},
    )
    assert outcome.status == "calibrated", outcome.reasons
    assert outcome.version.estimates[cost_field].lower == pytest.approx(0.4)
    assert outcome.version.estimates[cost_field].currency == cost_baseline.currency
    assert outcome.version.estimates[cost_field].upper == pytest.approx(0.4)

    new_record = get_report_record(db_path, outcome.recalculation.new_report_id)
    new_report = new_record["report"]
    cost_summary = new_report["cost_summary"]
    assert cost_summary["status"] in ("estimated", "known", "partial", "configured")
    assert cost_summary["currency"]["code"] == baseline_record["report"]["cost_summary"]["currency"]["code"]
    # cost is computed by the fixed engine against the pinned snapshot and recomputes exactly
    assert recompute_report(db_path, new_record["report_id"]).status == "matched"
    assert outcome.recalculation.recompute_differences == 0
    assert outcome.recalculation.cost_status == cost_summary["status"]
    # calibrated cost/quality soft evidence is present and traceable
    evidence = evidence_for(new_record["report_id"], db_path)
    cost_evidence = evidence[("lightweight_api", "cost")]
    assert cost_evidence.score == pytest.approx(1.0)
    assert "run:run-cost" in cost_evidence.sources
    assert "trace:trace-import-1" in cost_evidence.sources
    assert new_report["soft_scores"] is not None
    # baseline standard case still recomputes unchanged
    assert recompute_report(db_path, baseline_report_id).status == "matched"


def test_cost_currency_mismatch_keeps_estimate(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    import_run(db_path, "run-currency", protocol=protocol, eval_set=eval_set)
    cost_field = "candidate.lightweight_api.cost_per_successful_task"
    estimates = {
        **baseline_estimates(),
        cost_field: EstimateValue(
            value_status="known",
            lower=0.6,
            upper=0.9,
            unit="major_currency_per_task",
            currency={"code": "USD"},
        ),
    }
    mapping = make_mapping(
        entries=[
            {
                "entry_id": "entry-cost",
                "benchmark_metric": "cost_per_successful_task",
                "aggregate_statistic": "value",
                "estimate_field": cost_field,
                "estimate_domain": "cost",
                "source_unit": "major_currency_per_task",
                "estimate_unit": "major_currency_per_task",
                "accepted_origins": ["external_real"],
                "required_conditions": [],
            }
        ]
    )
    outcome = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-currency",
        baseline_report_id=baseline_report_id,
        baseline_estimates=estimates,
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={cost_field: 0.4},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.reasons[0].code == "cost_currency_mismatch"
    assert outcome.reasons[0].category == "comparability"
    assert outcome.version.estimates[cost_field] == estimates[cost_field]
    assert outcome.version.applied_fields == []


def test_structural_errors_fail_closed(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    import_run(db_path, "run-struct", protocol=protocol, eval_set=eval_set)
    mapping = make_mapping()

    common = dict(
        mapping=mapping,
        protocol=protocol,
        run_id="run-struct",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
    )

    with pytest.raises(CalibrationError) as excinfo:
        apply_calibration(db_path, **{**common, "run_id": "run-missing"})
    assert excinfo.value.code == "run_not_found"

    with pytest.raises(CalibrationError) as excinfo:
        apply_calibration(db_path, **{**common, "baseline_report_id": "rep-missing"})
    assert excinfo.value.code == "baseline_report_not_found"

    with pytest.raises(CalibrationError) as excinfo:
        apply_calibration(db_path, **{**common, "target_template_id": "not_a_template"})
    assert excinfo.value.code == "unknown_target_template"

    with pytest.raises(CalibrationError) as excinfo:
        apply_calibration(db_path, **{**common, "version_id": "bad version id!"})
    assert excinfo.value.code == "invalid_version_id"

    with pytest.raises(CalibrationError) as excinfo:
        apply_calibration(db_path, **{**common, "score_targets": {LATENCY_FIELD: -1}})
    assert excinfo.value.code == "invalid_score_target"

    with pytest.raises(CalibrationError) as excinfo:
        apply_calibration(db_path, **{**common, "mapping": {"mapping_id": "map-1"}})
    assert excinfo.value.code == "invalid_mapping"

    with pytest.raises(CalibrationError) as excinfo:
        apply_calibration(db_path, **{**common, "protocol": {"protocol_id": "proto-1"}})
    assert excinfo.value.code == "invalid_protocol"

    # nothing was persisted by the rejected calls
    assert list_calibration_versions(db_path) == []
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1
    # baseline report still intact
    assert recompute_report(db_path, baseline_report_id).status == "matched"


def test_protocol_version_mismatch_rejected(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    measured = make_protocol()
    current = BenchmarkProtocol.model_validate(
        {**protocol_payload(), "protocol_version": "1.0.1"}
    )
    eval_set = make_eval_set()
    import_run(db_path, "run-ver", protocol=measured, eval_set=eval_set)
    outcome = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=current,
        run_id="run-ver",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.reasons[0].code == "protocol_version_mismatch"
    assert outcome.reasons[0].category == "comparability"
    assert outcome.reasons[0].detail["measured_protocol_version"] == "1.0.0"
    assert outcome.reasons[0].detail["current_protocol_version"] == "1.0.1"
    assert outcome.version.estimates == baseline_estimates()
    assert outcome.recalculation is None


def test_eval_set_mismatch_rejected(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    protocol = make_protocol()
    measured_eval = make_eval_set()
    current_eval = make_eval_set(question_ids=("q-1", "q-2"))
    import_run(db_path, "run-eval", protocol=protocol, eval_set=measured_eval)
    outcome = apply_calibration(
        db_path,
        mapping=make_mapping(),
        protocol=protocol,
        run_id="run-eval",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=current_eval,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
    )
    assert outcome.status == "needs_new_test"
    assert outcome.reasons[0].code == "eval_set_mismatch"
    assert outcome.reasons[0].category == "comparability"
    assert outcome.version.estimates == baseline_estimates()
    assert outcome.recalculation is None
