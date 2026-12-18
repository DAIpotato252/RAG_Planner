"""Stage-7 deterministic metrics, verdict and comparability tests.

Every expected number in this file is hand-calculated in the test so the
aggregation rules (denominators, percentiles, cost, verdict precedence) are
pinned independently of the implementation.
"""

from __future__ import annotations

import copy
import inspect
import math
import random

import pytest
from pydantic import ValidationError

from app.schemas.benchmark import (
    BenchmarkProtocol,
    EvalSet,
    MetricValue,
)
from app.schemas.common import ValueStatus
from app.services.benchmark_contracts import BenchmarkContractError
from app.services import benchmark_metrics as metrics
from app.services.benchmark_metrics import (
    BenchmarkMetricsError,
    EvaluationContext,
    PriceSnapshot,
    RequestMetricsRecord,
    SampleHandlingPolicy,
    SemanticScoreRecord,
    aggregate_benchmark,
    check_comparability,
    judge_verdict,
    request_records_digest,
    summarize_optional_semantic_scores,
    verify_aggregation_integrity,
)


# ---------------------------------------------------------------------------
# Payload builders (self-contained so the test does not depend on test modules)
# ---------------------------------------------------------------------------
def protocol_payload(**overrides):
    payload = {
        "protocol_id": "proto-1",
        "protocol_version": "1.0.0",
        "title": "Stage 7 metrics protocol",
        "objective": "Measure retrieval and answer quality deterministically.",
        "scope_in": ["internal docs QA"],
        "scope_out": ["multi-tenant scale"],
        "candidates": [
            {
                "candidate_id": "cand-1",
                "display_name": "Candidate cand-1",
                "measurement_scope": "end_to_end",
                "generation_model": {
                    "model_id": "model-a",
                    "provider": "test-provider",
                },
                "embedding_model": {
                    "model_id": "embed-1",
                    "provider": "test-provider",
                },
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
            "concurrency": 2,
            "request_count": 10,
            "warmup_requests": 2,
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
                {
                    "metric_name": "precision_at_k",
                    "k": 2,
                    "definition": "relevant documents divided by top 2",
                },
                {
                    "metric_name": "ndcg_at_k",
                    "k": 2,
                    "definition": "binary nDCG at top 2",
                },
            ],
            "answer_metrics": [
                {
                    "metric_name": "key_point_coverage",
                    "definition": "share of key points present in the answer",
                    "scoring_method_id": "sm-1",
                },
                {
                    "metric_name": "string_exact_match",
                    "definition": "normalised answer equals the reference answer",
                    "scoring_method_id": "sm-1",
                },
                {
                    "metric_name": "citation_presence",
                    "definition": "share of answers that carry at least one citation",
                    "scoring_method_id": "sm-1",
                },
                {
                    "metric_name": "citation_support",
                    "definition": "share of citations found in retrieved sources",
                    "scoring_method_id": "sm-1",
                },
                {
                    "metric_name": "citation_existence",
                    "definition": "share of citations that exist in the known source set",
                    "scoring_method_id": "sm-1",
                },
                {
                    "metric_name": "unsupported_answer",
                    "definition": "share of non-refusal answers without supported citation",
                    "scoring_method_id": "sm-1",
                },
                {
                    "metric_name": "refusal",
                    "definition": "share of answers classified as refusals",
                    "scoring_method_id": "sm-1",
                },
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
                    "metric_name": "recall_at_k@2",
                    "statistic": "mean",
                    "comparator": ">=",
                    "threshold": 0.0,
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
            "repeats": 3,
            "repeat_aggregation": "mean",
            "percentile_method": "linear_interpolation",
            "confidence_interval": "none",
        },
    }
    payload.update(overrides)
    return payload


def question_payload(question_id="q-1", **overrides):
    payload = {
        "question_id": question_id,
        "question_version": "1.0.0",
        "question_text": "What is the refund window?",
        "question_type": "factoid",
        "expected_document_ids": ["doc-1"],
        "expected_segment_ids": ["seg-1"],
        "reference_answer": "Refunds are accepted within 30 days.",
        "answer_key_points": [
            {"key_point_id": "kp-1", "text": "30 days", "required": True}
        ],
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
    payload.update(overrides)
    return payload


def eval_set_payload(**overrides):
    payload = {
        "eval_set_id": "eval-1",
        "eval_set_version": "1.0.0",
        "title": "Stage 7 eval set",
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
        "questions": [question_payload()],
    }
    payload.update(overrides)
    return payload


def make_protocol(**overrides):
    return BenchmarkProtocol.model_validate(protocol_payload(**overrides))


def make_eval_set(**overrides):
    return EvalSet.model_validate(eval_set_payload(**overrides))


def make_eval_set_with(questions):
    return EvalSet.model_validate(eval_set_payload(questions=questions))


def two_doc_eval_set():
    return make_eval_set_with(
        [
            question_payload(
                "q-1",
                expected_document_ids=["d1", "d2"],
                expected_segment_ids=["s1", "s2"],
            )
        ]
    )


def record(request_id, **overrides):
    payload = {
        "request_id": request_id,
        "question_id": "q-1",
        "outcome": "success",
    }
    payload.update(overrides)
    return RequestMetricsRecord.model_validate(payload)


def val(metric_value):
    assert metric_value is not None
    return metric_value.value


# ---------------------------------------------------------------------------
# Counts and denominators
# ---------------------------------------------------------------------------
def test_counts_keep_failures_and_timeouts_in_denominators():
    records = [
        record("r1", outcome="success", answer_text="Refunds within 30 days."),
        record("r2", outcome="success", answer_text="Refunds within 30 days."),
        record("r3", outcome="timeout", error_type="timeout"),
        record("r4", outcome="failure", error_type="http_500"),
        record("r5", outcome="error", error_type="upstream"),
        record("r6", outcome="invalid", error_type="harness"),
    ]
    result = aggregate_benchmark(records, make_protocol())
    counts = result.aggregate_metrics.sample_counts
    assert counts.total_requests == 6
    assert counts.valid_requests == 5
    assert counts.invalid_requests == 1
    assert counts.successful_requests == 2
    assert counts.failed_requests == 2
    assert counts.timeout_requests == 1
    assert val(result.aggregate_metrics.success_rate) == pytest.approx(2 / 5)
    assert val(result.aggregate_metrics.failure_rate) == pytest.approx(2 / 5)
    assert val(result.timeout_rate) == pytest.approx(1 / 5)
    assert val(result.aggregate_metrics.invalid_ratio) == pytest.approx(1 / 6)


def test_empty_input_keeps_rates_unknown_not_zero():
    result = aggregate_benchmark([], make_protocol())
    assert result.aggregate_metrics.success_rate.value_status is ValueStatus.UNKNOWN
    assert result.aggregate_metrics.failure_rate.value_status is ValueStatus.UNKNOWN
    assert result.timeout_rate.value_status is ValueStatus.UNKNOWN
    assert result.aggregate_metrics.invalid_ratio.value_status is ValueStatus.UNKNOWN
    assert result.raw_request_count == 0
    assert result.cost.status == "not_configured"


def test_all_invalid_has_unknown_rates_and_success_count_zero():
    result = aggregate_benchmark(
        [record("r1", outcome="invalid", error_type="harness")], make_protocol()
    )
    assert result.aggregate_metrics.success_rate.value_status is ValueStatus.UNKNOWN
    assert result.aggregate_metrics.sample_counts.valid_requests == 0
    assert result.aggregate_metrics.sample_counts.invalid_requests == 1
    assert result.cost.status == "not_configured"


# ---------------------------------------------------------------------------
# Latency
# ---------------------------------------------------------------------------
def test_linear_interpolation_p50_p95_hand_calculated():
    records = [
        record(
            f"r{index}",
            first_token_ms=float(value),
            full_answer_ms=float(value),
            answer_text="Refunds within 30 days.",
        )
        for index, value in enumerate([10, 20, 30, 40], start=1)
    ]
    result = aggregate_benchmark(records, make_protocol())
    first = result.aggregate_metrics.first_token_latency
    assert first.sample_count == 4
    # h = (n-1)*q: p50 -> position 1.5 -> 20 + (30-20)*0.5 = 25
    assert val(first.p50) == pytest.approx(25.0)
    # p95 -> position 2.85 -> 30 + (40-30)*0.85 = 38.5
    assert val(first.p95) == pytest.approx(38.5)
    assert val(first.mean) == pytest.approx(25.0)
    assert val(first.min) == 10.0
    assert val(first.max) == 40.0


def test_nearest_rank_percentile_hand_calculated():
    protocol = make_protocol(
        statistics={
            "random_seed": 7,
            "repeats": 3,
            "repeat_aggregation": "mean",
            "percentile_method": "nearest_rank",
            "confidence_interval": "none",
        }
    )
    records = [
        record(
            f"r{index}",
            first_token_ms=float(value),
            answer_text="Refunds within 30 days.",
        )
        for index, value in enumerate([10, 20, 30, 40], start=1)
    ]
    latency = aggregate_benchmark(records, protocol).aggregate_metrics.first_token_latency
    # nearest-rank: p50 -> index ceil(0.5*4)-1 = 1 -> 20; p95 -> ceil(3.8)-1 = 3 -> 40
    assert val(latency.p50) == 20.0
    assert val(latency.p95) == 40.0


def test_p95_is_not_the_mean_and_full_answer_is_not_first_token():
    records = [
        record(
            f"r{index}",
            first_token_ms=float(value),
            full_answer_ms=float(value),
            answer_text="Refunds within 30 days.",
        )
        for index, value in enumerate([10, 20, 30, 1000], start=1)
    ]
    latency = (
        aggregate_benchmark(records, make_protocol())
        .aggregate_metrics.first_token_latency
    )
    # h = 2.85 -> 30 + (1000-30)*0.85 = 854.5; mean is 265
    assert val(latency.p95) == pytest.approx(854.5)
    assert val(latency.mean) == pytest.approx(265.0)
    assert val(latency.p95) != val(latency.mean)


def test_missing_latency_excluded_not_replaced_by_other_stage():
    records = [
        record("r1", first_token_ms=10.0, full_answer_ms=None, answer_text="ok"),
        record("r2", first_token_ms=20.0, full_answer_ms=None, answer_text="ok"),
        record("r3", first_token_ms=None, full_answer_ms=500.0, answer_text="ok"),
    ]
    result = aggregate_benchmark(records, make_protocol())
    first = result.aggregate_metrics.first_token_latency
    full = result.aggregate_metrics.full_answer_latency
    assert first.sample_count == 2
    assert val(first.max) == 20.0
    assert full.sample_count == 1
    assert val(full.p95) == 500.0
    assert result.latency_missing_counts["full_answer"] == 2
    assert result.latency_missing_counts["first_token"] == 1


def test_no_full_answer_samples_stay_unknown():
    records = [
        record("r1", first_token_ms=10.0, full_answer_ms=None, answer_text="ok"),
    ]
    result = aggregate_benchmark(records, make_protocol())
    full = result.aggregate_metrics.full_answer_latency
    assert full.sample_count == 0
    assert full.p50.value_status is ValueStatus.UNKNOWN
    assert full.p95.value_status is ValueStatus.UNKNOWN


def test_failed_request_latency_is_kept_when_measured_and_invalid_excluded():
    records = [
        record("r1", first_token_ms=10.0, full_answer_ms=100.0, answer_text="ok"),
        record(
            "r2",
            outcome="failure",
            error_type="http_500",
            first_token_ms=30.0,
            full_answer_ms=900.0,
        ),
        record(
            "r3",
            outcome="invalid",
            error_type="harness",
            first_token_ms=9999.0,
            full_answer_ms=9999.0,
        ),
    ]
    result = aggregate_benchmark(records, make_protocol())
    full = result.aggregate_metrics.full_answer_latency
    assert full.sample_count == 2
    assert val(full.max) == 900.0
    assert result.staged_latencies.retrieval_latency.sample_count == 0


def test_latency_unit_seconds_conversion_and_staged_latencies():
    protocol = make_protocol(
        latency_definitions={
            "unit": "s",
            "first_token": "first token",
            "full_answer": "final token",
            "queue": "queue",
            "residency": "residency",
        }
    )
    records = [
        record(
            "r1",
            first_token_ms=100.0,
            first_char_ms=50.0,
            full_answer_ms=1000.0,
            queue_ms=200.0,
            residency_ms=1500.0,
            embedding_ms=30.0,
            retrieval_ms=40.0,
            rerank_ms=60.0,
            generation_ms=800.0,
            client_total_ms=1100.0,
            server_total_ms=900.0,
            answer_text="ok",
        )
    ]
    result = aggregate_benchmark(records, protocol)
    assert val(result.aggregate_metrics.first_token_latency.p50) == pytest.approx(0.1)
    assert val(result.aggregate_metrics.full_answer_latency.p95) == pytest.approx(1.0)
    assert val(result.aggregate_metrics.queue_latency.p50) == pytest.approx(0.2)
    assert val(result.aggregate_metrics.residency_latency.p50) == pytest.approx(1.5)
    assert val(result.staged_latencies.first_char_latency.p50) == pytest.approx(0.05)
    assert val(result.staged_latencies.embedding_latency.p50) == pytest.approx(0.03)
    assert val(result.staged_latencies.retrieval_latency.p50) == pytest.approx(0.04)
    assert val(result.staged_latencies.rerank_latency.p50) == pytest.approx(0.06)
    assert val(result.staged_latencies.generation_latency.p50) == pytest.approx(0.8)
    assert val(result.staged_latencies.client_total_latency.p50) == pytest.approx(1.1)
    assert val(result.staged_latencies.server_total_latency.p50) == pytest.approx(0.9)


def test_throughput_and_zero_measured_latency_distinct_from_missing():
    records = [
        record("r1", first_token_ms=0.0, full_answer_ms=0.02, answer_text="ok"),
        record("r2", first_token_ms=None, full_answer_ms=None, answer_text="ok"),
    ]
    result = aggregate_benchmark(
        records, make_protocol(), measurement_duration_seconds=4.0
    )
    first = result.aggregate_metrics.first_token_latency
    assert first.sample_count == 1
    assert val(first.p50) == 0.0
    assert first.p50.value_status is ValueStatus.KNOWN
    assert result.aggregate_metrics.throughput is not None
    assert val(result.aggregate_metrics.throughput) == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------
def retrieval_records():
    return [
        record(
            "r1",
            retrieval_status="ok",
            retrieved_document_ids=["d1", "x"],
            retrieved_segment_ids=["s1"],
        ),
        record(
            "r2",
            retrieval_status="ok",
            retrieved_document_ids=["x", "d2"],
            retrieved_segment_ids=["s2"],
        ),
        record(
            "r3",
            outcome="timeout",
            error_type="timeout",
            retrieval_status="timeout",
        ),
        record(
            "r4",
            outcome="failure",
            error_type="http_500",
            retrieval_status="error",
        ),
        record(
            "r5",
            outcome="invalid",
            error_type="harness",
            retrieval_status="ok",
            retrieved_document_ids=["d1", "d2"],
        ),
    ]


def test_retrieval_metrics_hand_calculated_with_failures_in_denominator():
    result = aggregate_benchmark(
        retrieval_records(), make_protocol(), eval_set=two_doc_eval_set()
    )
    values = {
        (item.metric_name, item.k): val(item.value)
        for item in result.aggregate_metrics.retrieval_metrics
    }
    # scores per valid attempt: r1=0.5, r2=0.5, r3=0 (timeout), r4=0 (error)
    assert values[("recall_at_k", 2)] == pytest.approx(1.0 / 4.0)
    assert values[("hit_rate_at_k", 2)] == pytest.approx(2.0 / 4.0)
    # MRR: 1.0 + 0.5 + 0 + 0 = 1.5 / 4 = 0.375
    assert values[("mrr", None)] == pytest.approx(0.375)
    assert values[("precision_at_k", 2)] == pytest.approx(1.0 / 4.0)
    # nDCG: r1 DCG=1, IDCG=1+1/log2(3); r2 DCG=1/log2(3); mean = 0.25
    assert values[("ndcg_at_k", 2)] == pytest.approx(0.25)
    assert result.retrieval_counts.quality_sample_count == 4
    assert result.retrieval_counts.attempted_count == 4
    assert result.retrieval_counts.timeout_count == 1
    assert result.retrieval_counts.error_count == 1
    assert result.retrieval_counts.no_result_count == 2
    assert result.metric_sample_counts["recall_at_k@2"] == 4


def test_retrieval_empty_and_filtered_count_as_zero_but_are_retained():
    records = [
        record("r1", retrieval_status="empty"),
        record("r2", outcome="failure", error_type="x", retrieval_status="filtered"),
        record("r3", retrieved_document_ids=["d1"], retrieval_status="ok"),
    ]
    result = aggregate_benchmark(records, make_protocol(), eval_set=two_doc_eval_set())
    recall = next(
        item for item in result.aggregate_metrics.retrieval_metrics
        if item.metric_name == "recall_at_k"
    )
    # r1=0, r2=0, r3=0.5 -> mean 1/6
    assert val(recall.value) == pytest.approx(0.5 / 3.0)
    assert result.retrieval_counts.empty_result_count == 1
    assert result.retrieval_counts.filtered_status_count == 1
    assert result.retrieval_counts.no_result_count == 2


def test_retrieval_not_run_is_excluded_and_reported():
    records = [
        record("r1", retrieved_document_ids=["d1"], retrieval_status="ok"),
        record("r2", retrieval_status="not_run"),
        record("r3", retrieval_status="not_applicable"),
    ]
    result = aggregate_benchmark(records, make_protocol(), eval_set=two_doc_eval_set())
    recall = next(
        item for item in result.aggregate_metrics.retrieval_metrics
        if item.metric_name == "recall_at_k"
    )
    assert val(recall.value) == pytest.approx(0.5)
    assert result.metric_sample_counts["recall_at_k@2"] == 1
    assert result.retrieval_counts.not_run_count == 1
    assert result.retrieval_counts.not_applicable_count == 1


def test_question_missing_and_ground_truth_missing_are_tracked():
    records = [
        record(
            "r1",
            question_id=None,
            retrieval_status="ok",
            retrieved_document_ids=["d1"],
        ),
        record(
            "r2",
            question_id="unknown-q",
            retrieval_status="ok",
            retrieved_document_ids=["d1"],
        ),
    ]
    protocol = make_protocol(
        dataset={
            "eval_set_id": "eval-1",
            "eval_set_version": "1.0.0",
            "source": "internal docs",
            "representativeness": {
                "value_status": "known",
                "description": "Covers the main support topics.",
            },
        },
        thresholds={
            "pass_criteria": [
                {
                    "rule_id": "rule-recall",
                    "metric_name": "recall_at_k",
                    "k": None,
                    "statistic": "mean",
                    "comparator": ">=",
                    "threshold": 0.0,
                    "unit": "ratio",
                }
            ]
            if False
            else protocol_payload()["thresholds"]["pass_criteria"],
            "failure_conditions": ["any request exceeds the timeout"],
            "invalid_conditions": [
                {
                    "code": "timeout_rule",
                    "description": "timeouts are recorded as invalid samples",
                    "max_invalid_ratio": 0.05,
                }
            ],
        },
    )
    result = aggregate_benchmark(records, protocol, eval_set=make_eval_set())
    assert result.retrieval_counts.question_missing_count == 2
    assert result.metric_sample_counts["recall_at_k@2"] == 0
    recall = next(
        item for item in result.aggregate_metrics.retrieval_metrics
        if item.metric_name == "recall_at_k"
    )
    assert recall.value.value_status is ValueStatus.UNKNOWN


def test_segment_relevance_field_uses_expected_segments():
    records = [
        record(
            "r1",
            retrieval_status="ok",
            retrieved_segment_ids=["s2", "s1"],
        )
    ]
    question = question_payload(
        "q-1", expected_segment_ids=["s1", "s2"], expected_document_ids=["d1"]
    )
    eval_set = make_eval_set_with([question])
    result = aggregate_benchmark(
        records,
        make_protocol(),
        eval_set=eval_set,
        relevance_field="segment",
    )
    recall = next(
        item for item in result.aggregate_metrics.retrieval_metrics
        if item.metric_name == "recall_at_k"
    )
    assert val(recall.value) == pytest.approx(1.0)


def test_permission_filter_counts_and_violation_counts():
    records = [
        record(
            "r1",
            permission_filtered_count=3,
            permission_violation=False,
        ),
        record(
            "r2",
            permission_filtered_count=2,
            permission_violation=True,
        ),
        record("r3"),
    ]
    result = aggregate_benchmark(records, make_protocol())
    assert result.retrieval_counts.permission_filtered_result_count == 5
    assert result.retrieval_counts.permission_violation_count == 1
    assert result.retrieval_counts.permission_violation_unknown_count == 1


# ---------------------------------------------------------------------------
# Answer checks
# ---------------------------------------------------------------------------
def test_answer_checks_hand_calculated():
    eval_set = make_eval_set()
    records = [
        record(
            "r1",
            answer_text="Refunds are accepted within 30 DAYS, receipt required.",
            retrieval_status="ok",
            retrieved_document_ids=["doc-1"],
            citations=["doc-1"],
        ),
        record(
            "r2",
            answer_text="Refunds are accepted within 30 days.",
            retrieval_status="ok",
            retrieved_document_ids=["other"],
            citations=["ghost"],
            refusal=False,
        ),
    ]
    result = aggregate_benchmark(records, make_protocol(), eval_set=eval_set)
    answers = {item.metric_name: item for item in result.aggregate_metrics.answer_metrics}
    assert val(answers["key_point_coverage"].value) == pytest.approx(1.0)
    assert val(answers["string_exact_match"].value) == pytest.approx(0.5)
    assert val(answers["citation_presence"].value) == pytest.approx(1.0)
    assert val(answers["citation_support"].value) == pytest.approx(0.5)
    assert val(answers["unsupported_answer"].value) == pytest.approx(0.5)
    assert val(answers["refusal"].value) == pytest.approx(0.0)
    checks = result.answer_checks
    assert checks.answer_sample_count == 2
    assert checks.key_point_count_total == 2
    assert checks.citation_count == 2
    assert checks.citation_matched_retrieved_count == 1
    # no known_source_ids -> existence stays unknown
    assert answers["citation_existence"].value.value_status is ValueStatus.UNKNOWN
    assert checks.known_source_given is False


def test_citation_existence_against_known_sources():
    eval_set = make_eval_set()
    records = [
        record(
            "r1",
            answer_text="Refunds within 30 days.",
            retrieval_status="ok",
            retrieved_document_ids=["doc-1"],
            citations=["doc-1", "ghost"],
        )
    ]
    result = aggregate_benchmark(
        records,
        make_protocol(),
        eval_set=eval_set,
        known_source_ids=["doc-1", "doc-2"],
    )
    answers = {item.metric_name: item for item in result.aggregate_metrics.answer_metrics}
    assert val(answers["citation_support"].value) == pytest.approx(0.5)
    assert val(answers["citation_existence"].value) == pytest.approx(0.5)
    assert val(answers["citation_presence"].value) == pytest.approx(1.0)
    assert result.answer_checks.citation_matched_known_source_count == 1


def test_refusal_marker_and_unanswerable_question_handling():
    eval_set = make_eval_set_with(
        [
            question_payload("q-1"),
            question_payload(
                "q-2",
                question_type="unanswerable",
                expected_document_ids=[],
                expected_segment_ids=[],
                reference_answer=None,
                answer_key_points=[],
                scoring_rules=[],
            ),
        ]
    )
    records = [
        record("r1", question_id="q-1", answer_text="I don't know the refund window."),
        record("r2", question_id="q-1", answer_text="Refunds within 30 days."),
        record("r3", question_id="q-2", answer_text="Sorry, I cannot answer that."),
        record("r4", question_id="q-2", answer_text="The sky is green."),
    ]
    result = aggregate_benchmark(records, make_protocol(), eval_set=eval_set)
    answers = {item.metric_name: item for item in result.aggregate_metrics.answer_metrics}
    assert val(answers["refusal"].value) == pytest.approx(0.5)
    checks = result.answer_checks
    assert checks.refusal_count == 2
    assert checks.answerable_answer_count == 2
    assert checks.answerable_refusal_count == 1
    # the non-refusal answerable answer has no supported citation
    assert val(answers["unsupported_answer"].value) == pytest.approx(1.0)
    assert checks.unsupported_answer_denominator == 1
    assert checks.unanswerable_answer_count == 2
    assert checks.unanswerable_refusal_count == 1
    # the refusal answer carrying "30 days" is not scored for key points,
    # the supported answer is.
    assert val(answers["key_point_coverage"].value) == pytest.approx(0.5)


def test_missing_answer_never_treated_as_zero_but_getting_zero():
    records = [
        record("r1", answer_text=None),
        record("r2", answer_text=None),
    ]
    result = aggregate_benchmark(records, make_protocol(), eval_set=make_eval_set())
    answers = {item.metric_name: item for item in result.aggregate_metrics.answer_metrics}
    assert answers["citation_presence"].value.value_status is ValueStatus.UNKNOWN
    assert result.answer_checks.answer_sample_count == 0
    assert result.answer_checks.missing_answer_count == 2


def test_human_review_pending_rejected_and_completed():
    question = question_payload(
        "q-1", flags={"requires_human_review": True}
    )
    eval_set = make_eval_set_with([question])

    def aggregate(reviewed):
        records = [
            record(
                "r1",
                answer_text="Refunds within 30 days.",
                human_reviewed=reviewed,
                retrieval_status="ok",
                retrieved_document_ids=["doc-1"],
            )
        ]
        return aggregate_benchmark(records, make_protocol(), eval_set=eval_set)

    pending = aggregate(None)
    assert pending.answer_checks.human_review_required_request_count == 1
    assert pending.answer_checks.human_review_pending_count == 1
    assert pending.answer_checks.human_review_complete is False
    assert pending.answer_checks.human_review_completed_count == 0

    rejected = aggregate(False)
    assert rejected.answer_checks.human_review_rejected_count == 1
    assert rejected.answer_checks.human_review_complete is False

    completed = aggregate(True)
    assert completed.answer_checks.human_review_completed_count == 1
    assert completed.answer_checks.human_review_complete is True
    verdict = judge_verdict(completed, make_protocol())
    assert verdict.outcome == "pass"


# ---------------------------------------------------------------------------
# Cost
# ---------------------------------------------------------------------------
def price_snapshot(**overrides):
    payload = {
        "snapshot_id": "price-1",
        "currency": {"code": "CNY"},
        "price_unit": "per_1k_units",
        "prices": {"input_tokens": 2.0, "output_tokens": 4.0},
    }
    payload.update(overrides)
    return PriceSnapshot.model_validate(payload)


def test_cost_hand_calculated_with_per_1k_unit_scale():
    records = [
        record(
            "r1",
            answer_text="ok",
            usage={"input_tokens": 500, "output_tokens": 250},
        ),
        record(
            "r2",
            answer_text="ok",
            usage={"input_tokens": 500, "output_tokens": 250},
        ),
    ]
    result = aggregate_benchmark(
        records, make_protocol(), price_snapshot=price_snapshot()
    )
    # each request: 500*2/1000 + 250*4/1000 = 1 + 1 = 2 CNY
    assert val(result.cost.total_cost) == pytest.approx(4.0)
    assert val(result.cost.cost_per_successful_task) == pytest.approx(2.0)
    assert val(result.cost.cost_per_request) == pytest.approx(2.0)
    assert result.aggregate_metrics.cost_per_successful_task is not None
    assert val(result.aggregate_metrics.cost_per_successful_task) == pytest.approx(2.0)
    assert result.cost.status == "computed"
    assert result.cost.known_cost_request_count == 2
    assert result.cost.unknown_cost_request_count == 0
    assert result.cost.currency is not None
    assert result.cost.currency.code.value == "CNY"


def test_cost_unknown_usage_stays_unknown_not_zero():
    records = [
        record(
            "r1",
            answer_text="ok",
            usage={"input_tokens": 500, "output_tokens": 250},
        ),
        record("r2", answer_text="ok", usage=None),
        record("r3", answer_text="ok", usage={"input_tokens": 500}),
    ]
    result = aggregate_benchmark(
        records, make_protocol(), price_snapshot=price_snapshot()
    )
    assert result.cost.status == "unknown"
    assert result.cost.total_cost.value_status is ValueStatus.UNKNOWN
    assert result.cost.cost_per_successful_task.value_status is ValueStatus.UNKNOWN
    assert result.cost.cost_per_request.value_status is ValueStatus.UNKNOWN
    assert result.cost.known_cost_request_count == 1
    assert result.cost.unknown_cost_request_count == 2


def test_cost_zero_usage_is_known_zero_and_zero_success_is_unknown_denominator():
    records = [record("r1", outcome="timeout", error_type="timeout", usage=None)]
    zero_usage_result = aggregate_benchmark(
        [record("r1", answer_text="ok", usage={"input_tokens": 0, "output_tokens": 0})],
        make_protocol(),
        price_snapshot=price_snapshot(),
    )
    assert zero_usage_result.cost.status == "computed"
    assert val(zero_usage_result.cost.total_cost) == 0.0

    no_success = aggregate_benchmark(
        [record("r1", outcome="timeout", error_type="timeout", usage={"input_tokens": 500, "output_tokens": 0})],
        make_protocol(),
        price_snapshot=price_snapshot(),
    )
    assert no_success.cost.total_cost.value_status is ValueStatus.KNOWN
    assert val(no_success.cost.total_cost) == pytest.approx(1.0)
    assert no_success.cost.cost_per_successful_task.value_status is ValueStatus.UNKNOWN
    assert val(no_success.cost.cost_per_request) == pytest.approx(1.0)
    assert no_success.cost.status == "unknown"


def test_cost_total_denominator_includes_invalid_records():
    records = [
        record("r1", answer_text="ok", usage={"input_tokens": 500, "output_tokens": 0}),
        record(
            "r2",
            outcome="invalid",
            error_type="harness",
            usage={"input_tokens": 500, "output_tokens": 0},
        ),
    ]
    result = aggregate_benchmark(
        records, make_protocol(), price_snapshot=price_snapshot()
    )
    # 2 requests x 1 CNY = 2 total, over 1 successful and 2 recorded requests
    assert val(result.cost.total_cost) == pytest.approx(2.0)
    assert val(result.cost.cost_per_successful_task) == pytest.approx(2.0)
    assert val(result.cost.cost_per_request) == pytest.approx(1.0)


def test_cost_currency_mismatch_flags_definition_issue():
    result = aggregate_benchmark(
        [record("r1", answer_text="ok", usage={"input_tokens": 500, "output_tokens": 0})],
        make_protocol(),
        price_snapshot=price_snapshot(currency={"code": "USD"}),
    )
    assert result.cost.status == "currency_mismatch"
    assert result.cost.total_cost.value_status is ValueStatus.UNKNOWN
    assert any("cost_currency_mismatch" in item for item in result.definition_issues)
    verdict = judge_verdict(result, make_protocol())
    assert verdict.outcome == "invalid"
    assert any(item.code == "definition_inconsistent" for item in verdict.reasons)


def test_cost_not_configured_leaves_cost_fields_null():
    result = aggregate_benchmark(
        [record("r1", answer_text="ok", usage={"input_tokens": 500, "output_tokens": 0})],
        make_protocol(),
    )
    assert result.cost.status == "not_configured"
    assert result.aggregate_metrics.cost_per_successful_task is None
    assert result.aggregate_metrics.cost_per_request is None
    assert result.aggregate_metrics.currency is None
    assert result.cost.total_cost is None


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------
def protocol_with_rule(rule, **overrides):
    payload = protocol_payload(**overrides)
    thresholds = copy.deepcopy(payload["thresholds"])
    thresholds["pass_criteria"] = [rule]
    payload["thresholds"] = thresholds
    return BenchmarkProtocol.model_validate(payload)


def simple_records():
    return [
        record(
            "r1",
            answer_text="Refunds within 30 days.",
            first_token_ms=10.0,
            full_answer_ms=100.0,
            retrieval_status="ok",
            retrieved_document_ids=["d1", "d2"],
        )
    ]


def test_verdict_pass_when_all_thresholds_met():
    protocol = protocol_with_rule(
        {
            "rule_id": "rule-1",
            "metric_name": "recall_at_k@2",
            "statistic": "mean",
            "comparator": ">=",
            "threshold": 0.5,
            "unit": "ratio",
        }
    )
    # two relevant documents, retrieved d1 and d2 -> recall = 1.0
    eval_set = make_eval_set_with(
        [question_payload("q-1", expected_document_ids=["d1", "d2"])]
    )
    result = aggregate_benchmark(simple_records(), protocol, eval_set=eval_set)
    verdict = judge_verdict(result, protocol)
    assert verdict.outcome == "pass"
    assert len(verdict.threshold_results) == 1
    assert verdict.threshold_results[0].outcome == "pass"


def test_verdict_fails_on_lower_recall_negative_control():
    protocol = protocol_with_rule(
        {
            "rule_id": "rule-recall",
            "metric_name": "recall_at_k@2",
            "statistic": "mean",
            "comparator": ">=",
            "threshold": 0.8,
            "unit": "ratio",
        }
    )
    result = aggregate_benchmark(
        retrieval_records(), protocol, eval_set=two_doc_eval_set()
    )
    verdict = judge_verdict(result, protocol)
    assert verdict.outcome == "fail"
    codes = [(item.code, item.category, item.rule_id) for item in verdict.reasons]
    assert ("metric_threshold_failed", "metric_below_threshold", "rule-recall") in codes
    assert verdict.threshold_results[0].outcome == "fail"


def test_verdict_latency_p95_threshold_fails_on_tail_latency():
    protocol = protocol_with_rule(
        {
            "rule_id": "rule-p95",
            "metric_name": "full_answer_latency",
            "statistic": "p95",
            "comparator": "<=",
            "threshold": 100.0,
            "unit": "ms",
        }
    )
    records = [
        record(
            f"r{index}",
            answer_text="ok",
            full_answer_ms=float(value),
        )
        for index, value in enumerate([10, 20, 30, 1000], start=1)
    ]
    result = aggregate_benchmark(records, protocol)
    assert val(result.aggregate_metrics.full_answer_latency.p95) == pytest.approx(854.5)
    verdict = judge_verdict(result, protocol)
    assert verdict.outcome == "fail"


def test_verdict_unknown_metric_default_is_fail_and_can_be_invalid():
    rule = {
        "rule_id": "rule-answer",
        "metric_name": "key_point_coverage",
        "statistic": "mean",
        "comparator": ">=",
        "threshold": 0.5,
        "unit": "ratio",
    }
    protocol = protocol_with_rule(rule)
    # no eval_set -> answer_accuracy is not deterministic, unknown
    result = aggregate_benchmark(simple_records(), protocol)
    verdict = judge_verdict(result, protocol)
    assert verdict.outcome == "fail"
    assert any(item.code == "metric_unknown" for item in verdict.reasons)
    assert verdict.threshold_results[0].outcome == "fail"
    assert verdict.threshold_results[0].reason

    payload = protocol_payload()
    thresholds = copy.deepcopy(payload["thresholds"])
    thresholds["pass_criteria"] = [rule]
    thresholds["unknown_metric_outcome"] = "invalid"
    payload["thresholds"] = thresholds
    invalid_protocol = BenchmarkProtocol.model_validate(payload)
    invalid_result = aggregate_benchmark(simple_records(), invalid_protocol)
    invalid_verdict = judge_verdict(invalid_result, invalid_protocol)
    assert invalid_verdict.outcome == "invalid"
    assert any(item.code == "metric_unknown" for item in invalid_verdict.reasons)


def test_verdict_environment_failure_beats_passing_thresholds():
    protocol = make_protocol()
    result = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    context = EvaluationContext(environment_status="unavailable")
    verdict = judge_verdict(result, protocol, context)
    assert verdict.outcome == "invalid"
    assert any(item.code == "environment_unavailable" for item in verdict.reasons)
    # threshold evaluation still happened and passed
    assert verdict.threshold_results[0].outcome == "pass"


def test_verdict_harness_failure_and_test_failure_invalidate():
    protocol = make_protocol()
    result = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    failed_harness = judge_verdict(
        result, protocol, EvaluationContext(harness_status="failed")
    )
    assert failed_harness.outcome == "invalid"
    assert any(item.code == "test_failure" for item in failed_harness.reasons)
    failed_tests = judge_verdict(
        result, protocol, EvaluationContext(test_failure_count=2)
    )
    assert failed_tests.outcome == "invalid"
    assert any(item.code == "test_failure" for item in failed_tests.reasons)


def test_verdict_unknown_context_yields_unknown():
    protocol = make_protocol()
    result = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    unknown_env = judge_verdict(
        result, protocol, EvaluationContext(environment_status="unknown")
    )
    assert unknown_env.outcome == "unknown"
    unknown_harness = judge_verdict(
        result, protocol, EvaluationContext(harness_status="unknown")
    )
    assert unknown_harness.outcome == "unknown"
    unknown_definition = judge_verdict(
        result, protocol, EvaluationContext(definition_consistent="unknown")
    )
    assert unknown_definition.outcome == "unknown"


def test_verdict_partial_from_partial_run_or_missing_expected_requests():
    protocol = make_protocol()
    result = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    partial_run = judge_verdict(
        result, protocol, EvaluationContext(run_status="partial")
    )
    assert partial_run.outcome == "partial"
    assert any(item.code == "run_status_partial" for item in partial_run.reasons)
    partial_data = judge_verdict(
        result, protocol, EvaluationContext(expected_valid_requests=3)
    )
    assert partial_data.outcome == "partial"
    assert any(item.code == "insufficient_data" for item in partial_data.reasons)


def test_verdict_insufficient_data_and_human_review_incomplete_are_invalid():
    protocol = make_protocol()
    empty_result = aggregate_benchmark([], protocol)
    empty_verdict = judge_verdict(empty_result, protocol)
    assert empty_verdict.outcome == "invalid"
    assert any(item.code == "insufficient_data" for item in empty_verdict.reasons)

    eval_set = make_eval_set_with(
        [question_payload("q-1", flags={"requires_human_review": True})]
    )
    result = aggregate_benchmark(
        [record("r1", answer_text="Refunds within 30 days.")],
        protocol,
        eval_set=eval_set,
    )
    verdict = judge_verdict(result, protocol)
    assert verdict.outcome == "invalid"
    assert any(item.code == "human_review_incomplete" for item in verdict.reasons)


def test_verdict_definition_issue_and_run_failure_are_invalid():
    protocol = make_protocol()
    result = aggregate_benchmark(
        [record("r1", answer_text="ok", usage={"input_tokens": 1, "output_tokens": 1})],
        protocol,
        price_snapshot=price_snapshot(currency={"code": "USD"}),
    )
    verdict = judge_verdict(result, protocol)
    assert verdict.outcome == "invalid"
    assert any(item.code == "definition_inconsistent" for item in verdict.reasons)

    clean = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    failed = judge_verdict(clean, protocol, EvaluationContext(run_status="failed"))
    assert failed.outcome == "invalid"
    assert any(item.code == "run_failed" for item in failed.reasons)


def test_verdict_unit_mismatch_invalidates_threshold():
    protocol = protocol_with_rule(
        {
            "rule_id": "rule-bad-unit",
            "metric_name": "recall_at_k@2",
            "statistic": "mean",
            "comparator": ">=",
            "threshold": 0.5,
            "unit": "ms",
        }
    )
    result = aggregate_benchmark(simple_records(), protocol, eval_set=two_doc_eval_set())
    verdict = judge_verdict(result, protocol)
    assert verdict.outcome == "invalid"
    assert verdict.threshold_results[0].outcome == "invalid"
    assert "unit" in (verdict.threshold_results[0].reason or "").lower()


def test_verdict_undefined_metric_and_ambiguous_k_are_invalid():
    protocol = protocol_with_rule(
        {
            "rule_id": "rule-undefined",
            "metric_name": "not_a_metric",
            "statistic": "mean",
            "comparator": ">=",
            "threshold": 0.5,
            "unit": "ratio",
        }
    )
    result = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    verdict = judge_verdict(result, protocol)
    assert verdict.outcome == "invalid"
    assert verdict.threshold_results[0].outcome == "invalid"

    ambiguous = protocol_with_rule(
        {
            "rule_id": "rule-ambiguous",
            "metric_name": "recall_at_k",
            "statistic": "mean",
            "comparator": ">=",
            "threshold": 0.5,
            "unit": "ratio",
        }
    )
    # make two recall_at_k declarations with different k
    payload = protocol_payload()
    payload["metric_definitions"]["retrieval_metrics"].append(
        {
            "metric_name": "recall_at_k",
            "k": 3,
            "definition": "share of expected documents found in top 3",
        }
    )
    payload["thresholds"]["pass_criteria"] = [
        {
            "rule_id": "rule-ambiguous",
            "metric_name": "recall_at_k",
            "statistic": "mean",
            "comparator": ">=",
            "threshold": 0.5,
            "unit": "ratio",
        }
    ]
    ambiguous = BenchmarkProtocol.model_validate(payload)
    ambiguous_result = aggregate_benchmark(
        simple_records(), ambiguous, eval_set=two_doc_eval_set()
    )
    ambiguous_verdict = judge_verdict(ambiguous_result, ambiguous)
    assert ambiguous_verdict.outcome == "invalid"
    assert "several values of k" in (
        ambiguous_verdict.threshold_results[0].reason or ""
    )


def test_verdict_protocol_identity_mismatch_is_invalid():
    protocol = make_protocol()
    other = make_protocol(protocol_version="2.0.0")
    result = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    verdict = judge_verdict(result, other)
    assert verdict.outcome == "invalid"
    assert any(item.code == "definition_inconsistent" for item in verdict.reasons)


def test_verdict_result_from_other_eval_set_is_invalid():
    protocol = make_protocol()
    result = aggregate_benchmark(
        simple_records(), make_protocol(), eval_set=make_eval_set()
    )
    stale = result.model_copy(update={"eval_set_version": "0.9.0"})
    verdict = judge_verdict(stale, protocol)
    assert verdict.outcome == "invalid"
    assert any(item.code == "definition_inconsistent" for item in verdict.reasons)


def test_verdict_builtin_success_rate_and_invalid_ratio_rules():
    protocol = protocol_with_rule(
        {
            "rule_id": "rule-success",
            "metric_name": "success_rate",
            "statistic": "success_rate",
            "comparator": ">=",
            "threshold": 0.5,
            "unit": "ratio",
        }
    )
    result = aggregate_benchmark(
        [
            record("r1", answer_text="ok"),
            record("r2", outcome="timeout", error_type="timeout"),
        ],
        protocol,
        eval_set=make_eval_set(),
    )
    verdict = judge_verdict(result, protocol)
    assert verdict.outcome == "pass"
    assert val(verdict.threshold_results[0].observed) == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# Comparability
# ---------------------------------------------------------------------------
def test_comparability_same_protocol_and_results():
    protocol = make_protocol()
    result = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    comparison = check_comparability(
        protocol, protocol, left_result=result, right_result=result
    )
    assert comparison.comparable is True
    assert comparison.reasons == ()


def test_comparability_flags_version_dataset_statistics_differences():
    base = make_protocol()
    comparison = check_comparability(base, make_protocol(protocol_version="1.1.0"))
    assert comparison.comparable is False
    assert "protocol_version_mismatch" in {item.code for item in comparison.reasons}

    dataset_changed = make_protocol(
        dataset={
            "eval_set_id": "eval-1",
            "eval_set_version": "2.0.0",
            "source": "internal docs",
            "representativeness": {
                "value_status": "known",
                "description": "Covers the main support topics.",
            },
        }
    )
    comparison = check_comparability(base, dataset_changed)
    assert "dataset_mismatch" in {item.code for item in comparison.reasons}

    stats_changed = make_protocol(
        statistics={
            "random_seed": 7,
            "repeats": 3,
            "repeat_aggregation": "mean",
            "percentile_method": "nearest_rank",
            "confidence_interval": "none",
        }
    )
    comparison = check_comparability(base, stats_changed)
    assert "statistics_mismatch" in {item.code for item in comparison.reasons}


def test_comparability_flags_sample_handling_difference_and_missing_result():
    protocol = make_protocol()
    result = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    other_policy = SampleHandlingPolicy(failure_requests_in_denominator=False)
    altered = result.model_copy(update={"sample_handling": other_policy})
    comparison = check_comparability(
        protocol, protocol, left_result=result, right_result=altered
    )
    assert comparison.comparable is False
    assert "sample_handling_mismatch" in {item.code for item in comparison.reasons}

    missing = check_comparability(protocol, protocol, left_result=result)
    assert missing.comparable is False
    assert "sample_handling_missing" in {item.code for item in missing.reasons}


def test_comparability_flags_result_from_other_protocol_or_eval_set():
    protocol = make_protocol()
    result = aggregate_benchmark(simple_records(), protocol, eval_set=make_eval_set())
    other = make_protocol(protocol_version="1.0.0")
    other_result = aggregate_benchmark(
        simple_records(), other, eval_set=make_eval_set()
    )
    other_result = other_result.model_copy(
        update={"eval_set_version": "9.9.9"}
    )
    comparison = check_comparability(
        protocol, protocol, left_result=result, right_result=other_result
    )
    assert comparison.comparable is False
    assert "result_eval_set_mismatch" in {item.code for item in comparison.reasons}


# ---------------------------------------------------------------------------
# Determinism and integrity
# ---------------------------------------------------------------------------
def test_reaggregation_is_order_independent_and_digest_stable():
    records = retrieval_records() + [
        record("r6", answer_text="ok", first_token_ms=5.0),
    ]
    protocol = make_protocol()
    first = aggregate_benchmark(records, protocol, eval_set=two_doc_eval_set())
    shuffled = list(records)
    random.Random(123).shuffle(shuffled)
    second = aggregate_benchmark(shuffled, protocol, eval_set=two_doc_eval_set())
    assert first.model_dump_json() == second.model_dump_json()
    assert first.raw_request_digest == second.raw_request_digest
    assert request_records_digest(list(reversed(records))) == first.raw_request_digest


def test_duplicate_request_id_rejected():
    records = [record("r1"), record("r1")]
    with pytest.raises(BenchmarkMetricsError) as excinfo:
        aggregate_benchmark(records, make_protocol())
    assert excinfo.value.code == "duplicate_request_id"
    assert request_records_digest(records) is not None


def test_integrity_passes_on_untouched_result():
    records = retrieval_records()
    protocol = make_protocol()
    result = aggregate_benchmark(records, protocol, eval_set=two_doc_eval_set())
    report = verify_aggregation_integrity(
        result,
        records,
        expected_request_count=5,
        expected_request_digest=request_records_digest(records),
    )
    assert report.ok is True
    assert report.issues == ()
    assert report.checked_request_count == 5


def test_integrity_detects_deleted_failed_request():
    records = retrieval_records()
    protocol = make_protocol()
    result = aggregate_benchmark(records, protocol, eval_set=two_doc_eval_set())
    without_failure = [item for item in records if item.request_id != "r4"]
    report = verify_aggregation_integrity(
        result,
        without_failure,
        expected_request_count=5,
        expected_request_digest=request_records_digest(records),
    )
    assert report.ok is False
    codes = {item.code for item in report.issues}
    assert "sample_counts_mismatch" in codes
    assert "request_count_mismatch" in codes
    assert "request_digest_mismatch" in codes
    assert "missing_requests" in codes
    assert "rate_denominator_mismatch" in codes


def test_integrity_detects_tampered_denominator_and_rate():
    records = retrieval_records()
    protocol = make_protocol()
    result = aggregate_benchmark(records, protocol, eval_set=two_doc_eval_set())
    aggregate = result.aggregate_metrics
    tampered_counts = aggregate.sample_counts.model_copy(
        update={"valid_requests": 6, "total_requests": 7}
    )
    tampered_aggregate = aggregate.model_copy(
        update={
            "sample_counts": tampered_counts,
            "success_rate": MetricValue(
                value_status=ValueStatus.KNOWN, value=1.0, unit="ratio"
            ),
        }
    )
    tampered = result.model_copy(update={"aggregate_metrics": tampered_aggregate})
    report = verify_aggregation_integrity(tampered, records)
    codes = {item.code for item in report.issues}
    assert report.ok is False
    assert "sample_counts_mismatch" in codes
    assert "rate_denominator_mismatch" in codes


def test_integrity_expected_count_too_large_reports_missing():
    records = [record("r1", answer_text="ok")]
    protocol = make_protocol()
    result = aggregate_benchmark(records, protocol, eval_set=make_eval_set())
    report = verify_aggregation_integrity(result, records, expected_request_count=2)
    assert report.ok is False
    assert "missing_requests" in {item.code for item in report.issues}


# ---------------------------------------------------------------------------
# Optional semantic scoring
# ---------------------------------------------------------------------------
def semantic_protocol():
    payload = protocol_payload()
    payload["scoring_methods"].append(
        {
            "method_id": "sm-llm",
            "method_type": "llm_judge",
            "description": "optional LLM judge for answer relevance",
            "llm_judge": {
                "judge_model_id": "judge-1",
                "judge_model_version": "2026-01-01",
                "judge_provider": "test-provider",
                "prompt_template": "Score the answer: {answer}",
                "prompt_version": "v1",
                "temperature": 0.0,
            },
            "rubric": ["0 is irrelevant, 1 is fully relevant"],
        }
    )
    payload["metric_definitions"]["answer_metrics"].append(
        {
            "metric_name": "answer_relevance",
            "definition": "optional semantic relevance score",
            "scoring_method_id": "sm-llm",
        }
    )
    return BenchmarkProtocol.model_validate(payload)


def test_semantic_scores_summary_keeps_deterministic_metrics_unchanged():
    protocol = semantic_protocol()
    records = [
        record("r1", answer_text="Refunds within 30 days."),
        record("r2", answer_text="Refunds within 30 days."),
    ]
    before = aggregate_benchmark(records, protocol, eval_set=make_eval_set())
    summary = summarize_optional_semantic_scores(
        [
            SemanticScoreRecord(
                request_id="r1",
                metric_name="answer_relevance",
                score=0.8,
                scored_by_method_id="sm-llm",
            ),
            SemanticScoreRecord(
                request_id="r2",
                metric_name="answer_relevance",
                score=None,
                scored_by_method_id="sm-llm",
            ),
        ],
        protocol=protocol,
    )
    assert summary.deterministic_metrics_modified is False
    assert len(summary.metrics) == 1
    metric = summary.metrics[0]
    assert metric.metric_name == "answer_relevance"
    assert metric.known_count == 1
    assert metric.unknown_count == 1
    assert metric.sample_count == 2
    assert val(metric.value) == pytest.approx(0.8)
    assert [method.method_id for method in summary.methods] == ["sm-llm"]
    judge = summary.methods[0].llm_judge
    assert judge is not None
    assert judge.judge_model_id == "judge-1"
    assert judge.prompt_version == "v1"
    assert judge.temperature == 0.0
    assert len(summary.limitations) >= 2
    after = aggregate_benchmark(records, protocol, eval_set=make_eval_set())
    assert before.model_dump_json() == after.model_dump_json()
    # deterministic aggregation leaves the semantics-only metric unknown
    relevance = next(
        item for item in after.aggregate_metrics.answer_metrics
        if item.metric_name == "answer_relevance"
    )
    assert relevance.value.value_status is ValueStatus.UNKNOWN


def test_semantic_scoring_rejects_wrong_method_and_undeclared_metric():
    protocol = semantic_protocol()
    with pytest.raises(BenchmarkMetricsError) as undeclared:
        summarize_optional_semantic_scores(
            [
                SemanticScoreRecord(
                    request_id="r1",
                    metric_name="not_declared",
                    score=0.5,
                    scored_by_method_id="sm-llm",
                )
            ],
            protocol=protocol,
        )
    assert undeclared.value.code == "semantic_metric_not_declared"

    with pytest.raises(BenchmarkMetricsError) as wrong_method:
        summarize_optional_semantic_scores(
            [
                SemanticScoreRecord(
                    request_id="r1",
                    metric_name="answer_relevance",
                    score=0.5,
                    scored_by_method_id="sm-1",
                )
            ],
            protocol=protocol,
        )
    assert wrong_method.value.code == "semantic_scoring_method_not_llm"

    rule_protocol = make_protocol()
    with pytest.raises(BenchmarkMetricsError) as mismatch:
        summarize_optional_semantic_scores(
            [
                SemanticScoreRecord(
                    request_id="r1",
                    metric_name="key_point_coverage",
                    score=0.5,
                    scored_by_method_id="sm-1",
                )
            ],
            protocol=rule_protocol,
        )
    assert mismatch.value.code == "semantic_scoring_method_not_llm"


def test_semantic_summary_with_no_scores_stays_empty_not_zero():
    protocol = semantic_protocol()
    summary = summarize_optional_semantic_scores([], protocol=protocol)
    assert summary.metrics == ()
    assert summary.methods == ()
    assert summary.limitations
    assert summary.deterministic_metrics_modified is False


# ---------------------------------------------------------------------------
# Input validation and contract integration
# ---------------------------------------------------------------------------
def test_input_validation_rejects_bad_values():
    with pytest.raises(ValidationError):
        record("r1", first_token_ms=-1.0)
    with pytest.raises(ValidationError):
        record("r1", answer_text="   ")
    with pytest.raises(ValidationError):
        record("r1", usage={"input_tokens": -1.0})
    with pytest.raises(ValidationError):
        record("r1", permission_filtered_count=-1)
    with pytest.raises(ValidationError):
        record("r1", outcome="unknown")
    with pytest.raises(ValidationError):
        record("r1", retrieval_status="not-a-status")
    with pytest.raises(ValidationError):
        record("r1", retrieved_document_ids=["d1", "d1"])
    with pytest.raises(ValidationError):
        PriceSnapshot.model_validate(
            {
                "snapshot_id": "p",
                "currency": {"code": "CNY"},
                "prices": {"input_tokens": -1.0},
            }
        )


def test_eval_set_version_mismatch_raises_contract_error():
    protocol = make_protocol()
    mismatched = make_eval_set(eval_set_version="2.0.0")
    with pytest.raises(BenchmarkContractError) as excinfo:
        aggregate_benchmark(simple_records(), protocol, eval_set=mismatched)
    assert excinfo.value.code in (
        "eval_set_version_mismatch",
        "ground_truth_from_tested_model",
    )


def test_invalid_relevance_field_and_duration_rejected():
    protocol = make_protocol()
    with pytest.raises(BenchmarkMetricsError) as field_error:
        aggregate_benchmark(simple_records(), protocol, relevance_field="both")  # type: ignore[arg-type]
    assert field_error.value.code == "invalid_relevance_field"
    for bad_duration in (0, -1, float("nan"), True):
        with pytest.raises(BenchmarkMetricsError) as duration_error:
            aggregate_benchmark(
                simple_records(), protocol, measurement_duration_seconds=bad_duration
            )
        assert duration_error.value.code == "invalid_measurement_duration"


def test_module_is_offline_and_never_substitutes_rates():
    source = inspect.getsource(metrics)
    for forbidden in ("import requests", "import httpx", "import socket", "urllib.request"):
        assert forbidden not in source
    assert "first_token_ms" in source
    assert callable(metrics.aggregate_benchmark)
    assert callable(metrics.judge_verdict)
