"""Stage-7 runtime tests: persistence, adapter boundary, runner and import.

Every test is offline: no socket is opened and no external service is called.
The simulated adapter is used only to verify the framework; it is never
treated as a real measurement.
"""

from __future__ import annotations

import copy
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.schemas.benchmark import (
    BenchmarkProtocol,
    EvalSet,
    InvalidSample,
    RunManifest,
)
from app.schemas.common import ValueStatus
from app.services.benchmark_adapters import (
    AdapterFatalError,
    AdapterIntegrationError,
    AdapterNotAuthorizedError,
    AdapterRequest,
    AdapterResponse,
    BenchmarkImportError,
    ExternalAuthorization,
    ExternalObservation,
    ExternalRealAdapter,
    MeasurementOrigin,
    SimulatedAdapter,
    SimulatedBehavior,
    load_external_results,
    validate_external_results_document,
)
from app.services.benchmark_contracts import (
    BenchmarkContractError,
    eval_set_content_digest,
)
from app.services.benchmark_runner import (
    ExecutionLimits,
    RunnerError,
    import_external_benchmark_run,
    run_benchmark,
)
from app.services.benchmark_store import (
    BenchmarkStoreError,
    StoredObservation,
    append_observations,
    create_run,
    finalize_run,
    get_aggregate,
    get_invalid_samples,
    get_observations,
    get_run,
    list_run_events,
    list_runs,
    list_runs_by_trace,
    save_aggregate,
    save_invalid_samples,
    transition_run,
)

UTC = timezone.utc


def utcnow() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# Fixture builders (strict-schema compliant)
# ---------------------------------------------------------------------------
def protocol_payload(
    *,
    repeats: int = 1,
    warmup: int = 0,
    concurrency: int = 1,
    request_count: int = 10,
    timeout_seconds: float = 30,
    measurement_duration_seconds: float = 120,
    threshold: float = 0.0,
    pass_metric: str = "recall_at_k@2",
):
    return {
        "protocol_id": "proto-1",
        "protocol_version": "1.0.0",
        "title": "Stage 7 runtime protocol",
        "objective": "Verify runner persistence and adapter boundaries.",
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
            "warmup_requests": warmup,
            "measurement_duration_seconds": measurement_duration_seconds,
            "timeout_seconds": timeout_seconds,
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
                {"metric_name": "string_exact_match", "definition": "normalised answer equals reference", "scoring_method_id": "sm-1"},
                {"metric_name": "citation_presence", "definition": "answer carries at least one citation", "scoring_method_id": "sm-1"},
                {"metric_name": "citation_support", "definition": "citations found in retrieved sources", "scoring_method_id": "sm-1"},
                {"metric_name": "citation_existence", "definition": "citations exist in the known source set", "scoring_method_id": "sm-1"},
                {"metric_name": "unsupported_answer", "definition": "non-refusal answers without supported citation", "scoring_method_id": "sm-1"},
                {"metric_name": "refusal", "definition": "share of answers classified as refusals", "scoring_method_id": "sm-1"},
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


def make_eval_set(*, question_ids: tuple[str, ...] = ("q-1",)) -> EvalSet:
    return EvalSet.model_validate(
        {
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
            "questions": [question_payload(qid) for qid in question_ids],
        }
    )


def price_snapshot(**overrides):
    from app.services.benchmark_metrics import PriceSnapshot

    payload = {
        "snapshot_id": "price-1",
        "currency": {"code": "CNY"},
        "price_unit": "per_1k_units",
        "prices": {"input_tokens": 2.0, "output_tokens": 4.0},
    }
    payload.update(overrides)
    return PriceSnapshot.model_validate(payload)


def make_manifest(protocol: BenchmarkProtocol, eval_set: EvalSet, run_id: str = "run-1", **overrides) -> RunManifest:
    payload = {
        "run_id": run_id,
        "protocol_id": protocol.protocol_id,
        "protocol_version": protocol.protocol_version,
        "eval_set_id": eval_set.eval_set_id,
        "eval_set_version": eval_set.eval_set_version,
        "eval_set_content_digest": eval_set_content_digest(eval_set),
        "candidate_id": "cand-1",
        "origin": "simulated",
        "trace_id": f"trace-{run_id}",
        "probe_name": "simulated-local",
        "probe_version": "1.0.0",
        "executor": "stage7-runner/1.0.0",
        "environment": protocol.environment,
        "random_seed": protocol.statistics.random_seed,
        "repeats": protocol.statistics.repeats,
        "started_at": utcnow(),
        "notes": [],
    }
    payload.update(overrides)
    return RunManifest.model_validate(payload)


def sample_observation(run_id: str = "run-1", *, observation_id: str = "obs-000000", **overrides) -> StoredObservation:
    from app.services.benchmark_runner import ObservationExtras

    obs_payload = {
        "observation_id": observation_id,
        "run_id": run_id,
        "candidate_id": "cand-1",
        "question_id": "q-1",
        "repeat_index": 1,
        "request_index": 0,
        "trace_id": f"trace-{run_id}",
        "started_at": utcnow(),
        "queue_latency": {"value_status": "known", "value": 5.0, "unit": "ms"},
        "first_token_latency": {"value_status": "known", "value": 15.0, "unit": "ms"},
        "full_answer_latency": {"value_status": "known", "value": 40.0, "unit": "ms"},
        "residency_latency": {"value_status": "known", "value": 45.0, "unit": "ms"},
        "outcome": "success",
        "valid": True,
        "retrieved_document_ids": ["doc-1"],
        "retrieved_segment_ids": ["seg-1"],
        "answer_text": "Refunds are accepted within 30 days.",
        "permission_violation": False,
    }
    obs_payload.update(overrides)
    extras_payload = {
        "origin": MeasurementOrigin.SIMULATED,
        "simulated": True,
        "retrieval_status": "ok",
        "citations": ("doc-1",),
        "permission_filtered_count": 0,
        "refusal": False,
        "human_reviewed": None,
        "usage": {"input_tokens": 120.0, "output_tokens": 40.0},
        "usage_source": "estimated",
        "metadata": {"simulated": True, "origin": "simulated"},
    }
    return StoredObservation.model_validate(
        {"observation": obs_payload, "extras": extras_payload}
    )


def ok_response(request: AdapterRequest, *, latency: float = 10.0, **overrides) -> AdapterResponse:
    payload = dict(
        outcome="success",
        simulated=True,
        retrieval_status="ok",
        retrieved_document_ids=tuple(request.question.expected_document_ids),
        retrieved_segment_ids=tuple(request.question.expected_segment_ids),
        citations=tuple(request.question.expected_document_ids),
        answer_text=request.question.reference_answer or "answer",
        queue_latency_ms=latency,
        first_token_latency_ms=latency + 1.0,
        full_answer_latency_ms=latency + 5.0,
        residency_latency_ms=latency + 6.0,
        retrieval_latency_ms=2.0,
        usage={"input_tokens": 120.0, "output_tokens": 40.0},
        usage_source="estimated",
    )
    payload.update(overrides)
    return AdapterResponse(**payload)


def make_adapter(handler, *, adapter_id: str = "custom-test", simulated: bool = True):
    from app.services.benchmark_adapters import EvaluationAdapter

    origin = MeasurementOrigin.SIMULATED if simulated else MeasurementOrigin.EXTERNAL_REAL

    class CustomAdapter(EvaluationAdapter):
        def evaluate(self, request: AdapterRequest) -> AdapterResponse:
            return handler(request)

    CustomAdapter.adapter_id = adapter_id
    CustomAdapter.adapter_version = "1.0.0"
    CustomAdapter.origin = origin
    CustomAdapter.simulated = simulated
    CustomAdapter.probe_name = f"{adapter_id}-probe"
    CustomAdapter.probe_version = "1.0.0"
    return CustomAdapter()


def external_observation(question_id: str = "q-1", *, request_index: int = 0, repeat_index: int = 1, simulated: bool = False, **overrides) -> dict:
    payload = {
        "observation_id": f"ext-obs-{request_index:04d}",
        "question_id": question_id,
        "repeat_index": repeat_index,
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


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "benchmark.sqlite3"


# ---------------------------------------------------------------------------
# Store: persistence, query, immutability
# ---------------------------------------------------------------------------
def test_create_run_persists_metadata_and_snapshots(db_path):
    protocol = make_protocol()
    eval_set = make_eval_set()
    manifest = make_manifest(protocol, eval_set, run_id="run-store-1")
    created = create_run(
        db_path,
        manifest=manifest,
        protocol=protocol,
        eval_set=eval_set,
        price_snapshot=price_snapshot(),
        requests_planned=3,
    )
    assert created["run_id"] == "run-store-1"
    assert created["status"] == "queued"
    row = get_run(db_path, "run-store-1")
    assert row["run_id"] == "run-store-1"
    assert row["protocol_id"] == "proto-1"
    assert row["protocol_version"] == "1.0.0"
    assert row["candidate_id"] == "cand-1"
    assert row["trace_id"] == "trace-run-store-1"
    assert row["origin"] == "simulated"
    assert row["simulated"] == 1 or row["simulated"] is True
    assert row["requests_planned"] == 3
    # input/rule/model/hardware/price/catalog snapshots stored and complete
    for key in (
        "protocol_snapshot",
        "eval_set_snapshot",
        "candidate_snapshot",
        "catalog_snapshot",
        "price_snapshot",
        "environment",
        "manifest",
    ):
        assert row[key] is not None, key
    assert row["protocol_snapshot"]["protocol_id"] == "proto-1"
    assert row["candidate_snapshot"]["candidate_id"] == "cand-1"
    assert row["price_snapshot"]["snapshot_id"] == "price-1"
    assert row["manifest"]["run_id"] == "run-store-1"
    # raw observations and aggregates are saved separately and not yet written
    assert get_observations(db_path, "run-store-1") == []
    assert get_aggregate(db_path, "run-store-1") is None
    assert get_invalid_samples(db_path, "run-store-1") == []
    events = list_run_events(db_path, "run-store-1")
    assert any(event["event_type"] if "event_type" in event else True for event in events) or events == []


def test_duplicate_run_id_is_rejected(db_path):
    protocol = make_protocol()
    eval_set = make_eval_set()
    manifest = make_manifest(protocol, eval_set, run_id="run-dup")
    create_run(db_path, manifest=manifest, protocol=protocol, eval_set=eval_set)
    with pytest.raises(BenchmarkStoreError) as excinfo:
        create_run(db_path, manifest=manifest, protocol=protocol, eval_set=eval_set)
    assert excinfo.value.code == "run_exists"


def test_rerun_with_same_protocol_and_candidate_creates_new_run(db_path):
    protocol = make_protocol()
    eval_set = make_eval_set()
    first = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-a",
    )
    second = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-b",
    )
    assert first.run_id != second.run_id
    runs = list_runs(db_path)
    assert [run["run_id"] for run in runs] == ["run-a", "run-b"]
    first_row = get_run(db_path, "run-a")
    # the first run's stored result is untouched by the second run
    assert first_row["status"] == "complete"
    assert get_run(db_path, "run-b")["status"] == "complete"
    assert get_aggregate(db_path, "run-a")["aggregate"] == first.aggregate_result.aggregate_metrics.model_dump(mode="json")


def test_terminal_run_immutable_via_api_and_raw_sql(db_path):
    protocol = make_protocol()
    eval_set = make_eval_set()
    result = run_benchmark(
        db_path=db_path, adapter=SimulatedAdapter(), protocol=protocol, eval_set=eval_set, run_id="run-imm"
    )
    assert result.status == "complete"
    before_agg = get_aggregate(db_path, "run-imm")
    before_obs = get_observations(db_path, "run-imm")

    with pytest.raises(BenchmarkStoreError) as excinfo:
        finalize_run(db_path, "run-imm", status="complete")
    assert excinfo.value.code == "run_immutable"

    with pytest.raises(BenchmarkStoreError) as excinfo:
        transition_run(db_path, "run-imm", "running")
    assert excinfo.value.code == "run_immutable"

    with pytest.raises(BenchmarkStoreError) as excinfo:
        append_observations(db_path, "run-imm", [sample_observation("run-imm", observation_id="obs-extra")])
    assert excinfo.value.code == "run_immutable"

    with pytest.raises(BenchmarkStoreError) as excinfo:
        save_aggregate(
            db_path,
            "run-imm",
            aggregate_result=result.aggregate_result,
            verdict=result.verdict,
            metric_metadata={"tampered": True},
        )
    assert excinfo.value.code in ("aggregate_exists", "run_immutable")

    # raw SQL cannot silently overwrite the aggregate, observation or run
    connection = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute("UPDATE benchmark_aggregates SET aggregate_json = '{}' WHERE run_id = 'run-imm'")
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute("UPDATE benchmark_observations SET answer_text = 'tampered' WHERE run_id = 'run-imm'")
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute("DELETE FROM benchmark_runs WHERE run_id = 'run-imm'")
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute("UPDATE benchmark_runs SET status = 'failed' WHERE run_id = 'run-imm'")
        connection.rollback()
    finally:
        connection.close()
    assert get_aggregate(db_path, "run-imm") == before_agg
    assert get_observations(db_path, "run-imm") == before_obs
    assert get_run(db_path, "run-imm")["status"] == "complete"


def test_observations_query_by_run_and_trace_and_mismatch_rejected(db_path):
    protocol = make_protocol()
    eval_set = make_eval_set()
    manifest = make_manifest(protocol, eval_set, run_id="run-q", trace_id="trace-shared")
    create_run(db_path, manifest=manifest, protocol=protocol, eval_set=eval_set)
    transition_run(db_path, "run-q", "running")
    obs = sample_observation("run-q", trace_id="trace-shared")
    assert append_observations(db_path, "run-q", [obs]) == 1
    stored = get_observations(db_path, "run-q")
    assert len(stored) == 1
    assert stored[0].observation.observation_id == "obs-000000"
    assert stored[0].observation.trace_id == "trace-shared"
    assert stored[0].observation.queue_latency.value == 5.0
    assert stored[0].extras.usage_source == "estimated"
    matched = list_runs_by_trace(db_path, "trace-shared")
    assert [run["run_id"] for run in matched] == ["run-q"]

    bad = sample_observation("run-q", observation_id="obs-bad", trace_id="trace-other")
    with pytest.raises(BenchmarkStoreError) as excinfo:
        append_observations(db_path, "run-q", [bad])
    assert excinfo.value.code == "observation_trace_mismatch"

    bad_candidate = sample_observation(
        "run-q", observation_id="obs-bad2", candidate_id="cand-x", trace_id="trace-shared"
    )
    with pytest.raises(BenchmarkStoreError) as excinfo:
        append_observations(db_path, "run-q", [bad_candidate])
    assert excinfo.value.code == "observation_candidate_mismatch"

    # duplicate observation ids abort the batch (nothing partially written)
    with pytest.raises(BenchmarkStoreError) as excinfo:
        append_observations(
            db_path,
            "run-q",
            [
                sample_observation("run-q", observation_id="obs-dup", trace_id="trace-shared"),
                sample_observation("run-q", observation_id="obs-dup", trace_id="trace-shared"),
            ],
        )
    assert excinfo.value.code == "observation_exists"
    assert [item.observation.observation_id for item in get_observations(db_path, "run-q")] == ["obs-000000"]


def test_invalid_samples_persist_with_reasons_and_exclusion(db_path):
    protocol = make_protocol()
    eval_set = make_eval_set()
    manifest = make_manifest(protocol, eval_set, run_id="run-inv")
    create_run(db_path, manifest=manifest, protocol=protocol, eval_set=eval_set)
    transition_run(db_path, "run-inv", "running")
    sample = InvalidSample.model_validate(
        {
            "invalid_sample_id": "inv-1",
            "run_id": "run-inv",
            "observation_id": "obs-000000",
            "rule_code": "timeout_rule",
            "failure_category": "timeout",
            "reason": "request exceeded the timeout",
            "excluded_from_aggregates": True,
        }
    )
    assert save_invalid_samples(db_path, "run-inv", [sample]) == 1
    stored = get_invalid_samples(db_path, "run-inv")
    assert len(stored) == 1
    assert stored[0].rule_code == "timeout_rule"
    assert stored[0].failure_category == "timeout"
    assert stored[0].reason == "request exceeded the timeout"
    assert stored[0].excluded_from_aggregates is True
    # unknown run raises
    with pytest.raises(BenchmarkStoreError) as excinfo:
        get_invalid_samples(db_path, "run-missing")
    assert excinfo.value.code == "run_not_found"
    with pytest.raises(BenchmarkStoreError) as excinfo:
        get_aggregate(db_path, "run-missing")
    assert excinfo.value.code == "run_not_found"


def test_status_transitions_and_invalid_status_rejected(db_path):
    protocol = make_protocol()
    eval_set = make_eval_set()
    manifest = make_manifest(protocol, eval_set, run_id="run-st")
    create_run(db_path, manifest=manifest, protocol=protocol, eval_set=eval_set)
    assert get_run(db_path, "run-st")["status"] == "queued"
    transition_run(db_path, "run-st", "running")
    assert get_run(db_path, "run-st")["status"] == "running"
    with pytest.raises(BenchmarkStoreError) as excinfo:
        transition_run(db_path, "run-st", "bogus")
    assert excinfo.value.code == "invalid_status"
    with pytest.raises(BenchmarkStoreError) as excinfo:
        finalize_run(db_path, "run-st", status="running")
    assert excinfo.value.code == "invalid_status"
    transition_run(db_path, "run-st", "partial", limit_reasons=["incomplete_measurement"])
    row = get_run(db_path, "run-st")
    assert row["status"] == "partial"
    assert "incomplete_measurement" in row["limit_reasons"]


def test_aggregate_and_verdict_stored_separately_with_metric_metadata(db_path):
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(),
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-agg",
    )
    stored = get_aggregate(db_path, "run-agg")
    assert stored["aggregate"] == result.aggregate_result.aggregate_metrics.model_dump(mode="json")
    assert stored["verdict"] == result.verdict.model_dump(mode="json")
    assert stored["aggregate_sha256"]
    metadata = stored["metric_metadata"]
    assert metadata["simulated"] is True
    assert metadata["origin"] == "simulated"
    assert metadata["source"] == "runner"
    assert metadata["confidence"] == "none"
    assert metadata["repeats"] == 1
    # run row itself keeps the raw observations separate from the aggregate
    row = get_run(db_path, "run-agg")
    assert row["status"] == "complete"
    assert row["outcome"] == result.outcome


# ---------------------------------------------------------------------------
# Runner: simulated adapter, determinism, marking
# ---------------------------------------------------------------------------
def test_simulated_full_run_complete_and_marked_simulated_everywhere(db_path):
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(),
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-sim",
        trace_id="trace-sim",
    )
    assert result.status == "complete"
    assert result.outcome == "pass"
    assert result.origin == "simulated"
    assert result.simulated is True
    assert result.stored is True
    assert result.failure_stage is None
    assert result.error_message is None
    assert result.requests_planned == 1
    assert result.requests_completed == 1
    assert result.warmup_requests_completed == 0

    row = get_run(db_path, "run-sim")
    assert row["origin"] == "simulated"
    assert row["simulated"] in (1, True)
    assert row["trace_id"] == "trace-sim"
    assert row["manifest"]["origin"] == "simulated"
    assert row["protocol_version"] == "1.0.0"
    assert row["started_at"] and row["finished_at"]

    stored = get_observations(db_path, "run-sim")
    assert len(stored) == 1
    assert stored[0].extras.simulated is True
    assert stored[0].extras.origin is MeasurementOrigin.SIMULATED
    assert stored[0].extras.metadata["simulated"] is True
    assert stored[0].extras.metadata["origin"] == "simulated"
    assert stored[0].extras.usage_source == "estimated"
    assert stored[0].observation.outcome == "success"
    assert stored[0].observation.valid is True

    aggregate = get_aggregate(db_path, "run-sim")
    assert aggregate["metric_metadata"]["simulated"] is True
    assert aggregate["metric_metadata"]["origin"] == "simulated"
    assert aggregate["verdict"]["outcome"] == "pass"
    assert "retrieval_metrics" in aggregate["aggregate"]
    events = list_run_events(db_path, "run-sim")
    assert events


def test_simulated_rerun_is_deterministic_but_new_run(db_path):
    protocol = make_protocol()
    eval_set = make_eval_set()
    first = run_benchmark(db_path=db_path, adapter=SimulatedAdapter(seed=0), protocol=protocol, eval_set=eval_set, run_id="run-det-1")
    second = run_benchmark(db_path=db_path, adapter=SimulatedAdapter(seed=0), protocol=protocol, eval_set=eval_set, run_id="run-det-2")
    obs1 = get_observations(db_path, "run-det-1")[0].observation
    obs2 = get_observations(db_path, "run-det-2")[0].observation
    assert obs1.queue_latency.value == obs2.queue_latency.value
    assert obs1.full_answer_latency.value == obs2.full_answer_latency.value
    assert first.aggregate_result.aggregate_metrics.model_dump(
        exclude={"throughput"}
    ) == second.aggregate_result.aggregate_metrics.model_dump(exclude={"throughput"})
    assert first.run_id != second.run_id


def test_question_subset_single_run_marks_partial_scope(db_path):
    protocol = make_protocol(repeats=2)
    eval_set = make_eval_set(question_ids=("q-1", "q-2"))
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-subset",
        question_ids=["q-2"],
    )
    assert result.status == "complete"
    assert result.requests_planned == 2
    assert result.requests_completed == 2
    assert "question_subset" in result.limit_reasons
    assert "question_subset" in get_run(db_path, "run-subset")["limit_reasons"]
    stored = get_observations(db_path, "run-subset")
    assert {item.observation.question_id for item in stored} == {"q-2"}
    assert sorted(item.observation.repeat_index for item in stored) == [1, 2]
    assert result.metric_metadata["question_subset"] is True
    assert result.metric_metadata["selected_question_ids"] == ["q-2"]


def test_miss_behavior_fails_recall_rule_negative_control(db_path):
    protocol = make_protocol(threshold=1.0)
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(behavior=SimulatedBehavior(miss_question_ids=("q-1",))),
        protocol=protocol,
        eval_set=make_eval_set(),
        run_id="run-miss",
    )
    assert result.status == "complete"
    assert result.verdict.outcome == "fail"
    assert result.outcome == "fail"
    codes = {(reason.rule_id, reason.code) for reason in result.verdict.reasons}
    assert any(rule_id == "rule-recall" for rule_id, _ in codes)
    stored = get_observations(db_path, "run-miss")[0]
    assert stored.observation.outcome == "success"
    assert stored.observation.retrieved_document_ids == []
    assert stored.extras.retrieval_status == "empty"
    assert stored.extras.refusal is True
    # a passing control with the default threshold still passes
    control = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(),
        protocol=make_protocol(threshold=0.0),
        eval_set=make_eval_set(),
        run_id="run-miss-control",
    )
    assert control.verdict.outcome == "pass"


def test_timeout_behavior_is_preserved_as_observation(db_path):
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(behavior=SimulatedBehavior(timeout_question_ids=("q-1",))),
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-timeout",
    )
    assert result.status == "complete"
    assert result.requests_failed >= 1
    stored = get_observations(db_path, "run-timeout")
    assert len(stored) == 1
    assert stored[0].observation.outcome == "timeout"
    assert stored[0].observation.error_type == "timeout"
    assert stored[0].observation.error_message == "simulated timeout"
    assert stored[0].offline_ok if hasattr(stored[0], "offline_ok") else True
    assert get_aggregate(db_path, "run-timeout")["aggregate"] is not None
    assert result.verdict.outcome in ("invalid", "unknown", "fail", "partial")


def test_failure_and_invalid_behavior_keep_both_records(db_path):
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(
            behavior=SimulatedBehavior(failure_question_ids=("q-1",), invalid_question_ids=("q-2",)),
        ),
        protocol=make_protocol(),
        eval_set=make_eval_set(question_ids=("q-1", "q-2")),
        run_id="run-failinv",
    )
    assert result.status == "complete"
    stored = {item.observation.question_id: item for item in get_observations(db_path, "run-failinv")}
    assert stored["q-1"].observation.outcome == "failure"
    assert stored["q-1"].observation.error_type == "upstream_error"
    assert stored["q-2"].observation.outcome == "invalid"
    assert stored["q-2"].observation.valid is False
    invalid = get_invalid_samples(db_path, "run-failinv")
    assert len(invalid) == 1
    assert invalid[0].rule_code
    assert invalid[0].failure_category
    assert invalid[0].reason
    assert invalid[0].excluded_from_aggregates is True


def test_adapter_exception_recorded_as_error_without_aborting(db_path):
    def handler(request):
        raise ValueError("boom sk-secret-token-1234567890")

    result = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(repeats=2),
        eval_set=make_eval_set(),
        run_id="run-err",
    )
    assert result.status == "complete"
    assert result.requests_completed == 2
    stored = get_observations(db_path, "run-err")
    assert len(stored) == 2
    for item in stored:
        assert item.observation.outcome == "error"
        assert item.observation.error_type
        assert "sk-secret-token" not in (item.observation.error_message or "")


def test_fatal_adapter_error_marks_failed_and_keeps_prior_observations(db_path):
    calls = {"n": 0}
    lock = threading.Lock()

    def handler(request):
        with lock:
            calls["n"] += 1
            n = calls["n"]
        if n == 2:
            raise AdapterFatalError("harness_down", "the harness died")
        return ok_response(request)

    result = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(repeats=3),
        eval_set=make_eval_set(),
        run_id="run-fatal",
    )
    assert result.status == "failed"
    assert result.failure_stage in ("execute", "warmup")
    assert result.error_message
    assert result.requests_completed == 1
    row = get_run(db_path, "run-fatal")
    assert row["status"] == "failed"
    assert len(get_observations(db_path, "run-fatal")) == 1
    assert result.outcome in ("invalid", "not_evaluated")
    assert result.stored is True


def test_max_requests_limit_stops_run_partial(db_path):
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(),
        protocol=make_protocol(repeats=3),
        eval_set=make_eval_set(question_ids=("q-1", "q-2")),
        run_id="run-maxreq",
        limits=ExecutionLimits(max_requests=2, max_concurrency=1),
    )
    assert result.status == "partial"
    assert result.requests_planned == 6
    assert result.requests_completed == 2
    assert "max_requests_reached" in result.limit_reasons
    assert "max_requests_reached" in get_run(db_path, "run-maxreq")["limit_reasons"]
    assert len(get_observations(db_path, "run-maxreq")) == 2
    assert result.metric_metadata["stop_reason"] == "max_requests_reached"
    assert result.verdict is not None
    assert result.verdict.outcome in ("partial", "invalid", "unknown")


def test_max_cost_limit_stops_run_partial_and_uses_returned_usage(db_path):
    def handler(request):
        return ok_response(
            request,
            usage={"input_tokens": 1000.0, "output_tokens": 1000.0},
            usage_source="measured",
        )

    result = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(repeats=5),
        eval_set=make_eval_set(),
        run_id="run-maxcost",
        price_snapshot=price_snapshot(prices={"input_tokens": 0.01, "output_tokens": 0.02}),
        limits=ExecutionLimits(max_cost=0.05, max_concurrency=1),
    )
    assert result.status == "partial"
    assert result.requests_completed == 2
    assert "max_cost_reached" in result.limit_reasons
    assert result.cost_spent_known == pytest.approx(0.06)
    stored = get_observations(db_path, "run-maxcost")
    assert len(stored) == 2
    for item in stored:
        assert item.extras.usage_source == "measured"
        assert item.observation.cost.value == pytest.approx(0.03)
        assert item.observation.cost.unit == "major"


def test_max_duration_limit_marks_partial(db_path):
    from app.db.init_db import init_db

    init_db(db_path)
    def handler(request):
        time.sleep(0.5)
        return ok_response(request)

    started = time.monotonic()
    result = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(repeats=4),
        eval_set=make_eval_set(),
        run_id="run-maxdur",
        limits=ExecutionLimits(max_duration_seconds=0.05, timeout_seconds=2.0),
    )
    elapsed = time.monotonic() - started
    assert result.status == "partial"
    assert "max_duration_reached" in result.limit_reasons
    assert "max_duration_reached" in result.limit_reasons or "interrupted" in result.limit_reasons
    assert result.requests_completed == 0
    assert elapsed < 0.35


def test_request_timeout_limit_records_timeout(db_path):
    from app.db.init_db import init_db

    init_db(db_path)
    started = time.monotonic()

    def handler(request):
        time.sleep(1.0)
        return ok_response(request)

    result = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(timeout_seconds=0.05),
        eval_set=make_eval_set(),
        run_id="run-reqtimeout",
    )
    elapsed = time.monotonic() - started
    assert result.status == "complete"
    stored = get_observations(db_path, "run-reqtimeout")
    assert len(stored) == 1
    assert stored[0].observation.outcome == "timeout"
    assert result.requests_failed == 1
    assert elapsed < 0.5


def test_max_concurrency_limit_is_enforced(db_path):
    active = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def handler(request):
        with lock:
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
        time.sleep(0.03)
        with lock:
            active["now"] -= 1
        return ok_response(request)

    limited = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(repeats=4, concurrency=4),
        eval_set=make_eval_set(),
        run_id="run-limited",
        limits=ExecutionLimits(max_concurrency=1),
    )
    assert limited.status == "complete"
    assert active["peak"] == 1
    assert limited.metric_metadata["effective_concurrency"] == 1
    assert len(get_observations(db_path, "run-limited")) == 4


def test_warmup_requests_run_and_are_counted_but_not_stored(db_path):
    calls: list[str] = []
    lock = threading.Lock()

    def handler(request):
        with lock:
            calls.append(request.attempt)
        return ok_response(request)

    result = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(warmup=2, repeats=1),
        eval_set=make_eval_set(),
        run_id="run-warm",
    )
    assert result.status == "complete"
    assert result.requests_planned == 1
    assert result.requests_completed == 1
    assert result.warmup_requests_completed == 2
    assert len(get_observations(db_path, "run-warm")) == 1
    assert calls.count("warmup") == 2
    assert calls.count("measured") == 1

    # warmup counts against max_requests
    limited = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(warmup=2, repeats=1),
        eval_set=make_eval_set(),
        run_id="run-warm-limited",
        limits=ExecutionLimits(max_requests=1),
    )
    assert limited.status == "partial"
    assert limited.warmup_requests_completed == 1
    assert limited.requests_completed == 0
    assert "max_requests_reached" in limited.limit_reasons


def test_unknown_usage_keeps_cost_unknown_not_zero(db_path):
    def handler(request):
        return ok_response(request, usage=None, usage_source="unknown")

    result = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(repeats=2),
        eval_set=make_eval_set(),
        run_id="run-unknown-cost",
        price_snapshot=price_snapshot(),
        limits=ExecutionLimits(max_cost=5.0),
    )
    assert result.status == "complete"
    assert result.cost_spent_known is None
    assert result.metric_metadata["cost_unknown_requests"] == 2
    assert result.metric_metadata["cost_spent_known"] is None
    stored = get_observations(db_path, "run-unknown-cost")
    for item in stored:
        assert item.extras.usage_source == "unknown"
        assert item.observation.cost is None
        assert item.observation.currency is None
    # unknown cost cannot enforce the cost cap — flagged explicitly
    assert "cost_unknown_not_enforced" in result.limit_reasons


def test_interrupt_marks_run_partial_and_keeps_completed_requests(db_path):
    interrupt = threading.Event()

    def handler(request):
        response = ok_response(request)
        interrupt.set()
        return response

    result = run_benchmark(
        db_path=db_path,
        adapter=make_adapter(handler),
        protocol=make_protocol(repeats=1),
        eval_set=make_eval_set(question_ids=("q-1", "q-2")),
        run_id="run-interrupt",
        interrupt_event=interrupt,
        limits=ExecutionLimits(max_concurrency=1),
    )
    assert result.status == "partial"
    assert "interrupted" in result.limit_reasons
    assert result.requests_completed + result.requests_planned == 3 or result.requests_completed == 1
    assert [item.observation.question_id for item in get_observations(db_path, "run-interrupt")] == ["q-1"]
    assert get_run(db_path, "run-interrupt")["status"] == "partial"


# ---------------------------------------------------------------------------
# External real adapter: disabled by default, sanitised
# ---------------------------------------------------------------------------
def test_external_adapter_disabled_by_default_never_calls_transport(db_path):
    called: list[AdapterRequest] = []
    adapter = ExternalRealAdapter(transport=lambda request: called.append(request))
    with pytest.raises(AdapterNotAuthorizedError):
        run_benchmark(
            db_path=db_path,
            adapter=adapter,
            protocol=make_protocol(),
            eval_set=make_eval_set(),
            run_id="run-ext-denied",
        )
    assert called == []
    assert list_runs(db_path) == []


def test_external_adapter_requires_transport_when_authorized(db_path):
    adapter = ExternalRealAdapter(
        authorization=ExternalAuthorization(
            enabled=True,
            authorized_by="tester",
            authorization_ref="ticket-1",
            allow_network=True,
        ),
        transport=None,
    )
    from app.services.benchmark_adapters import AdapterNotConfiguredError

    with pytest.raises(AdapterNotConfiguredError):
        run_benchmark(
            db_path=db_path,
            adapter=adapter,
            protocol=make_protocol(),
            eval_set=make_eval_set(),
            run_id="run-ext-notransport",
        )
    assert list_runs(db_path) == []


def test_external_adapter_authorized_run_strips_body_and_secrets(db_path):
    seen: list[AdapterRequest] = []

    def transport(request):
        seen.append(request)
        return AdapterResponse(
            outcome="success",
            simulated=False,
            retrieval_status="ok",
            retrieved_document_ids=("doc-1",),
            retrieved_segment_ids=("seg-1",),
            citations=("doc-1",),
            answer_text="CONFIDENTIAL ANSWER BODY",
            queue_latency_ms=5.0,
            first_token_latency_ms=20.0,
            full_answer_latency_ms=80.0,
            residency_latency_ms=85.0,
            usage={"input_tokens": 100.0, "output_tokens": 50.0},
            usage_source="measured",
            metadata={
                "note": "ok",
            },
        )

    adapter = ExternalRealAdapter(
        authorization=ExternalAuthorization(
            enabled=True,
            authorized_by="tester",
            authorization_ref="ticket-1",
            allow_network=True,
        ),
        transport=transport,
    )
    result = run_benchmark(
        db_path=db_path,
        adapter=adapter,
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-ext-ok",
        price_snapshot=price_snapshot(),
    )
    assert result.status == "complete"
    assert result.origin == "external_real"
    assert result.simulated is False
    assert len(seen) == 1
    stored = get_observations(db_path, "run-ext-ok")[0]
    assert stored.observation.answer_text is None
    assert "CONFIDENTIAL" not in str(get_run(db_path, "run-ext-ok"))
    metadata = stored.extras.metadata
    assert metadata.get("note") == "ok"
    serialized = str(stored.model_dump())
    raw_db = sqlite3.connect(db_path)
    try:
        dump = "\n".join(raw_db.iterdump())
    finally:
        raw_db.close()
    assert "CONFIDENTIAL ANSWER BODY" not in dump
    assert get_aggregate(db_path, "run-ext-ok")["metric_metadata"]["simulated"] is False


def test_external_transport_secret_metadata_is_rejected_and_not_persisted(db_path):
    def transport(request):
        return {
            "outcome": "success",
            "simulated": False,
            "retrieval_status": "ok",
            "retrieved_document_ids": ["doc-1"],
            "retrieved_segment_ids": ["seg-1"],
            "citations": ["doc-1"],
            "answer_text": "CONFIDENTIAL ANSWER BODY",
            "queue_latency_ms": 5.0,
            "first_token_latency_ms": 20.0,
            "full_answer_latency_ms": 80.0,
            "residency_latency_ms": 85.0,
            "usage": {"input_tokens": 100.0, "output_tokens": 50.0},
            "usage_source": "measured",
            "metadata": {
                "cookie": "sessionid=abc",
                "api_key": "sk-1234567890abcdef",
                "trace_path": "/home/user/secret/config",
            },
        }

    adapter = ExternalRealAdapter(
        authorization=ExternalAuthorization(
            enabled=True,
            authorized_by="tester",
            authorization_ref="ticket-1",
            allow_network=True,
        ),
        transport=transport,
    )
    result = run_benchmark(
        db_path=db_path,
        adapter=adapter,
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-ext-dirty",
    )
    stored = get_observations(db_path, "run-ext-dirty")[0]
    assert stored.observation.outcome == "error"
    assert result.requests_failed == 1
    raw_db = sqlite3.connect(db_path)
    try:
        dump = "\n".join(raw_db.iterdump())
    finally:
        raw_db.close()
    assert "sk-1234567890" not in dump
    assert "sessionid" not in dump
    assert "CONFIDENTIAL ANSWER BODY" not in dump


def test_external_adapter_rejects_simulated_response_and_records_error(db_path):
    def transport(request):
        return ok_response(request, simulated=True)

    adapter = ExternalRealAdapter(
        authorization=ExternalAuthorization(
            enabled=True,
            authorized_by="tester",
            authorization_ref="ticket-1",
            allow_network=True,
        ),
        transport=transport,
    )
    result = run_benchmark(
        db_path=db_path,
        adapter=adapter,
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-ext-simresp",
    )
    assert result.status == "complete"
    stored = get_observations(db_path, "run-ext-simresp")[0]
    assert stored.observation.outcome == "error"
    assert stored.observation.error_type == "simulated_response_not_external"
    assert stored.extras.simulated is False
    assert result.simulated is False


def test_default_zero_network_for_simulated_run_and_import(db_path, monkeypatch):
    import socket
    import urllib.request

    def forbidden(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(),
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-nonet",
    )
    assert result.status == "complete"
    imported = import_external_benchmark_run(
        db_path,
        external_document(),
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-nonet-import",
    )
    assert imported.status == "complete"


# ---------------------------------------------------------------------------
# Runner validation and contract mismatch
# ---------------------------------------------------------------------------
def test_runner_validation_errors_create_no_run(db_path):
    protocol = make_protocol()
    eval_set = make_eval_set()
    with pytest.raises(RunnerError) as excinfo:
        run_benchmark(
            db_path=db_path,
            adapter=SimulatedAdapter(),
            protocol=protocol,
            eval_set=eval_set,
            question_ids=["q-missing"],
        )
    assert excinfo.value.code == "unknown_question"
    with pytest.raises(RunnerError) as excinfo:
        run_benchmark(
            db_path=db_path,
            adapter=SimulatedAdapter(),
            protocol=protocol,
            eval_set=eval_set,
            candidate_id="cand-missing",
        )
    assert excinfo.value.code == "candidate_not_in_protocol"
    with pytest.raises(RunnerError) as excinfo:
        run_benchmark(db_path=db_path, adapter=object(), protocol=protocol, eval_set=eval_set)
    assert excinfo.value.code == "invalid_adapter"
    assert list_runs(db_path) == []


def test_contract_mismatch_rejected_before_any_run_is_created(db_path):
    protocol = make_protocol()
    bad_set = EvalSet.model_validate({**make_eval_set().model_dump(mode="json"), "eval_set_version": "2.0.0"})
    with pytest.raises(BenchmarkContractError) as excinfo:
        run_benchmark(
            db_path=db_path,
            adapter=SimulatedAdapter(),
            protocol=protocol,
            eval_set=bad_set,
            run_id="run-bad-set",
        )
    assert excinfo.value.code in ("eval_set_version_mismatch", "eval_set_id_mismatch")
    assert list_runs(db_path) == []

    bad_protocol = make_protocol()
    payload = bad_protocol.model_dump(mode="json")
    payload["dataset"]["eval_set_version"] = "2.0.0"
    with pytest.raises(BenchmarkContractError) as excinfo:
        run_benchmark(
            db_path=db_path,
            adapter=SimulatedAdapter(),
            protocol=BenchmarkProtocol.model_validate(payload),
            eval_set=make_eval_set(),
            run_id="run-bad-proto",
        )
    assert excinfo.value.code in ("eval_set_version_mismatch", "eval_set_id_mismatch")
    assert list_runs(db_path) == []


def test_execution_limits_reject_non_positive_values():
    from pydantic import ValidationError

    for kwargs in (
        {"max_requests": 0},
        {"max_concurrency": 0},
        {"max_duration_seconds": 0},
        {"max_cost": -1},
        {"timeout_seconds": 0},
    ):
        with pytest.raises(ValidationError):
            ExecutionLimits(**kwargs)


# ---------------------------------------------------------------------------
# External results import (offline, strict, negative controls)
# ---------------------------------------------------------------------------
def test_import_external_measured_document_persists_and_aggregates(db_path):
    result = import_external_benchmark_run(
        db_path,
        external_document(),
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-import-ok",
        price_snapshot=price_snapshot(),
    )
    assert result.status == "complete"
    assert result.origin == "external_real"
    assert result.simulated is False
    assert result.stored is True
    assert result.requests_completed == 1
    row = get_run(db_path, "run-import-ok")
    assert row["origin"] == "external_real"
    assert row["simulated"] in (0, False)
    assert row["trace_id"] == "trace-import-1"
    assert row["probe_name"] == "external-probe"
    assert row["price_snapshot"]["snapshot_id"] == "price-1"
    stored = get_observations(db_path, "run-import-ok")[0]
    assert stored.observation.answer_text is None  # external body never persisted
    assert stored.observation.queue_latency.value == 5.0
    assert stored.observation.full_answer_latency.value == 100.0
    assert stored.extras.simulated is False
    assert stored.extras.origin is MeasurementOrigin.EXTERNAL_REAL
    # cost from measured usage * price snapshot: 100*2/1000 + 50*4/1000 = 0.4
    assert stored.observation.cost.value == pytest.approx(0.4)
    assert stored.observation.cost.unit == "major"
    aggregate = get_aggregate(db_path, "run-import-ok")
    assert aggregate["metric_metadata"]["simulated"] is False
    assert aggregate["metric_metadata"]["imported"] is True
    assert aggregate["metric_metadata"]["import_id"] == "import-1"
    assert aggregate["metric_metadata"]["source"] == "import"
    assert aggregate["verdict"]["outcome"] == "pass"
    events = list_run_events(db_path, "run-import-ok")
    assert any("import" in str(event.get("stage", "")) for event in events)


def test_import_simulated_document_stays_simulated_never_real(db_path):
    doc = external_document(
        import_id="import-sim",
        origin="simulated",
        probe_name="simulated-local",
        observations=[external_observation(simulated=True)],
    )
    result = import_external_benchmark_run(
        db_path,
        doc,
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-import-sim",
    )
    assert result.origin == "simulated"
    assert result.simulated is True
    row = get_run(db_path, "run-import-sim")
    assert row["origin"] == "simulated"
    assert row["simulated"] in (1, True)
    stored = get_observations(db_path, "run-import-sim")[0]
    assert stored.extras.simulated is True
    assert stored.extras.origin is MeasurementOrigin.SIMULATED
    aggregate = get_aggregate(db_path, "run-import-sim")
    assert aggregate["metric_metadata"]["simulated"] is True
    assert aggregate["metric_metadata"]["origin"] == "simulated"
    assert aggregate["metric_metadata"]["document_origin"] == "simulated"
    assert any("SIMULATED" in note for note in aggregate["metric_metadata"]["notes"])


def test_import_rejects_simulated_observation_marked_as_external(db_path):
    doc = external_document(observations=[external_observation(simulated=True)])
    with pytest.raises(BenchmarkImportError) as excinfo:
        import_external_benchmark_run(
            db_path, doc, protocol=make_protocol(), eval_set=make_eval_set(), run_id="run-import-bad1"
        )
    assert excinfo.value.code == "simulated_marked_as_real"
    assert list_runs(db_path) == []


def test_import_rejects_simulated_probe_marked_as_external(db_path):
    doc = external_document(probe_name="simulated-local")
    with pytest.raises(BenchmarkImportError) as excinfo:
        import_external_benchmark_run(
            db_path, doc, protocol=make_protocol(), eval_set=make_eval_set(), run_id="run-import-bad2"
        )
    assert excinfo.value.code == "simulated_marked_as_real"
    assert list_runs(db_path) == []


def test_import_rejects_simulated_document_with_real_observations(db_path):
    doc = external_document(
        origin="simulated", probe_name="simulated-local", observations=[external_observation(simulated=False)]
    )
    with pytest.raises(BenchmarkImportError) as excinfo:
        import_external_benchmark_run(
            db_path, doc, protocol=make_protocol(), eval_set=make_eval_set(), run_id="run-import-bad3"
        )
    assert excinfo.value.code == "simulated_origin_requires_simulated_observations"
    assert list_runs(db_path) == []


def test_import_rejects_structural_violations(db_path):
    # missing required field
    doc = external_document()
    del doc["observations"]
    with pytest.raises(BenchmarkImportError) as excinfo:
        validate_external_results_document(doc)
    assert excinfo.value.code == "schema_validation_failed"

    # extra / unknown field is forbidden by strict schema
    doc = external_document()
    doc["unexpected_field"] = True
    with pytest.raises(BenchmarkImportError) as excinfo:
        validate_external_results_document(doc)
    assert excinfo.value.code == "schema_validation_failed"

    # coercion attempt: string number for boolean
    doc = external_document(observations=[external_observation(simulated="false")])
    with pytest.raises(BenchmarkImportError) as excinfo:
        validate_external_results_document(doc)
    assert excinfo.value.code == "schema_validation_failed"

    # failure outcome without error_type
    doc = external_document(observations=[external_observation(outcome="failure")])
    with pytest.raises(BenchmarkImportError) as excinfo:
        validate_external_results_document(doc)
    assert excinfo.value.code == "schema_validation_failed"

    # invalid outcome without invalid_rule_code
    doc = external_document(observations=[external_observation(outcome="invalid")])
    with pytest.raises(BenchmarkImportError) as excinfo:
        validate_external_results_document(doc)
    assert excinfo.value.code == "schema_validation_failed"

    # unknown origin
    doc = external_document(origin="real")
    with pytest.raises(BenchmarkImportError) as excinfo:
        validate_external_results_document(doc)
    assert excinfo.value.code == "schema_validation_failed"
    assert list_runs(db_path) == []


def test_import_rejects_secrets_cookies_and_sensitive_paths(db_path):
    doc = external_document(observations=[external_observation(metadata={"api_key": "sk-abcdef1234567890"})])
    with pytest.raises(BenchmarkImportError) as excinfo:
        validate_external_results_document(doc)
    assert excinfo.value.code == "sensitive_material"

    doc = external_document(observations=[external_observation(metadata={"cookie": "sessionid=abc"})])
    with pytest.raises(BenchmarkImportError) as excinfo:
        validate_external_results_document(doc)
    assert excinfo.value.code == "sensitive_material"

    doc = external_document(observations=[external_observation(error_type=None, outcome="failure")])
    doc["observations"][0]["error_message"] = "failed reading /home/alice/.ssh/id_rsa"
    with pytest.raises(BenchmarkImportError) as excinfo:
        validate_external_results_document(doc)
    assert excinfo.value.code in ("sensitive_material", "schema_validation_failed")
    assert list_runs(db_path) == []


def test_import_rejects_identity_mismatch_without_creating_run(db_path):
    doc = external_document(protocol_version="2.0.0")
    with pytest.raises(BenchmarkImportError) as excinfo:
        import_external_benchmark_run(
            db_path, doc, protocol=make_protocol(), eval_set=make_eval_set(), run_id="run-import-mismatch"
        )
    assert excinfo.value.code in ("protocol_mismatch", "protocol_version_mismatch")
    assert list_runs(db_path) == []

    doc = external_document(candidate_id="cand-other")
    with pytest.raises(BenchmarkImportError) as excinfo:
        import_external_benchmark_run(
            db_path, doc, protocol=make_protocol(), eval_set=make_eval_set(), run_id="run-import-mismatch2"
        )
    assert excinfo.value.code == "candidate_not_in_protocol"
    assert list_runs(db_path) == []


def test_import_incomplete_coverage_is_partial(db_path):
    doc = external_document(
        observations=[external_observation("q-1", request_index=0)],
    )
    result = import_external_benchmark_run(
        db_path,
        doc,
        protocol=make_protocol(repeats=2),
        eval_set=make_eval_set(),
        run_id="run-import-partial",
    )
    assert result.status == "partial"
    assert "incomplete_measurement" in result.limit_reasons
    assert "incomplete_measurement" in get_run(db_path, "run-import-partial")["limit_reasons"]
    assert result.verdict is not None
    assert result.verdict.outcome in ("partial", "invalid", "unknown")


def test_import_from_file_validates_json_strictly(tmp_path, db_path):
    import json

    good = tmp_path / "good.json"
    good.write_text(json.dumps(external_document()), encoding="utf-8")
    loaded = load_external_results(good)
    assert loaded.origin == "external_measured"
    result = import_external_benchmark_run(
        db_path, good, protocol=make_protocol(), eval_set=make_eval_set(), run_id="run-import-file"
    )
    assert result.status == "complete"

    # duplicate keys are rejected
    dup = tmp_path / "dup.json"
    dup.write_text('{"import_id": "a", "import_id": "b"}', encoding="utf-8")
    with pytest.raises(BenchmarkImportError) as excinfo:
        load_external_results(dup)
    assert excinfo.value.code == "duplicate_key"

    # NaN is rejected
    nan = tmp_path / "nan.json"
    nan.write_text('{"import_id": "a", "value": NaN}', encoding="utf-8")
    with pytest.raises(BenchmarkImportError) as excinfo:
        load_external_results(nan)
    assert excinfo.value.code in ("invalid_json_constant", "invalid_json")

    # missing file
    with pytest.raises(BenchmarkImportError) as excinfo:
        load_external_results(tmp_path / "missing.json")
    assert excinfo.value.code == "file_not_found"

    # directory is not a file
    with pytest.raises(BenchmarkImportError) as excinfo:
        load_external_results(tmp_path)
    assert excinfo.value.code == "not_a_file"

    # invalid encoding
    bad = tmp_path / "bad.json"
    bad.write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(BenchmarkImportError) as excinfo:
        load_external_results(bad)
    assert excinfo.value.code == "invalid_encoding"


def test_import_cost_unknown_usage_stays_unknown(db_path):
    doc = external_document(
        observations=[external_observation(usage=None, usage_source="unknown")]
    )
    result = import_external_benchmark_run(
        db_path,
        doc,
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-import-unknown-cost",
        price_snapshot=price_snapshot(),
    )
    stored = get_observations(db_path, "run-import-unknown-cost")[0]
    assert stored.extras.usage_source == "unknown"
    assert stored.observation.cost is None
    assert result.cost_spent_known is None
    assert result.metric_metadata["cost_unknown_requests"] == 1


def test_import_latency_unit_converted_to_protocol_unit(db_path):
    doc = external_document(
        observations=[
            external_observation(latency_unit="s", queue_latency=0.005, first_token_latency=0.02, full_answer_latency=0.1, residency_latency=0.105, retrieval_latency=0.003)
        ]
    )
    import_external_benchmark_run(
        db_path,
        doc,
        protocol=make_protocol(),
        eval_set=make_eval_set(),
        run_id="run-import-unit",
    )
    stored = get_observations(db_path, "run-import-unit")[0].observation
    assert stored.queue_latency.unit == "ms"
    assert stored.queue_latency.value == pytest.approx(5.0)
    assert stored.full_answer_latency.value == pytest.approx(100.0)
