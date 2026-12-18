"""Stage-7 contract tests: protocol, evaluation set, run and calibration models.

Covers valid / invalid / missing / version-mismatch / unit-mismatch cases and
the read-only loaders in :mod:`app.services.benchmark_contracts`.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.benchmark import (
    AggregateMetrics,
    BenchmarkProtocol,
    BenchmarkRun,
    CalibrationLedger,
    CalibrationRecord,
    ConditionCheck,
    EvalSet,
    EstimateValue,
    GroundTruthOrigin,
    LatencySummary,
    MeasurementOrigin,
    MetricToEstimateMapping,
    MetricValue,
)
from app.schemas.benchmark import (
    export_benchmark_protocol_schema,
    export_benchmark_run_schema,
    export_calibration_schema,
    export_eval_set_schema,
)
from app.services.benchmark_contracts import (
    BenchmarkContractError,
    eval_set_content_digest,
    evaluate_condition_checks,
    load_calibration_ledger,
    load_eval_set,
    load_metric_mapping,
    load_protocol,
    resolve_protocol_field,
    validate_calibration_ledger_against_mapping,
    validate_calibration_record_against_mapping,
    validate_eval_set_against_protocol,
    validate_eval_set_document,
    validate_metric_mapping_document,
    validate_protocol_document,
    validate_run_against_protocol,
    validate_run_document,
    validate_run_manifest_against_protocol,
)


# ---------------------------------------------------------------------------
# Payload builders
# ---------------------------------------------------------------------------
def metric(value=0.5, unit="ratio", status="known"):
    if status == "unknown":
        return {"value_status": "unknown", "value": value, "unit": unit}
    return {"value_status": "known", "value": value, "unit": unit}


def candidate_payload(candidate_id="cand-1", model_id="model-a"):
    return {
        "candidate_id": candidate_id,
        "display_name": f"Candidate {candidate_id}",
        "measurement_scope": "end_to_end",
        "generation_model": {"model_id": model_id, "provider": "test-provider"},
        "embedding_model": {"model_id": "embed-1", "provider": "test-provider"},
        "vector_store": {"store_type": "local_faiss"},
        "deployment": {"deployment_mode": "local"},
    }


def environment_payload():
    return {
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
    }


def protocol_payload():
    return {
        "protocol_id": "proto-1",
        "protocol_version": "1.0.0",
        "title": "Stage 7 PoC protocol",
        "objective": "Measure retrieval and answer quality on the internal docs set.",
        "scope_in": ["internal docs QA", "single-run latency"],
        "scope_out": ["multi-tenant scale"],
        "candidates": [candidate_payload()],
        "dataset": {
            "eval_set_id": "eval-1",
            "eval_set_version": "1.0.0",
            "source": "internal docs",
            "representativeness": {
                "value_status": "known",
                "description": "Covers the main support topics.",
            },
        },
        "environment": environment_payload(),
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
                    "k": 5,
                    "definition": "share of expected segments found in top 5",
                }
            ],
            "answer_metrics": [
                {
                    "metric_name": "answer_accuracy",
                    "definition": "key-point coverage ratio of the answer",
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
                "description": "key point matching against the reference answer",
                "rubric": ["must mention the refund window"],
            }
        ],
        "thresholds": {
            "pass_criteria": [
                {
                    "rule_id": "rule-1",
                    "metric_name": "recall_at_k",
                    "statistic": "mean",
                    "comparator": ">=",
                    "threshold": 0.8,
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


def llm_judge_payload(model_id="judge-1"):
    return {
        "judge_model_id": model_id,
        "judge_model_version": "2026-01-01",
        "judge_provider": "test-provider",
        "prompt_template": "Score the answer against the key points: {answer}",
        "prompt_version": "v1",
        "temperature": 0.0,
    }


def eval_question_payload(question_id="q-1"):
    return {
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
        "synonyms": ["refund period", "return window"],
        "scoring_rules": [
            {
                "rule_id": "qr-1",
                "rule_type": "key_point_match",
                "description": "all required key points must be present",
                "scoring_method_id": "sm-1",
            }
        ],
        "flags": {},
        "source": {"source_type": "sme", "source_reference": "SME interview 2026-12"},
        "desensitization_status": "not_applicable",
        "ground_truth_origin": "domain_expert",
        "tags": ["refund"],
    }


def eval_set_payload():
    return {
        "eval_set_id": "eval-1",
        "eval_set_version": "1.0.0",
        "title": "Stage 7 internal docs eval set",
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
        "questions": [eval_question_payload()],
    }


def mapping_payload():
    return {
        "mapping_id": "map-1",
        "mapping_version": "1.0.0",
        "entries": [
            {
                "entry_id": "entry-1",
                "benchmark_metric": "full_answer_latency",
                "aggregate_statistic": "p95",
                "estimate_field": "candidate.full_answer_latency_p95",
                "estimate_domain": "latency",
                "source_unit": "ms",
                "estimate_unit": "ms",
                "required_conditions": [
                    {
                        "condition_id": "cond-1",
                        "protocol_field_path": "candidates[0].measurement_scope",
                        "expected": "end_to_end",
                    }
                ],
            }
        ],
    }


def observation_payload(observation_id="obs-1", latency_unit="ms", value=100.0):
    return {
        "observation_id": observation_id,
        "run_id": "run-1",
        "candidate_id": "cand-1",
        "question_id": "q-1",
        "repeat_index": 1,
        "request_index": 0,
        "trace_id": "trace-1",
        "started_at": "2026-12-16T00:00:01Z",
        "queue_latency": metric(10.0, latency_unit),
        "first_token_latency": metric(value, latency_unit),
        "full_answer_latency": metric(value + 50.0, latency_unit),
        "residency_latency": metric(value + 60.0, latency_unit),
        "outcome": "success",
        "valid": True,
        "retrieved_document_ids": ["doc-1"],
        "retrieved_segment_ids": ["seg-1"],
        "answer_text": "Refunds are accepted within 30 days.",
    }


def latency_summary(sample_count=1, value=100.0, unit="ms"):
    if sample_count == 0:
        unknown = {"value_status": "unknown", "value": None, "unit": unit}
        return {"sample_count": 0, "p50": unknown, "p95": unknown}
    return {
        "sample_count": sample_count,
        "p50": metric(value, unit),
        "p95": metric(value + 50.0, unit),
    }


def aggregate_payload():
    return {
        "sample_counts": {
            "total_requests": 1,
            "valid_requests": 1,
            "invalid_requests": 0,
            "successful_requests": 1,
            "failed_requests": 0,
            "timeout_requests": 0,
        },
        "first_token_latency": latency_summary(),
        "full_answer_latency": latency_summary(),
        "success_rate": metric(1.0, "ratio"),
        "invalid_ratio": metric(0.0, "ratio"),
    }


def run_manifest_payload(origin="external_real"):
    return {
        "run_id": "run-1",
        "protocol_id": "proto-1",
        "protocol_version": "1.0.0",
        "eval_set_id": "eval-1",
        "eval_set_version": "1.0.0",
        "candidate_id": "cand-1",
        "origin": origin,
        "probe_name": "local-simulated-probe",
        "probe_version": "1.0.0",
        "executor": "pytest",
        "started_at": "2026-12-16T00:00:00Z",
        "environment": environment_payload(),
        "random_seed": 7,
        "repeats": 3,
        "trace_id": "trace-1",
    }


def run_payload(origin="external_real"):
    return {
        "run_id": "run-1",
        "manifest": run_manifest_payload(origin=origin),
        "status": "completed",
        "outcome": "not_evaluated",
        "observations": [observation_payload()],
        "aggregate_metrics": aggregate_payload(),
        "invalid_samples": [],
        "threshold_results": [],
        "trace_id": "trace-1",
    }


def condition_check_payload(**overrides):
    check = {
        "condition_id": "cond-1",
        "protocol_field_path": "candidates[0].measurement_scope",
        "expected": "end_to_end",
        "observed": "end_to_end",
        "satisfied": True,
    }
    check.update(overrides)
    return check


def calibration_record_payload(**overrides):
    record = {
        "calibration_id": "cal-1",
        "mapping_id": "map-1",
        "mapping_version": "1.0.0",
        "entry_id": "entry-1",
        "estimate_field": "candidate.full_answer_latency_p95",
        "run_id": "run-1",
        "trace_id": "trace-1",
        "origin": "external_real",
        "previous_estimate": {
            "value_status": "known",
            "lower": 800.0,
            "upper": 1200.0,
            "unit": "ms",
        },
        "measured": metric(900.0, "ms"),
        "condition_checks": [condition_check_payload()],
        "applied": True,
        "applied_at": "2026-12-16T01:00:00Z",
        "new_estimate": {
            "value_status": "known",
            "lower": 900.0,
            "upper": 900.0,
            "unit": "ms",
        },
    }
    record.update(overrides)
    return record


def calibration_ledger_payload():
    return {
        "ledger_id": "ledger-1",
        "created_at": "2026-12-16T01:00:00Z",
        "records": [calibration_record_payload()],
    }


def _raises_code(code, func, *args, **kwargs):
    with pytest.raises(BenchmarkContractError) as excinfo:
        func(*args, **kwargs)
    assert excinfo.value.code == code
    return excinfo.value


# ---------------------------------------------------------------------------
# MetricValue / EstimateValue: unknown vs 0 vs null
# ---------------------------------------------------------------------------
class TestUnknownVersusZero:
    def test_unknown_metric_requires_null_value(self):
        value = MetricValue.model_validate(metric(None, "ratio", "unknown"))
        assert value.value_status.value == "unknown"
        assert value.value is None

    def test_unknown_metric_with_zero_value_is_rejected(self):
        with pytest.raises(ValidationError):
            MetricValue.model_validate(metric(0, "ratio", "unknown"))

    def test_known_zero_is_valid_and_distinct_from_unknown(self):
        zero = MetricValue.model_validate(metric(0.0, "ratio", "known"))
        unknown = MetricValue.model_validate(metric(None, "ratio", "unknown"))
        assert zero.value == 0.0
        assert unknown.value is None
        assert zero.value_status.value != unknown.value_status.value
        assert zero.model_dump(mode="json") != unknown.model_dump(mode="json")

    def test_known_metric_requires_value(self):
        with pytest.raises(ValidationError):
            MetricValue.model_validate(metric(None, "ratio", "known"))

    def test_metric_rejects_bool_and_non_finite(self):
        with pytest.raises(ValidationError):
            MetricValue.model_validate(metric(True, "ratio", "known"))
        with pytest.raises(ValidationError):
            MetricValue.model_validate(metric(float("nan"), "ratio", "known"))

    def test_token_count_must_be_non_negative_integer(self):
        ok = MetricValue.model_validate(metric(12, "tokens", "known"))
        assert ok.value == 12.0
        with pytest.raises(ValidationError):
            MetricValue.model_validate(metric(1.5, "tokens", "known"))
        with pytest.raises(ValidationError):
            MetricValue.model_validate(metric(-1, "tokens", "known"))

    def test_unknown_estimate_keeps_bounds_null(self):
        value = EstimateValue.model_validate(
            {"value_status": "unknown", "unit": "ms"}
        )
        assert value.lower is None and value.upper is None

    def test_unknown_estimate_with_zero_bound_is_rejected(self):
        with pytest.raises(ValidationError):
            EstimateValue.model_validate(
                {"value_status": "unknown", "lower": 0, "upper": None, "unit": "ms"}
            )

    def test_known_estimate_requires_bounds_in_order(self):
        with pytest.raises(ValidationError):
            EstimateValue.model_validate({"value_status": "known", "unit": "ms"})
        with pytest.raises(ValidationError):
            EstimateValue.model_validate(
                {"value_status": "known", "lower": 200, "upper": 100, "unit": "ms"}
            )


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------
class TestBenchmarkProtocol:
    def test_valid_protocol_round_trip(self):
        protocol = validate_protocol_document(protocol_payload())
        assert isinstance(protocol, BenchmarkProtocol)
        assert protocol.schema_version == "1.0.0"
        assert protocol.candidates[0].candidate_id == "cand-1"
        assert protocol.dataset.eval_set_id == "eval-1"
        dumped = protocol.model_dump(mode="json")
        assert BenchmarkProtocol.model_validate(dumped) == protocol

    def test_protocol_is_frozen(self):
        protocol = validate_protocol_document(protocol_payload())
        with pytest.raises(ValidationError):
            protocol.protocol_id = "other"  # type: ignore[misc]

    def test_schema_version_mismatch_is_rejected(self):
        payload = protocol_payload()
        payload["schema_version"] = "2.0.0"
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_extra_field_is_rejected(self):
        payload = protocol_payload()
        payload["unexpected"] = "value"
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_missing_required_environment_field(self):
        payload = protocol_payload()
        del payload["environment"]["os"]
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_missing_latency_definition_is_rejected(self):
        payload = protocol_payload()
        del payload["latency_definitions"]["residency"]
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_candidate_ids_must_be_unique(self):
        payload = protocol_payload()
        payload["candidates"].append(candidate_payload(candidate_id="cand-1"))
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_answer_metric_requires_declared_scoring_method(self):
        payload = protocol_payload()
        payload["metric_definitions"]["answer_metrics"][0]["scoring_method_id"] = "sm-missing"
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_cost_basis_and_unit_must_agree(self):
        payload = protocol_payload()
        payload["metric_definitions"]["cost"]["unit"] = "major_currency_per_request"
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_retrieval_metric_requires_k(self):
        payload = protocol_payload()
        del payload["metric_definitions"]["retrieval_metrics"][0]["k"]
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_llm_judge_cannot_be_the_tested_generation_model(self):
        payload = protocol_payload()
        payload["scoring_methods"] = [
            {
                "method_id": "sm-1",
                "method_type": "llm_judge",
                "description": "LLM judge",
                "llm_judge": llm_judge_payload(model_id="model-a"),
            }
        ]
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_llm_judge_record_captures_model_prompt_temperature_version(self):
        payload = protocol_payload()
        payload["scoring_methods"] = [
            {
                "method_id": "sm-1",
                "method_type": "llm_judge",
                "description": "LLM judge",
                "llm_judge": llm_judge_payload(model_id="judge-1"),
            }
        ]
        protocol = BenchmarkProtocol.model_validate(payload)
        judge = protocol.scoring_methods[0].llm_judge
        assert judge is not None
        assert judge.judge_model_id == "judge-1"
        assert judge.prompt_version == "v1"
        assert judge.temperature == 0.0

    def test_llm_judge_method_requires_config(self):
        payload = protocol_payload()
        payload["scoring_methods"] = [
            {
                "method_id": "sm-1",
                "method_type": "llm_judge",
                "description": "LLM judge without configuration",
            }
        ]
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_candidate_scope_requires_relevant_components(self):
        payload = protocol_payload()
        del payload["candidates"][0]["generation_model"]
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)

    def test_quantization_detail_only_for_other(self):
        payload = protocol_payload()
        payload["candidates"][0]["generation_model"]["quantization"] = "awq"
        payload["candidates"][0]["generation_model"]["quantization_detail"] = "awq-4bit"
        with pytest.raises(ValidationError):
            BenchmarkProtocol.model_validate(payload)


# ---------------------------------------------------------------------------
# EvalSet / EvalQuestion
# ---------------------------------------------------------------------------
class TestEvalSet:
    def test_valid_eval_set(self):
        eval_set = validate_eval_set_document(eval_set_payload())
        assert isinstance(eval_set, EvalSet)
        question = eval_set.questions[0]
        assert question.ground_truth_origin is GroundTruthOrigin.DOMAIN_EXPERT
        assert question.flags.permission_isolation_required is False

    def test_schema_version_mismatch_is_rejected(self):
        payload = eval_set_payload()
        payload["schema_version"] = "0.9.0"
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_duplicate_question_ids_are_rejected(self):
        payload = eval_set_payload()
        payload["questions"].append(eval_question_payload("q-1"))
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_missing_question_flag_block_is_required(self):
        payload = eval_set_payload()
        del payload["questions"][0]["flags"]
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_model_assisted_ground_truth_requires_human_reviewed_generator(self):
        payload = eval_set_payload()
        question = payload["questions"][0]
        question["ground_truth_origin"] = "model_assisted"
        question["ground_truth_generator"] = {
            "model_id": "assistant-1",
            "model_version": "1.0.0",
            "reviewed_by_human": True,
            "reviewer": "alice",
        }
        eval_set = EvalSet.model_validate(payload)
        assert eval_set.questions[0].ground_truth_generator.reviewed_by_human is True

    def test_model_assisted_ground_truth_without_generator_is_rejected(self):
        payload = eval_set_payload()
        payload["questions"][0]["ground_truth_origin"] = "model_assisted"
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_unreviewed_model_assisted_ground_truth_is_rejected(self):
        payload = eval_set_payload()
        question = payload["questions"][0]
        question["ground_truth_origin"] = "model_assisted"
        question["ground_truth_generator"] = {
            "model_id": "assistant-1",
            "model_version": "1.0.0",
            "reviewed_by_human": False,
            "reviewer": "alice",
        }
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_human_ground_truth_must_not_carry_generator(self):
        payload = eval_set_payload()
        payload["questions"][0]["ground_truth_generator"] = {
            "model_id": "assistant-1",
            "model_version": "1.0.0",
            "reviewed_by_human": True,
            "reviewer": "alice",
        }
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_origin_must_be_allowed_by_policy(self):
        payload = eval_set_payload()
        payload["ground_truth_policy"]["allowed_origins"] = ["human"]
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_ground_truth_policy_guards_are_always_true(self):
        payload = eval_set_payload()
        payload["ground_truth_policy"]["excludes_tested_model_generated_ground_truth"] = False
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_unanswerable_question_must_not_declare_expected_documents(self):
        payload = eval_set_payload()
        question = payload["questions"][0]
        question["question_type"] = "unanswerable"
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_permission_sensitive_question_requires_isolation_flag(self):
        payload = eval_set_payload()
        payload["questions"][0]["question_type"] = "permission_sensitive"
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)
        payload["questions"][0]["flags"] = {
            "permission_isolation_required": True,
            "unauthorized_principal_ids": ["user-b"],
            "forbidden_document_ids": ["doc-secret"],
        }
        eval_set = EvalSet.model_validate(payload)
        assert eval_set.questions[0].flags.permission_isolation_required is True

    def test_expected_documents_must_not_overlap_forbidden_documents(self):
        payload = eval_set_payload()
        payload["questions"][0]["flags"] = {
            "permission_isolation_required": True,
            "forbidden_document_ids": ["doc-1"],
        }
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)

    def test_realtime_business_requires_expected_tools(self):
        payload = eval_set_payload()
        payload["questions"][0]["question_type"] = "realtime_business"
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)
        payload["questions"][0]["flags"] = {
            "realtime_business": True,
            "expected_tool_ids": ["tool-order-status"],
        }
        eval_set = EvalSet.model_validate(payload)
        assert eval_set.questions[0].flags.realtime_business is True

    def test_answerable_question_requires_reference_or_key_points(self):
        payload = eval_set_payload()
        del payload["questions"][0]["reference_answer"]
        del payload["questions"][0]["answer_key_points"]
        with pytest.raises(ValidationError):
            EvalSet.model_validate(payload)


# ---------------------------------------------------------------------------
# Ground-truth misuse and version/digest cross-checks
# ---------------------------------------------------------------------------
class TestEvalSetAgainstProtocol:
    def test_matching_eval_set_passes(self):
        protocol = validate_protocol_document(protocol_payload())
        eval_set = validate_eval_set_document(eval_set_payload())
        validate_eval_set_against_protocol(eval_set, protocol)

    def test_id_mismatch(self):
        protocol = validate_protocol_document(protocol_payload())
        payload = eval_set_payload()
        payload["eval_set_id"] = "eval-other"
        _raises_code(
            "eval_set_id_mismatch",
            validate_eval_set_against_protocol,
            validate_eval_set_document(payload),
            protocol,
        )

    def test_version_mismatch(self):
        protocol = validate_protocol_document(protocol_payload())
        payload = eval_set_payload()
        payload["eval_set_version"] = "1.1.0"
        _raises_code(
            "eval_set_version_mismatch",
            validate_eval_set_against_protocol,
            validate_eval_set_document(payload),
            protocol,
        )

    def test_digest_mismatch(self):
        protocol = validate_protocol_document(protocol_payload())
        eval_set = validate_eval_set_document(eval_set_payload())
        payload = protocol_payload()
        payload["dataset"]["content_digest"] = "sha256:" + "0" * 64
        protocol = validate_protocol_document(payload)
        _raises_code(
            "eval_set_digest_mismatch",
            validate_eval_set_against_protocol,
            eval_set,
            protocol,
        )

    def test_digest_match_passes(self):
        eval_set = validate_eval_set_document(eval_set_payload())
        payload = protocol_payload()
        payload["dataset"]["content_digest"] = eval_set_content_digest(eval_set)
        protocol = validate_protocol_document(payload)
        validate_eval_set_against_protocol(eval_set, protocol)

    def test_ground_truth_generated_by_tested_model_is_rejected(self):
        protocol = validate_protocol_document(protocol_payload())
        payload = eval_set_payload()
        question = payload["questions"][0]
        question["ground_truth_origin"] = "model_assisted"
        question["ground_truth_generator"] = {
            "model_id": "model-a",
            "model_version": "1.0.0",
            "reviewed_by_human": True,
            "reviewer": "alice",
        }
        eval_set = validate_eval_set_document(payload)
        error = _raises_code(
            "ground_truth_from_tested_model",
            validate_eval_set_against_protocol,
            eval_set,
            protocol,
        )
        assert "model-a" in str(error)

    def test_ground_truth_generated_by_other_model_is_allowed(self):
        protocol = validate_protocol_document(protocol_payload())
        payload = eval_set_payload()
        question = payload["questions"][0]
        question["ground_truth_origin"] = "model_assisted"
        question["ground_truth_generator"] = {
            "model_id": "assistant-external",
            "model_version": "1.0.0",
            "reviewed_by_human": True,
            "reviewer": "alice",
        }
        eval_set = validate_eval_set_document(payload)
        validate_eval_set_against_protocol(eval_set, protocol)


# ---------------------------------------------------------------------------
# Run manifest / observations / aggregates
# ---------------------------------------------------------------------------
class TestBenchmarkRun:
    def test_valid_run(self):
        run = validate_run_document(run_payload())
        assert isinstance(run, BenchmarkRun)
        assert run.observations[0].valid is True
        assert run.manifest.is_official_calibration_eligible is True

    def test_simulated_run_is_never_calibration_eligible(self):
        run = validate_run_document(run_payload(origin="simulated"))
        assert run.manifest.origin is MeasurementOrigin.SIMULATED
        assert run.manifest.is_official_calibration_eligible is False

    def test_run_against_protocol_passes(self):
        protocol = validate_protocol_document(protocol_payload())
        run = validate_run_document(run_payload())
        validate_run_against_protocol(run, protocol)

    def test_manifest_protocol_version_mismatch(self):
        protocol = validate_protocol_document(protocol_payload())
        payload = run_payload()
        payload["manifest"]["protocol_version"] = "1.1.0"
        run = validate_run_document(payload)
        _raises_code(
            "protocol_version_mismatch",
            validate_run_manifest_against_protocol,
            run.manifest,
            protocol,
        )

    def test_manifest_eval_set_version_mismatch(self):
        protocol = validate_protocol_document(protocol_payload())
        payload = run_payload()
        payload["manifest"]["eval_set_version"] = "2.0.0"
        run = validate_run_document(payload)
        _raises_code(
            "eval_set_version_mismatch",
            validate_run_manifest_against_protocol,
            run.manifest,
            protocol,
        )

    def test_manifest_candidate_not_in_protocol(self):
        protocol = validate_protocol_document(protocol_payload())
        payload = run_payload()
        payload["manifest"]["candidate_id"] = "cand-unknown"
        payload["observations"][0]["candidate_id"] = "cand-unknown"
        run = validate_run_document(payload)
        _raises_code(
            "candidate_not_in_protocol",
            validate_run_manifest_against_protocol,
            run.manifest,
            protocol,
        )

    def test_manifest_seed_and_repeats_mismatch(self):
        protocol = validate_protocol_document(protocol_payload())
        payload = run_payload()
        payload["manifest"]["random_seed"] = 99
        run = validate_run_document(payload)
        _raises_code(
            "seed_mismatch",
            validate_run_manifest_against_protocol,
            run.manifest,
            protocol,
        )
        payload = run_payload()
        payload["manifest"]["repeats"] = 99
        run = validate_run_document(payload)
        _raises_code(
            "repeats_mismatch",
            validate_run_manifest_against_protocol,
            run.manifest,
            protocol,
        )

    def test_latency_unit_mismatch_with_protocol(self):
        protocol = validate_protocol_document(protocol_payload())
        payload = run_payload()
        payload["observations"][0] = observation_payload(latency_unit="s", value=0.1)
        payload["aggregate_metrics"]["first_token_latency"] = latency_summary(unit="s", value=0.1)
        payload["aggregate_metrics"]["full_answer_latency"] = latency_summary(unit="s", value=0.2)
        run = validate_run_document(payload)
        _raises_code("unit_mismatch", validate_run_against_protocol, run, protocol)

    def test_observation_latency_units_must_agree(self):
        payload = run_payload()
        payload["observations"][0]["first_token_latency"] = metric(0.1, "s")
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)

    def test_invalid_observation_requires_invalid_sample_record(self):
        payload = run_payload()
        obs = payload["observations"][0]
        obs["valid"] = False
        obs["outcome"] = "invalid"
        obs["error_type"] = "timeout"
        payload["aggregate_metrics"]["sample_counts"].update(
            valid_requests=0,
            invalid_requests=1,
            successful_requests=0,
        )
        payload["aggregate_metrics"]["success_rate"] = metric(
            None, "ratio", "unknown"
        )
        payload["aggregate_metrics"]["invalid_ratio"] = metric(1.0, "ratio")
        payload["aggregate_metrics"]["first_token_latency"] = latency_summary(sample_count=0)
        payload["aggregate_metrics"]["full_answer_latency"] = latency_summary(sample_count=0)
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)

        payload["invalid_samples"] = [
            {
                "invalid_sample_id": "inv-1",
                "run_id": "run-1",
                "observation_id": "obs-1",
                "rule_code": "timeout_rule",
                "failure_category": "timeout",
                "reason": "request exceeded the 30s timeout",
            }
        ]
        run = BenchmarkRun.model_validate(payload)
        assert run.invalid_samples[0].excluded_from_aggregates is True

    def test_invalid_sample_must_be_excluded(self):
        payload = run_payload()
        obs = payload["observations"][0]
        obs["valid"] = False
        obs["outcome"] = "invalid"
        payload["aggregate_metrics"]["sample_counts"].update(
            valid_requests=0,
            invalid_requests=1,
            successful_requests=0,
        )
        payload["aggregate_metrics"]["success_rate"] = metric(None, "ratio", "unknown")
        payload["aggregate_metrics"]["invalid_ratio"] = metric(1.0, "ratio")
        payload["aggregate_metrics"]["first_token_latency"] = latency_summary(sample_count=0)
        payload["aggregate_metrics"]["full_answer_latency"] = latency_summary(sample_count=0)
        payload["invalid_samples"] = [
            {
                "invalid_sample_id": "inv-1",
                "run_id": "run-1",
                "observation_id": "obs-1",
                "rule_code": "timeout_rule",
                "failure_category": "timeout",
                "reason": "request exceeded the 30s timeout",
                "excluded_from_aggregates": False,
            }
        ]
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)

    def test_aggregate_counts_must_match_observations(self):
        payload = run_payload()
        payload["aggregate_metrics"]["sample_counts"]["total_requests"] = 2
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)

    def test_success_rate_must_match_counts(self):
        payload = run_payload()
        payload["aggregate_metrics"]["success_rate"] = metric(0.5, "ratio")
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)

    def test_empty_latency_summary_keeps_unknown_not_zero(self):
        payload = run_payload()
        payload["aggregate_metrics"]["first_token_latency"] = latency_summary(sample_count=0)
        run = BenchmarkRun.model_validate(payload)
        summary = run.aggregate_metrics.first_token_latency
        assert summary.p50.value_status.value == "unknown"
        assert summary.p50.value is None

        payload = run_payload()
        summary = latency_summary(sample_count=0)
        summary["p50"] = metric(0.0, "ms")
        payload["aggregate_metrics"]["first_token_latency"] = summary
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)

    def test_success_observation_must_not_carry_error_type(self):
        payload = run_payload()
        payload["observations"][0]["error_type"] = "timeout"
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)

    def test_valid_false_requires_invalid_outcome(self):
        payload = run_payload()
        payload["observations"][0]["valid"] = False
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)

    def test_cost_requires_currency(self):
        payload = run_payload()
        payload["observations"][0]["cost"] = metric(0.02, "major")
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)
        payload["observations"][0]["currency"] = {"code": "CNY"}
        run = BenchmarkRun.model_validate(payload)
        assert run.observations[0].currency.code.value == "CNY"

    def test_threshold_result_unknown_cannot_pass(self):
        payload = run_payload()
        payload["threshold_results"] = [
            {
                "rule_id": "rule-1",
                "metric_name": "recall_at_k",
                "statistic": "mean",
                "comparator": ">=",
                "threshold": 0.8,
                "unit": "ratio",
                "observed": metric(None, "ratio", "unknown"),
                "outcome": "pass",
            }
        ]
        payload["outcome"] = "pass"
        with pytest.raises(ValidationError):
            BenchmarkRun.model_validate(payload)

    def test_pass_outcome_requires_all_thresholds_pass(self):
        payload = run_payload()
        payload["threshold_results"] = [
            {
                "rule_id": "rule-1",
                "metric_name": "recall_at_k",
                "statistic": "mean",
                "comparator": ">=",
                "threshold": 0.8,
                "unit": "ratio",
                "observed": metric(0.9, "ratio"),
                "outcome": "pass",
            }
        ]
        payload["outcome"] = "pass"
        run = BenchmarkRun.model_validate(payload)
        assert run.outcome == "pass"


# ---------------------------------------------------------------------------
# Mapping and calibration
# ---------------------------------------------------------------------------
class TestMappingAndCalibration:
    def test_valid_mapping(self):
        mapping = validate_metric_mapping_document(mapping_payload())
        assert isinstance(mapping, MetricToEstimateMapping)
        entry = mapping.entries[0]
        assert entry.source_unit == entry.estimate_unit == "ms"
        assert entry.accepted_origins == [MeasurementOrigin.EXTERNAL_REAL]

    def test_mapping_simulated_origin_is_never_accepted(self):
        payload = mapping_payload()
        payload["entries"][0]["accepted_origins"] = ["simulated", "external_real"]
        with pytest.raises(ValidationError):
            MetricToEstimateMapping.model_validate(payload)

    def test_mapping_source_and_estimate_unit_mismatch(self):
        payload = mapping_payload()
        payload["entries"][0]["estimate_unit"] = "s"
        with pytest.raises(ValidationError):
            MetricToEstimateMapping.model_validate(payload)

    def test_mapping_duplicate_estimate_field(self):
        payload = mapping_payload()
        entry = copy.deepcopy(payload["entries"][0])
        entry["entry_id"] = "entry-2"
        entry["benchmark_metric"] = "first_token_latency"
        payload["entries"].append(entry)
        with pytest.raises(ValidationError):
            MetricToEstimateMapping.model_validate(payload)

    def test_valid_applied_calibration_record(self):
        record = CalibrationRecord.model_validate(calibration_record_payload())
        assert record.applied is True
        assert record.measured.value == 900.0
        assert record.new_estimate.lower == 900.0

    def test_simulated_measurement_can_never_be_applied(self):
        payload = calibration_record_payload(origin="simulated")
        with pytest.raises(ValidationError):
            CalibrationRecord.model_validate(payload)

    def test_simulated_measurement_rejection_is_recorded(self):
        payload = calibration_record_payload(
            origin="simulated",
            applied=False,
            applied_at=None,
            new_estimate=None,
            rejection_reason="simulated_origin",
            rejection_detail="simulated probes never enter formal calibration",
        )
        record = CalibrationRecord.model_validate(payload)
        assert record.applied is False
        assert record.rejection_reason == "simulated_origin"

    def test_non_applied_requires_rejection_reason(self):
        payload = calibration_record_payload(
            applied=False, applied_at=None, new_estimate=None
        )
        with pytest.raises(ValidationError):
            CalibrationRecord.model_validate(payload)

    def test_applied_requires_known_measurement_and_applied_at(self):
        payload = calibration_record_payload(
            measured={"value_status": "unknown", "value": None, "unit": "ms"}
        )
        with pytest.raises(ValidationError):
            CalibrationRecord.model_validate(payload)
        payload = calibration_record_payload(applied_at=None)
        with pytest.raises(ValidationError):
            CalibrationRecord.model_validate(payload)

    def test_calibration_unit_mismatch(self):
        payload = calibration_record_payload()
        payload["measured"]["unit"] = "s"
        with pytest.raises(ValidationError):
            CalibrationRecord.model_validate(payload)

    def test_applied_requires_all_conditions_true(self):
        payload = calibration_record_payload(
            condition_checks=[condition_check_payload(satisfied="unknown")]
        )
        with pytest.raises(ValidationError):
            CalibrationRecord.model_validate(payload)
        payload = calibration_record_payload(
            condition_checks=[
                condition_check_payload(observed=None, satisfied=False)
            ]
        )
        with pytest.raises(ValidationError):
            CalibrationRecord.model_validate(payload)

    def test_applied_new_estimate_must_equal_measured(self):
        payload = calibration_record_payload()
        payload["new_estimate"] = {
            "value_status": "known",
            "lower": 1000.0,
            "upper": 1000.0,
            "unit": "ms",
        }
        with pytest.raises(ValidationError):
            CalibrationRecord.model_validate(payload)

    def test_record_against_mapping_passes(self):
        mapping = validate_metric_mapping_document(mapping_payload())
        record = CalibrationRecord.model_validate(calibration_record_payload())
        protocol = validate_protocol_document(protocol_payload())
        validate_calibration_record_against_mapping(record, mapping, protocol)

    def test_record_mapping_version_mismatch(self):
        mapping = validate_metric_mapping_document(mapping_payload())
        record = CalibrationRecord.model_validate(
            calibration_record_payload(mapping_version="2.0.0")
        )
        _raises_code(
            "mapping_version_mismatch",
            validate_calibration_record_against_mapping,
            record,
            mapping,
        )

    def test_record_entry_not_found(self):
        mapping = validate_metric_mapping_document(mapping_payload())
        record = CalibrationRecord.model_validate(
            calibration_record_payload(entry_id="entry-missing")
        )
        _raises_code(
            "entry_not_found",
            validate_calibration_record_against_mapping,
            record,
            mapping,
        )

    def test_record_estimate_field_mismatch(self):
        mapping = validate_metric_mapping_document(mapping_payload())
        record = CalibrationRecord.model_validate(
            calibration_record_payload(estimate_field="candidate.other_field")
        )
        _raises_code(
            "estimate_field_mismatch",
            validate_calibration_record_against_mapping,
            record,
            mapping,
        )

    def test_record_unit_mismatch_against_mapping(self):
        payload = mapping_payload()
        payload["entries"][0]["source_unit"] = "ratio"
        payload["entries"][0]["estimate_unit"] = "ratio"
        payload["entries"][0]["benchmark_metric"] = "success_rate"
        payload["entries"][0]["aggregate_statistic"] = "success_rate"
        payload["entries"][0]["estimate_domain"] = "quality"
        mapping = validate_metric_mapping_document(payload)
        record_payload = calibration_record_payload()
        record_payload["previous_estimate"]["unit"] = "ms"
        record = CalibrationRecord.model_validate(record_payload)
        _raises_code(
            "unit_mismatch",
            validate_calibration_record_against_mapping,
            record,
            mapping,
        )

    def test_applied_record_missing_required_condition_check(self):
        mapping = validate_metric_mapping_document(mapping_payload())
        record = CalibrationRecord.model_validate(
            calibration_record_payload(condition_checks=[])
        )
        _raises_code(
            "missing_condition_check",
            validate_calibration_record_against_mapping,
            record,
            mapping,
        )

    def test_condition_check_against_protocol_mismatch(self):
        mapping = validate_metric_mapping_document(mapping_payload())
        record = CalibrationRecord.model_validate(
            calibration_record_payload(
                condition_checks=[condition_check_payload(observed="retrieval_only")]
            )
        )
        protocol = validate_protocol_document(protocol_payload())
        _raises_code(
            "condition_check_mismatch",
            validate_calibration_record_against_mapping,
            record,
            mapping,
            protocol,
        )

    def test_condition_resolution_and_evaluation(self):
        protocol = validate_protocol_document(protocol_payload())
        mapping = validate_metric_mapping_document(mapping_payload())
        entry = mapping.entries[0]
        checks = evaluate_condition_checks(entry, protocol)
        assert len(checks) == 1
        assert checks[0].satisfied is True
        assert checks[0].observed == "end_to_end"
        found, value = resolve_protocol_field(protocol, "load.concurrency")
        assert found is True and value == 2
        found, value = resolve_protocol_field(protocol, "candidates[9].measurement_scope")
        assert found is False and value is None
        found, value = resolve_protocol_field(protocol, "dataset.content_digest")
        assert found is True and value is None

        payload = mapping_payload()
        payload["entries"][0]["required_conditions"] = [
            {
                "condition_id": "cond-missing",
                "protocol_field_path": "candidates[9].measurement_scope",
                "expected": "end_to_end",
            }
        ]
        missing_mapping = validate_metric_mapping_document(payload)
        checks = evaluate_condition_checks(missing_mapping.entries[0], protocol)
        assert checks[0].satisfied == "unknown"
        assert checks[0].satisfied is not False

    def test_ledger_validation(self):
        mapping = validate_metric_mapping_document(mapping_payload())
        ledger = CalibrationLedger.model_validate(calibration_ledger_payload())
        validate_calibration_ledger_against_mapping(ledger, mapping)

        payload = calibration_ledger_payload()
        payload["records"].append(calibration_record_payload(calibration_id="cal-1"))
        with pytest.raises(ValidationError):
            CalibrationLedger.model_validate(payload)

    def test_ledger_schema_version_mismatch(self):
        payload = calibration_ledger_payload()
        payload["schema_version"] = "2.0.0"
        with pytest.raises(ValidationError):
            CalibrationLedger.model_validate(payload)


# ---------------------------------------------------------------------------
# Structural validation entry points and loader errors
# ---------------------------------------------------------------------------
class TestLoaders:
    def _write(self, tmp_path: Path, name: str, payload) -> Path:
        path = tmp_path / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_load_all_documents_read_only(self, tmp_path):
        protocol_path = self._write(tmp_path, "protocol.json", protocol_payload())
        eval_path = self._write(tmp_path, "eval_set.json", eval_set_payload())
        mapping_path = self._write(tmp_path, "mapping.json", mapping_payload())
        ledger_path = self._write(tmp_path, "ledger.json", calibration_ledger_payload())

        before = {
            path.name: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in (protocol_path, eval_path, mapping_path, ledger_path)
        }
        protocol = load_protocol(protocol_path)
        eval_set = load_eval_set(eval_path)
        mapping = load_metric_mapping(mapping_path)
        ledger = load_calibration_ledger(ledger_path)

        assert isinstance(protocol, BenchmarkProtocol)
        assert isinstance(eval_set, EvalSet)
        assert isinstance(mapping, MetricToEstimateMapping)
        assert isinstance(ledger, CalibrationLedger)
        after = {
            path.name: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in (protocol_path, eval_path, mapping_path, ledger_path)
        }
        assert before == after
        assert sorted(p.name for p in tmp_path.iterdir()) == sorted(before)

    def test_validate_passthrough_returns_same_instance(self):
        protocol = validate_protocol_document(protocol_payload())
        assert validate_protocol_document(protocol) is protocol

    def test_missing_file(self, tmp_path):
        _raises_code("file_not_found", load_protocol, tmp_path / "nope.json")

    def test_not_a_file(self, tmp_path):
        _raises_code("not_a_file", load_protocol, tmp_path)

    def test_invalid_json(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        _raises_code("invalid_json", load_protocol, path)

    def test_root_not_object(self, tmp_path):
        path = self._write(tmp_path, "list.json", [protocol_payload()])
        _raises_code("root_not_object", load_protocol, path)

    def test_duplicate_keys_are_rejected(self, tmp_path):
        path = tmp_path / "dup.json"
        path.write_text('{"protocol_id": "a", "protocol_id": "b"}', encoding="utf-8")
        _raises_code("duplicate_key", load_protocol, path)

    def test_non_finite_constant_is_rejected(self, tmp_path):
        path = tmp_path / "nan.json"
        path.write_text('{"x": NaN}', encoding="utf-8")
        _raises_code("invalid_json_constant", load_protocol, path)

    def test_document_too_large(self, tmp_path):
        path = self._write(tmp_path, "protocol.json", protocol_payload())
        _raises_code("document_too_large", load_protocol, path, max_bytes=10)

    def test_document_too_deep(self, tmp_path):
        path = self._write(tmp_path, "protocol.json", protocol_payload())
        _raises_code("document_too_deep", load_protocol, path, max_depth=1)

    def test_invalid_encoding(self, tmp_path):
        path = tmp_path / "latin.json"
        path.write_bytes(b'{"x": "\xff\xfe"}')
        _raises_code("invalid_encoding", load_protocol, path)

    def test_schema_validation_failure_carries_issues(self, tmp_path):
        payload = protocol_payload()
        del payload["load"]["timeout_seconds"]
        path = self._write(tmp_path, "protocol.json", payload)
        error = _raises_code("schema_validation_failed", load_protocol, path)
        assert any("timeout_seconds" in issue for issue in error.issues)
        assert error.path == str(path)

    def test_non_mapping_document_is_rejected(self):
        _raises_code("root_not_object", validate_protocol_document, "text")


# ---------------------------------------------------------------------------
# JSON schema exports
# ---------------------------------------------------------------------------
class TestSchemaExports:
    @pytest.mark.parametrize(
        "exporter, schema_id",
        [
            (export_benchmark_protocol_schema, "benchmark_protocol"),
            (export_eval_set_schema, "eval_set"),
            (export_benchmark_run_schema, "benchmark_run"),
            (export_calibration_schema, "calibration"),
        ],
    )
    def test_exported_schema_is_draft_2020_12_and_versioned(self, exporter, schema_id):
        schema = exporter()
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert schema["$id"] == (
            f"https://rag-planner.local/contracts/{schema_id}.schema.json"
        )
        assert schema["x-schema-version"] == "1.0.0"
        assert schema["type"] == "object"
        json.dumps(schema)  # the exported schema must be JSON-serialisable

    def test_protocol_schema_marks_schema_version_const(self):
        schema = export_benchmark_protocol_schema()
        assert schema["properties"]["schema_version"]["const"] == "1.0.0"
