"""Independent Stage-7 acceptance checks (QA).

These tests are hand-computed and deliberately independent of the unit tests
shipped with each service module.  They pin the user-visible contract:

* hand-calculated Recall@K / Hit Rate@K / MRR;
* hand-calculated P50 / P95 / throughput / success rate / unit cost;
* first-token latency is never substituted for full-answer latency;
* timeout / failure / empty retrieval / partial runs stay visible;
* denominators keep failed requests (dropping them changes the numbers);
* simulated / partial / invalid / failed runs are refused by calibration and
  never turn an estimate into zero;
* protocol / model / hardware mismatches forbid comparison;
* old reports and recommendations are immutable;
* stored raw observations deterministically re-aggregate to the same digest;
* a qualified real measurement produces a new recommendation, a new report and
  a matched fixed recomputation;
* default paths touch no network and error output is redacted.
"""

from __future__ import annotations

import copy
import socket
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.db.init_db import init_db
from app.schemas.benchmark import (
    BenchmarkProtocol,
    EvalSet,
    EstimateValue,
    MetricToEstimateMapping,
)
from app.schemas.common import ValueStatus
from app.services.benchmark_adapters import (
    AdapterBoundaryError,
    SimulatedAdapter,
    SimulatedBehavior,
    redact_sensitive_text,
)
from app.services.benchmark_calibration import apply_calibration
from app.services.benchmark_metrics import (
    PriceSnapshot,
    RequestMetricsRecord,
    aggregate_benchmark,
    check_comparability,
)
from app.services.benchmark_runner import (
    ExecutionLimits,
    import_external_benchmark_run,
    run_benchmark,
)
from app.services.benchmark_store import get_aggregate, get_observations
from app.services.case_loader import load_case_bundle
from app.services.catalog_loader import build_catalog_snapshot
from app.services.profile_store import save_company_profile
from app.services.recompute import recompute_report
from app.services.report_store import generate_and_save_report, get_report_record

ROOT = Path(__file__).resolve().parents[2]
TEST_CATALOG_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
SNAPSHOT_AT = "2026-12-16T00:00:00Z"
LATENCY_FIELD = "candidate.lightweight_api.full_answer_latency_p95"
QUALITY_FIELD = "candidate.lightweight_api.recall_at_k"
CAPACITY_FIELD = "candidate.lightweight_api.storage_capacity_gb"
UNKNOWN_FIELD = "candidate.hybrid.unknown_estimate"


# ---------------------------------------------------------------------------
# Builders (self-contained copies of the strict-schema shapes)
# ---------------------------------------------------------------------------
def protocol_payload(
    *,
    threshold: float = 0.0,
    pass_metric: str = "recall_at_k@2",
    hardware_id: str = "hw-1",
    model_id: str = "model-a",
    protocol_version: str = "1.0.0",
) -> dict:
    return {
        "protocol_id": "proto-qa",
        "protocol_version": protocol_version,
        "title": "Stage 7 QA protocol",
        "objective": "Independent acceptance checks for stage 7.",
        "scope_in": ["internal docs QA"],
        "scope_out": ["multi-tenant scale"],
        "candidates": [
            {
                "candidate_id": "cand-1",
                "display_name": "Candidate cand-1",
                "measurement_scope": "end_to_end",
                "generation_model": {"model_id": model_id, "provider": "test-provider"},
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
                    "hardware_id": hardware_id,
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
            "concurrency": 1,
            "request_count": 10,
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
                {
                    "metric_name": "recall_at_k",
                    "k": 2,
                    "definition": "share of expected documents found in top 2",
                },
                {
                    "metric_name": "hit_rate_at_k",
                    "k": 2,
                    "definition": "at least one expected document in top 2",
                },
                {
                    "metric_name": "mrr",
                    "definition": "reciprocal rank of the first relevant document",
                },
            ],
            "answer_metrics": [
                {
                    "metric_name": "key_point_coverage",
                    "definition": "share of required key points covered by the answer",
                    "scoring_method_id": "sm-1",
                }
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
                "description": "deterministic checks",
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
            "repeats": 1,
            "repeat_aggregation": "mean",
            "percentile_method": "linear_interpolation",
            "confidence_interval": "none",
        },
    }


def make_protocol(**kwargs) -> BenchmarkProtocol:
    return BenchmarkProtocol.model_validate(protocol_payload(**kwargs))


def question_payload(
    question_id: str = "q-1", expected_documents: tuple[str, ...] = ("doc-1",)
) -> dict:
    return {
        "question_id": question_id,
        "question_version": "1.0.0",
        "question_text": f"What is the refund window ({question_id})?",
        "question_type": "factoid",
        "expected_document_ids": list(expected_documents),
        "reference_answer": "Refunds are accepted within 30 days.",
        "answer_key_points": [
            {"key_point_id": "kp-1", "text": "30 days", "required": True}
        ],
        "synonyms": ["refund period"],
        "scoring_rules": [],
        "flags": {},
        "source": {"source_type": "sme", "source_reference": "SME interview"},
        "desensitization_status": "not_applicable",
        "ground_truth_origin": "domain_expert",
        "tags": ["refund"],
    }


def make_eval_set(
    *,
    questions: tuple[tuple[str, tuple[str, ...]], ...] = (("q-1", ("doc-1",)),),
) -> EvalSet:
    return EvalSet.model_validate(
        {
            "eval_set_id": "eval-1",
            "eval_set_version": "1.0.0",
            "title": "Stage 7 QA eval set",
            "source": {"source_type": "internal_docs", "source_name": "Internal docs"},
            "desensitization": {"status": "not_applicable"},
            "domain_tags": ["support"],
            "languages": ["zh-CN"],
            "representativeness": {
                "value_status": "known",
                "description": "Covers the main support topics.",
            },
            "ground_truth_policy": {
                "allowed_origins": ["human", "domain_expert", "model_assisted"]
            },
            "questions": [
                question_payload(qid, docs) for qid, docs in questions
            ],
        }
    )


def price_snapshot() -> PriceSnapshot:
    return PriceSnapshot.model_validate(
        {
            "snapshot_id": "price-qa",
            "currency": {"code": "CNY"},
            "price_unit": "per_1k_units",
            "prices": {"input_tokens": 2.0, "output_tokens": 4.0},
        }
    )


def rec(
    request_id: str,
    question_id: str = "q-1",
    *,
    outcome: str = "success",
    retrieval_status: str = "ok",
    retrieved: tuple[str, ...] = (),
    first: float | None = None,
    full: float | None = None,
    usage: dict[str, float] | None = None,
    answer_text: str | None = None,
    citations: tuple[str, ...] = (),
    error_type: str | None = None,
) -> RequestMetricsRecord:
    return RequestMetricsRecord(
        request_id=request_id,
        question_id=question_id,
        outcome=outcome,
        error_type=error_type,
        retrieval_status=retrieval_status,
        retrieved_document_ids=retrieved,
        citations=citations,
        first_token_ms=first,
        full_answer_ms=full,
        answer_text=answer_text,
        usage=usage,
    )


def retrieval_value(result, name: str, k: int | None = None) -> float:
    for item in result.aggregate_metrics.retrieval_metrics:
        if item.metric_name == name and item.k == k:
            assert item.value.value is not None, f"metric {name}@{k} is unknown"
            return float(item.value.value)
    raise AssertionError(f"metric {name}@{k} not reported")


# ---------------------------------------------------------------------------
# Hand-calculated retrieval metrics
# ---------------------------------------------------------------------------
def test_hand_calculated_recall_hit_rate_and_mrr():
    protocol = make_protocol()
    eval_set = make_eval_set(
        questions=(
            ("q-1", ("doc-1", "doc-2")),
            ("q-2", ("doc-2",)),
            ("q-3", ("doc-3",)),
        )
    )
    records = [
        # q-1: top-2 = [doc-1, doc-x] -> recall 1/2, hit 1, reciprocal rank 1
        rec("r-1", "q-1", retrieved=("doc-1", "doc-x")),
        # q-2: top-2 = [doc-x, doc-2] -> recall 1, hit 1, reciprocal rank 1/2
        rec("r-2", "q-2", retrieved=("doc-x", "doc-2", "doc-y")),
        # q-3: top-2 = [doc-x, doc-y], doc-3 at rank 3 -> recall 0, hit 0, rr 1/3
        rec("r-3", "q-3", retrieved=("doc-x", "doc-y", "doc-3")),
    ]
    result = aggregate_benchmark(records, protocol, eval_set=eval_set)

    # recall@2 = (0.5 + 1.0 + 0.0) / 3 = 0.5
    assert retrieval_value(result, "recall_at_k", 2) == pytest.approx(0.5)
    # hit_rate@2 = (1 + 1 + 0) / 3 = 2/3
    assert retrieval_value(result, "hit_rate_at_k", 2) == pytest.approx(2.0 / 3.0)
    # MRR = (1 + 1/2 + 1/3) / 3 = 11/18
    assert retrieval_value(result, "mrr") == pytest.approx(11.0 / 18.0)
    assert result.retrieval_counts.quality_sample_count == 3


def test_empty_and_failed_retrieval_stay_in_the_denominator():
    protocol = make_protocol()
    eval_set = make_eval_set()
    records = [
        rec("r-1", retrieved=("doc-1",)),
        rec("r-2", outcome="success", retrieval_status="empty"),
        rec("r-3", outcome="timeout", retrieval_status="timeout", error_type="timeout"),
        rec("r-4", outcome="failure", retrieval_status="error", error_type="upstream"),
    ]
    result = aggregate_benchmark(records, protocol, eval_set=eval_set)

    # Only the first request hit; the empty/timeout/error requests score zero
    # and are kept in the denominator: 1/4.
    assert retrieval_value(result, "recall_at_k", 2) == pytest.approx(0.25)
    assert retrieval_value(result, "hit_rate_at_k", 2) == pytest.approx(0.25)
    assert retrieval_value(result, "mrr") == pytest.approx(0.25)
    assert result.retrieval_counts.quality_sample_count == 4
    assert result.retrieval_counts.empty_result_count == 1
    assert result.retrieval_counts.timeout_count == 1
    assert result.retrieval_counts.error_count == 1
    counts = result.aggregate_metrics.sample_counts
    assert (counts.total_requests, counts.valid_requests) == (4, 4)
    assert (counts.successful_requests, counts.failed_requests, counts.timeout_requests) == (
        2,
        1,
        1,
    )


# ---------------------------------------------------------------------------
# Hand-calculated latency / throughput / success rate
# ---------------------------------------------------------------------------
def test_hand_calculated_latency_throughput_and_rates():
    protocol = make_protocol()
    eval_set = make_eval_set()
    records = [
        rec(
            "r-1",
            retrieved=("doc-1",),
            first=10.0,
            full=100.0,
            answer_text="Refunds are accepted within 30 days.",
            citations=("doc-1",),
            usage={"input_tokens": 100.0, "output_tokens": 50.0},
        ),
        rec(
            "r-2",
            retrieved=("doc-1",),
            first=30.0,
            full=300.0,
            answer_text="Refunds are accepted within 30 days.",
            citations=("doc-1",),
            usage={"input_tokens": 100.0, "output_tokens": 50.0},
        ),
        rec("r-3", outcome="timeout", retrieval_status="timeout", error_type="timeout"),
        rec("r-4", outcome="failure", retrieval_status="ok", retrieved=("doc-1",), error_type="upstream"),
    ]
    result = aggregate_benchmark(
        records,
        protocol,
        eval_set=eval_set,
        price_snapshot=price_snapshot(),
        measurement_duration_seconds=10.0,
    )
    aggregates = result.aggregate_metrics

    # first token samples [10, 30]: P50 = 20, P95 = 10 + 0.95 * 20 = 29
    assert aggregates.first_token_latency.p50.value == pytest.approx(20.0)
    assert aggregates.first_token_latency.p95.value == pytest.approx(29.0)
    assert aggregates.first_token_latency.sample_count == 2
    # full answer samples [100, 300]: P50 = 200, P95 = 100 + 0.95 * 200 = 290
    assert aggregates.full_answer_latency.p50.value == pytest.approx(200.0)
    assert aggregates.full_answer_latency.p95.value == pytest.approx(290.0)
    assert aggregates.full_answer_latency.sample_count == 2
    # first-token latency is never reported as the full-answer latency
    assert aggregates.full_answer_latency.p50.value != aggregates.first_token_latency.p50.value
    # timeout/failure rows carry no latency and are not zero-filled
    assert result.latency_missing_counts["first_token"] == 2
    assert result.latency_missing_counts["full_answer"] == 2

    # throughput = all recorded requests / duration = 4 / 10 = 0.4 req/s
    assert aggregates.throughput.value == pytest.approx(0.4)
    # success rate = 2 successful / 4 valid = 0.5
    assert aggregates.success_rate.value == pytest.approx(0.5)
    assert aggregates.failure_rate.value == pytest.approx(0.25)
    assert result.timeout_rate.value == pytest.approx(0.25)
    assert aggregates.invalid_ratio.value == pytest.approx(0.0)

    # Two requests have no usage -> total cost is unknown, never zero.
    cost = aggregates.cost_per_successful_task
    assert cost.value_status is ValueStatus.UNKNOWN
    assert cost.value is None
    assert result.cost.status == "unknown"
    assert result.cost.unknown_cost_request_count == 2


def test_hand_calculated_unit_cost_and_denominators():
    protocol = make_protocol()
    eval_set = make_eval_set()
    records = [
        # 1000 in * 2/1k + 500 out * 4/1k = 4.0
        rec("r-1", retrieved=("doc-1",), usage={"input_tokens": 1000.0, "output_tokens": 500.0}),
        # 500 in * 2/1k = 1.0
        rec("r-2", retrieved=("doc-1",), usage={"input_tokens": 500.0, "output_tokens": 0.0}),
        # 250 out * 4/1k = 1.0
        rec("r-3", retrieved=("doc-1",), usage={"input_tokens": 0.0, "output_tokens": 250.0}),
        # failed request still consumed 500 in = 1.0 (kept in every denominator)
        rec(
            "r-4",
            outcome="failure",
            retrieval_status="ok",
            retrieved=("doc-1",),
            error_type="upstream",
            usage={"input_tokens": 500.0, "output_tokens": 0.0},
        ),
    ]
    result = aggregate_benchmark(
        records, protocol, eval_set=eval_set, price_snapshot=price_snapshot()
    )
    aggregates = result.aggregate_metrics

    assert result.cost.status == "computed"
    assert result.cost.total_cost.value == pytest.approx(7.0)
    # cost per successful task = 7.0 / 3 successful requests
    assert aggregates.cost_per_successful_task.value == pytest.approx(7.0 / 3.0)
    # cost per request = 7.0 / 4 recorded requests (failure included)
    assert aggregates.cost_per_request.value == pytest.approx(7.0 / 4.0)
    assert aggregates.success_rate.value == pytest.approx(0.75)
    assert aggregates.failure_rate.value == pytest.approx(0.25)
    assert aggregates.currency is not None and aggregates.currency.code.value == "CNY"

    # Discriminative control: dropping the failed request changes every number.
    without_failure = aggregate_benchmark(
        records[:3], protocol, eval_set=eval_set, price_snapshot=price_snapshot()
    )
    assert without_failure.cost.total_cost.value == pytest.approx(6.0)
    assert without_failure.aggregate_metrics.cost_per_successful_task.value == pytest.approx(2.0)
    assert without_failure.aggregate_metrics.cost_per_request.value == pytest.approx(2.0)
    assert without_failure.aggregate_metrics.success_rate.value == pytest.approx(1.0)
    assert without_failure.aggregate_metrics.failure_rate.value == pytest.approx(0.0)
    assert result.raw_request_count == 4
    assert without_failure.raw_request_count == 3


# ---------------------------------------------------------------------------
# Comparability: protocol / model / hardware mismatches
# ---------------------------------------------------------------------------
def test_identical_protocols_are_comparable():
    left = make_protocol()
    right = make_protocol()
    outcome = check_comparability(left, right)
    assert outcome.comparable is True
    assert outcome.reasons == ()


def test_model_mismatch_forbids_comparison():
    left = make_protocol()
    right = make_protocol(model_id="model-b")
    outcome = check_comparability(left, right)
    assert outcome.comparable is False
    codes = {reason.code for reason in outcome.reasons}
    assert "candidates_mismatch" in codes


def test_hardware_mismatch_forbids_comparison():
    left = make_protocol()
    right = make_protocol(hardware_id="hw-2")
    outcome = check_comparability(left, right)
    assert outcome.comparable is False
    codes = {reason.code for reason in outcome.reasons}
    assert "environment_mismatch" in codes


def test_protocol_version_mismatch_forbids_comparison():
    left = make_protocol()
    right = make_protocol(protocol_version="1.0.1")
    outcome = check_comparability(left, right)
    assert outcome.comparable is False
    codes = {reason.code for reason in outcome.reasons}
    assert "protocol_version_mismatch" in codes


# ---------------------------------------------------------------------------
# Run + aggregation repeatability + simulated origin
# ---------------------------------------------------------------------------
def test_simulated_run_is_marked_simulated_and_observations_reaggregate(tmp_path):
    db_path = tmp_path / "qa.sqlite3"
    init_db(db_path)
    protocol = make_protocol()
    eval_set = make_eval_set(
        questions=(("q-1", ("doc-1",)), ("q-2", ("doc-2",)))
    )
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(seed=7),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-sim",
        trace_id="trace-qa-sim",
        price_snapshot=price_snapshot(),
    )
    assert result.origin == "simulated"
    assert result.simulated is True
    assert result.status == "complete"
    assert result.stored is True
    assert result.metric_metadata["simulated"] is True
    assert len(result.observations) == 2

    # every stored observation is marked simulated, never real
    stored_obs = get_observations(db_path, "run-qa-sim")
    assert len(stored_obs) == 2
    assert all(item.observation.answer_text for item in stored_obs)

    # Re-aggregate from the stored raw observations: same deterministic digest.
    from app.services.benchmark_runner import _to_metric_record

    replayed = [
        _to_metric_record(
            item, latency_unit=protocol.latency_definitions.unit
        )
        for item in stored_obs
    ]
    again = aggregate_benchmark(
        replayed, protocol, eval_set=eval_set, price_snapshot=price_snapshot()
    )
    assert again.raw_request_digest == result.aggregate_result.raw_request_digest
    replayed_metrics = again.aggregate_metrics.model_dump()
    original_metrics = result.aggregate_result.aggregate_metrics.model_dump()
    # Throughput depends on the measured wall-clock duration, not on the raw
    # observations alone; every other aggregate must reproduce exactly.
    replayed_metrics.pop("throughput")
    original_metrics.pop("throughput")
    assert replayed_metrics == original_metrics

    stored_aggregate = get_aggregate(db_path, "run-qa-sim")
    assert stored_aggregate is not None
    assert stored_aggregate["metric_metadata"]["simulated"] is True
    assert stored_aggregate["aggregate"]["sample_counts"]["total_requests"] == 2


def test_timeout_failure_and_invalid_behaviour_switch_keeps_samples(tmp_path):
    db_path = tmp_path / "qa-fail.sqlite3"
    init_db(db_path)
    protocol = make_protocol()
    eval_set = make_eval_set(
        questions=(("q-1", ("doc-1",)), ("q-2", ("doc-2",)))
    )
    behavior = SimulatedBehavior(
        timeout_question_ids=("q-1",),
        invalid_question_ids=("q-2",),
    )
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(behavior=behavior, seed=3),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-fail",
        trace_id="trace-qa-fail",
    )
    assert result.simulated is True
    assert result.aggregate_result is not None
    counts = result.aggregate_result.aggregate_metrics.sample_counts
    assert counts.total_requests == 2
    assert counts.valid_requests == 1
    assert counts.invalid_requests == 1
    assert counts.timeout_requests == 1
    assert result.aggregate_result.aggregate_metrics.invalid_ratio.value == pytest.approx(0.5)
    # timeout is not hidden behind the success rate and invalid is reported
    assert len(result.invalid_samples) == 1


# ---------------------------------------------------------------------------
# Calibration baseline helpers
# ---------------------------------------------------------------------------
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


def mapping_payload() -> dict:
    return {
        "schema_version": "1.0.0",
        "mapping_id": "map-qa",
        "mapping_version": "1.0.0",
        "description": "QA calibration mapping",
        "entries": [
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
        ],
    }


def external_observation(question_id: str = "q-1", request_index: int = 0) -> dict:
    return {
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
        "simulated": False,
        "usage": {"input_tokens": 100, "output_tokens": 50},
        "usage_source": "measured",
    }


def external_document(**overrides) -> dict:
    payload = {
        "schema_version": "1.0.0",
        "import_id": "import-qa",
        "origin": "external_measured",
        "protocol_id": "proto-qa",
        "protocol_version": "1.0.0",
        "eval_set_id": "eval-1",
        "eval_set_version": "1.0.0",
        "candidate_id": "cand-1",
        "probe_name": "external-probe",
        "probe_version": "1.0.0",
        "executor": "ci",
        "trace_id": "trace-qa-1",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "observations": [external_observation()],
        "notes": ["measured by external harness"],
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def baseline(tmp_path):
    db_path = tmp_path / "qa-calibration.sqlite3"
    init_db(db_path)
    bundle = load_case_bundle("case_01_low_risk_low_load_low_budget")
    profile = next(v.input for v in bundle.variants if v.variant_id == "default")
    save_company_profile(db_path, profile)
    snapshot = build_catalog_snapshot(
        TEST_CATALOG_ROOT,
        snapshot_id="stage7-qa-snapshot",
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
        "baseline_recommendation_id": record["recommendation_id"],
    }


def calibrate(db_path, baseline, run_id: str, protocol, eval_set, version_id: str):
    mapping = MetricToEstimateMapping.model_validate(mapping_payload())
    return apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id=run_id,
        baseline_report_id=baseline["baseline_report_id"],
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
        created_at="2026-12-16T01:00:00Z",
        version_id=version_id,
    )


def report_row(db_path: Path, report_id: str) -> tuple:
    with sqlite3.connect(db_path) as connection:
        return connection.execute(
            "SELECT report_id, recommendation_id, trace_id, status, input_sha256, "
            "input_lineage, report_json, recommendation_json, trace_json, report_digest, "
            "created_at, saved_at FROM reports WHERE report_id = ?",
            (report_id,),
        ).fetchone()


def recommendation_row(db_path: Path, recommendation_id: str) -> tuple:
    with sqlite3.connect(db_path) as connection:
        return connection.execute(
            "SELECT recommendation_id, trace_id, schema_version, status, "
            "recommendation_json, trace_json, created_at, saved_at "
            "FROM recommendations WHERE recommendation_id = ?",
            (recommendation_id,),
        ).fetchone()


def default_targets():
    return {"created_at": "2026-12-16T01:00:00Z"}


# ---------------------------------------------------------------------------
# Calibration: rejected runs never calibrate and never zero an estimate
# ---------------------------------------------------------------------------
def test_simulated_run_is_never_calibrated(baseline):
    db_path = baseline["db_path"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(seed=11),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-sim-cal",
        trace_id="trace-qa-sim-cal",
        price_snapshot=price_snapshot(),
    )
    assert result.simulated is True

    outcome = calibrate(
        db_path, baseline, "run-qa-sim-cal", protocol, eval_set, "calver-qa-sim"
    )
    assert outcome.status == "needs_new_test"
    assert outcome.reasons
    assert outcome.reasons[0].code == "simulated_origin"
    assert outcome.recalculation is None
    assert outcome.version.new_report_id is None
    assert outcome.version.new_recommendation_id is None
    # baseline estimates are preserved verbatim (never zero, never invented)
    assert outcome.version.estimates[LATENCY_FIELD] == baseline_estimates()[LATENCY_FIELD]
    assert outcome.version.estimates[QUALITY_FIELD] == baseline_estimates()[QUALITY_FIELD]
    assert outcome.version.estimates[CAPACITY_FIELD] == baseline_estimates()[CAPACITY_FIELD]
    assert outcome.version.estimates[UNKNOWN_FIELD] == baseline_estimates()[UNKNOWN_FIELD]


def test_partial_imported_run_is_not_calibrated(baseline):
    db_path = baseline["db_path"]
    protocol = make_protocol()
    eval_set = make_eval_set(
        questions=(("q-1", ("doc-1",)), ("q-2", ("doc-2",)))
    )
    # document covers only q-1 although the eval set requires q-1 and q-2
    result = import_external_benchmark_run(
        db_path,
        external_document(),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-partial",
        price_snapshot=price_snapshot(),
    )
    assert result.status == "partial"
    assert "incomplete_measurement" in result.limit_reasons
    assert result.origin == "external_real"

    outcome = calibrate(
        db_path, baseline, "run-qa-partial", protocol, eval_set, "calver-qa-partial"
    )
    assert outcome.status == "needs_new_test"
    assert outcome.reasons[0].code == "run_partial"
    assert outcome.recalculation is None
    assert outcome.version.new_report_id is None
    assert outcome.version.estimates[LATENCY_FIELD] == baseline_estimates()[LATENCY_FIELD]
    assert outcome.version.estimates[QUALITY_FIELD] == baseline_estimates()[QUALITY_FIELD]


def test_invalid_environment_run_is_not_calibrated(baseline):
    db_path = baseline["db_path"]
    protocol = make_protocol()
    eval_set = make_eval_set()
    result = import_external_benchmark_run(
        db_path,
        external_document(trace_id="trace-qa-invalid"),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-invalid",
        price_snapshot=price_snapshot(),
        environment_status="unavailable",
    )
    assert result.outcome == "invalid"

    outcome = calibrate(
        db_path, baseline, "run-qa-invalid", protocol, eval_set, "calver-qa-invalid"
    )
    assert outcome.status == "needs_new_test"
    assert outcome.reasons[0].code in {"verdict_not_pass", "run_not_complete", "verdict_unknown"}
    assert outcome.reasons[0].category in {"run_eligibility", "verdict"}
    assert outcome.recalculation is None
    assert outcome.version.new_report_id is None
    assert outcome.version.estimates[LATENCY_FIELD] == baseline_estimates()[LATENCY_FIELD]
    assert outcome.version.estimates[QUALITY_FIELD] == baseline_estimates()[QUALITY_FIELD]


def test_failed_verdict_keeps_baseline_estimates_not_zero(baseline):
    db_path = baseline["db_path"]
    # The run retrieves only doc-1 while two documents are expected, so
    # recall@2 = 0.5, below the 0.9 threshold -> the run's verdict is fail.
    protocol = make_protocol(threshold=0.9)
    eval_set = make_eval_set(questions=(("q-1", ("doc-1", "doc-2")),))
    result = import_external_benchmark_run(
        db_path,
        external_document(trace_id="trace-qa-fail-verdict"),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-fail-verdict",
        price_snapshot=price_snapshot(),
    )
    assert result.status == "complete"
    assert result.outcome == "fail"

    outcome = calibrate(
        db_path,
        baseline,
        "run-qa-fail-verdict",
        protocol,
        eval_set,
        "calver-qa-fail-verdict",
    )
    assert outcome.status == "needs_new_test"
    assert outcome.reasons[0].code == "verdict_not_pass"
    assert outcome.recalculation is None
    assert outcome.version.new_report_id is None
    # a failed measurement never zeroes any estimate
    estimates = outcome.version.estimates
    assert estimates[LATENCY_FIELD] == baseline_estimates()[LATENCY_FIELD]
    assert estimates[QUALITY_FIELD] == baseline_estimates()[QUALITY_FIELD]
    for field_name in (LATENCY_FIELD, QUALITY_FIELD, CAPACITY_FIELD, UNKNOWN_FIELD):
        value = estimates[field_name]
        if value.value_status is ValueStatus.KNOWN:
            assert value.lower != 0 or value.unit == "ratio"


# ---------------------------------------------------------------------------
# Calibration: qualified real run -> new recommendation / report / recompute
# ---------------------------------------------------------------------------
def test_qualified_real_run_calibrates_new_recommendation_report_and_recompute(baseline):
    db_path = baseline["db_path"]
    baseline_report_id = baseline["baseline_report_id"]
    baseline_recommendation_id = baseline["baseline_recommendation_id"]
    protocol = make_protocol()
    eval_set = make_eval_set()

    result = import_external_benchmark_run(
        db_path,
        external_document(),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-real",
        price_snapshot=price_snapshot(),
    )
    assert result.status == "complete"
    assert result.origin == "external_real"
    assert result.outcome == "pass"

    before_report_row = report_row(db_path, baseline_report_id)
    before_rec_row = recommendation_row(db_path, baseline_recommendation_id)
    before_report = get_report_record(db_path, baseline_report_id)
    before_recompute = recompute_report(db_path, baseline_report_id)
    assert before_recompute.status == "matched"

    outcome = calibrate(
        db_path, baseline, "run-qa-real", protocol, eval_set, "calver-qa-real"
    )
    assert outcome.status == "calibrated", outcome.reasons
    assert outcome.reasons == []
    assert outcome.version.applied_fields == [LATENCY_FIELD, QUALITY_FIELD]

    # measured values: full-answer P95 = 100ms, recall@2 = 1.0
    latency = outcome.version.estimates[LATENCY_FIELD]
    assert latency.lower == pytest.approx(100.0)
    assert latency.upper == pytest.approx(100.0)
    assert latency.unit == "ms"
    quality = outcome.version.estimates[QUALITY_FIELD]
    assert quality.lower == pytest.approx(1.0)
    assert quality.upper == pytest.approx(1.0)
    # unmapped fields keep their baseline estimates
    assert outcome.version.estimates[CAPACITY_FIELD] == baseline_estimates()[CAPACITY_FIELD]
    assert outcome.version.estimates[UNKNOWN_FIELD] == baseline_estimates()[UNKNOWN_FIELD]

    # new recommendation and report are created, never reusing baseline ids
    new_report_id = outcome.version.new_report_id
    new_recommendation_id = outcome.version.new_recommendation_id
    assert new_report_id is not None and new_report_id != baseline_report_id
    assert new_recommendation_id is not None and new_recommendation_id != baseline_recommendation_id
    assert outcome.recalculation is not None
    assert outcome.recalculation.recompute_status == "matched"
    assert outcome.recalculation.recompute_differences == 0
    assert outcome.recalculation.new_report_id == new_report_id
    assert outcome.recalculation.new_recommendation_id == new_recommendation_id

    # fixed recomputation of both reports is matched
    new_recompute = recompute_report(db_path, new_report_id)
    assert new_recompute.status == "matched"
    assert list(new_recompute.differences) == []
    old_recompute = recompute_report(db_path, baseline_report_id)
    assert old_recompute.status == "matched"
    assert old_recompute.report_digest == before_recompute.report_digest

    # old report and recommendation rows are byte-for-byte unchanged
    assert report_row(db_path, baseline_report_id) == before_report_row
    assert recommendation_row(db_path, baseline_recommendation_id) == before_rec_row
    after_report = get_report_record(db_path, baseline_report_id)
    assert after_report["report_digest"] == before_report["report_digest"]
    assert after_report["report"] == before_report["report"]
    assert after_report["report"].get("provenance") is None

    # the new report carries provenance to run, trace and calibration version
    new_report = get_report_record(db_path, new_report_id)
    provenance = new_report["report"]["provenance"]
    assert provenance is not None
    assert provenance["run_ids"] == ["run-qa-real"]
    assert provenance["benchmark_trace_ids"] == ["trace-qa-1"]
    assert provenance["calibration_version_id"] == "calver-qa-real"
    assert provenance["baseline_report_id"] == baseline_report_id
    assert provenance["mapping_id"] == "map-qa"
    assert {c["estimate_field"] for c in provenance["metric_changes"]} == {
        LATENCY_FIELD,
        QUALITY_FIELD,
    }

    new_rec = recommendation_row(db_path, new_recommendation_id)
    assert new_rec is not None
    assert new_rec[0] != baseline_recommendation_id


# ---------------------------------------------------------------------------
# Default zero network + redaction
# ---------------------------------------------------------------------------
def test_default_simulated_and_import_paths_touch_no_network(tmp_path, monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("network access is not allowed in offline paths")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)

    db_path = tmp_path / "qa-offline.sqlite3"
    init_db(db_path)
    protocol = make_protocol()
    eval_set = make_eval_set()

    # simulated probe: no network
    simulated = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(seed=5),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-offline-sim",
        trace_id="trace-qa-offline-sim",
        price_snapshot=price_snapshot(),
    )
    assert simulated.simulated is True

    # external measurement import: no network, strict schema
    imported = import_external_benchmark_run(
        db_path,
        external_document(trace_id="trace-qa-offline-import"),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-offline-import",
        price_snapshot=price_snapshot(),
    )
    assert imported.origin == "external_real"
    assert imported.simulated is False

    # comparison: no network
    assert check_comparability(protocol, make_protocol()).comparable is True

    # a limited run (partial) still works under the offline boundary
    limited = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(seed=5),
        protocol=protocol,
        eval_set=make_eval_set(questions=(("q-1", ("doc-1",)), ("q-2", ("doc-2",)))),
        run_id="run-qa-offline-partial",
        trace_id="trace-qa-offline-partial",
        limits=ExecutionLimits(max_requests=1),
    )
    assert limited.status == "partial"
    assert limited.limit_reasons


def test_error_messages_and_metadata_are_redacted(tmp_path):
    secret = "sk-qa-abcdef1234567890"
    text = f"Authorization: Bearer {secret} cookie: session=abc123 at C:\\Users\\alice\\secret.txt"
    redacted = redact_sensitive_text(text)
    assert secret not in redacted
    assert "Bearer" not in redacted or "sk-qa" not in redacted
    assert "C:\\Users\\alice" not in redacted
    assert "[redacted" in redacted

    db_path = tmp_path / "qa-secret.sqlite3"
    init_db(db_path)
    protocol = make_protocol()
    eval_set = make_eval_set()

    # 1) Raw answer text on an external raw run never reaches storage.
    document = external_document()
    document["observations"][0]["answer_text"] = f"answer leaks {secret}"
    imported = import_external_benchmark_run(
        db_path,
        document,
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-qa-secret",
        price_snapshot=price_snapshot(),
    )
    assert imported.stored is True
    stored_obs = get_observations(db_path, "run-qa-secret")
    assert len(stored_obs) == 1
    assert stored_obs[0].observation.answer_text is None
    assert secret not in str(stored_obs[0].model_dump())
    # scan the raw SQLite bytes as well: the secret is nowhere in the database
    with sqlite3.connect(db_path) as connection:
        dump = "\n".join(connection.iterdump())
    assert secret not in dump

    # 2) Metadata carrying a sensitive key/value is rejected fail-closed.
    from app.services.benchmark_adapters import BenchmarkImportError

    bad_document = external_document(trace_id="trace-qa-secret-bad")
    bad_document["observations"][0]["metadata"] = {
        "authorization": f"Bearer {secret}"
    }
    with pytest.raises(BenchmarkImportError) as excinfo:
        import_external_benchmark_run(
            db_path,
            bad_document,
            protocol=protocol,
            eval_set=eval_set,
            run_id="run-qa-secret-bad",
            price_snapshot=price_snapshot(),
        )
    # the secret is never echoed and no run is persisted
    assert secret not in str(excinfo.value)
    assert excinfo.value.code == "sensitive_material"
    from app.services.benchmark_store import get_run

    assert get_run(db_path, "run-qa-secret-bad") is None


def test_default_paths_do_not_use_external_adapter(tmp_path):
    db_path = tmp_path / "qa-ext.sqlite3"
    init_db(db_path)
    protocol = make_protocol()
    eval_set = make_eval_set()
    # An unauthorised external adapter is refused (fail closed, no run created).
    from app.services.benchmark_adapters import ExternalRealAdapter

    with pytest.raises(AdapterBoundaryError):
        run_benchmark(
            db_path=db_path,
            adapter=ExternalRealAdapter(),
            protocol=protocol,
            eval_set=eval_set,
            run_id="run-qa-ext",
            trace_id="trace-qa-ext",
        )
    from app.services.benchmark_store import get_run

    assert get_run(db_path, "run-qa-ext") is None
