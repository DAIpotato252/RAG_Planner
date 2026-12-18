"""阶段 7 可复现体验路径演示（默认零外网、零付费调用）。

在项目根目录运行：

    .\\.venv\\Scripts\\python.exe -X utf8 docs\\demo_stage7.py

脚本只使用临时目录里的 SQLite 数据库，不改动 ``data/`` 与 ``tests/fixtures/``。
价格一律来自 ``tests/fixtures/stage6/test_only_catalogs``（test-only，带标记）。

路径 A（离线模拟探针，全部标记 simulated）：
    协议/评测集严格校验 → SimulatedAdapter 执行 → 指标聚合（Recall/Hit/MRR、
    首字/完整时延 P50/P95、成功率、单位成本）→ 可比较性检查（同协议可比，
    模型/硬件不一致禁止比较）→ 尝试校准被拒（simulated 永不参与正式校准）
    → 说明 simulated 结果不会进入正式报告/推荐。

路径 B（合成测试夹具的合格实测导入 → 校准 → 重新推荐 → 复算）：
    【声明】路径 B 的 observations/external_real run 是为验证
    导入→校准→重新推荐→复算链路而构造的合成测试夹具：
    origin=external_measured 仅用于契约/链路验证，不是真实模型或企业实测数据，
    不得作为真实 PoC/校准依据。
    外部结果文档口径校验（origin=external_measured、simulated=false）
    → 导入并判定 pass → apply_calibration 生成新校准版本 → 新推荐 + 新报告
    → 新报告固定复算 matched；旧报告/旧推荐字节不变。

路径 C（被拒校准案例，均为合成测试夹具）：
    C1 只覆盖部分题目的导入运行（status=partial）→ needs_new_test，估算不归零；
    C2 未达标（verdict=fail）的合成透传夹具运行 → needs_new_test，估算不归零。
"""

from __future__ import annotations

import copy
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db.init_db import init_db  # noqa: E402
from app.schemas.benchmark import (  # noqa: E402
    BenchmarkProtocol,
    EvalSet,
    EstimateValue,
    MetricToEstimateMapping,
)
from app.services.benchmark_adapters import (  # noqa: E402
    SimulatedAdapter,
    SimulatedBehavior,
    validate_external_results_document,
)
from app.services.benchmark_calibration import apply_calibration  # noqa: E402
from app.services.benchmark_contracts import (  # noqa: E402
    validate_eval_set_document,
    validate_metric_mapping_document,
    validate_protocol_document,
)
from app.services.benchmark_metrics import (  # noqa: E402
    PriceSnapshot,
    check_comparability,
)
from app.services.benchmark_runner import (  # noqa: E402
    ExecutionLimits,
    import_external_benchmark_run,
    run_benchmark,
)
from app.services.benchmark_store import get_run  # noqa: E402
from app.services.case_loader import load_case_bundle  # noqa: E402
from app.services.catalog_loader import build_catalog_snapshot  # noqa: E402
from app.services.profile_store import save_company_profile  # noqa: E402
from app.services.recompute import recompute_report  # noqa: E402
from app.services.report_store import (  # noqa: E402
    generate_and_save_report,
    get_report_record,
)

TEST_CATALOG_ROOT = ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
SNAPSHOT_AT = "2026-12-16T00:00:00Z"

LATENCY_FIELD = "candidate.lightweight_api.full_answer_latency_p95"
QUALITY_FIELD = "candidate.lightweight_api.recall_at_k"
CAPACITY_FIELD = "candidate.lightweight_api.storage_capacity_gb"
UNKNOWN_FIELD = "candidate.hybrid.unknown_estimate"


# ---------------------------------------------------------------------------
# 文档构造（与 tests/unit/test_stage7_qa.py 同口径，保证可独立运行）
# ---------------------------------------------------------------------------
def protocol_payload(**overrides) -> dict:
    payload = {
        "protocol_id": "proto-demo-stage7",
        "protocol_version": "1.0.0",
        "title": "Stage 7 demo protocol",
        "objective": "Demonstrate offline simulated and qualified real calibration.",
        "scope_in": ["internal docs QA"],
        "scope_out": ["multi-tenant scale"],
        "candidates": [
            {
                "candidate_id": "cand-demo",
                "display_name": "Candidate cand-demo",
                "measurement_scope": "end_to_end",
                "generation_model": {"model_id": "model-a", "provider": "test-provider"},
                "embedding_model": {"model_id": "embed-1", "provider": "test-provider"},
                "vector_store": {"store_type": "local_faiss"},
                "deployment": {"deployment_mode": "local"},
            }
        ],
        "dataset": {
            "eval_set_id": "eval-demo",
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
                    "hardware_id": "hw-demo",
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
            "request_count": 4,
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
                    "scoring_method_id": "sm-demo",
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
                "method_id": "sm-demo",
                "method_type": "rule_based",
                "description": "deterministic checks",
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
                    "threshold": 0.6,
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
    payload.update(overrides)
    return payload


def question_payload(question_id: str, expected_documents: tuple[str, ...]) -> dict:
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


def eval_set_payload(questions: list[tuple[str, tuple[str, ...]]]) -> dict:
    return {
        "eval_set_id": "eval-demo",
        "eval_set_version": "1.0.0",
        "title": "Stage 7 demo eval set",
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
            question_payload(question_id, documents)
            for question_id, documents in questions
        ],
    }


def mapping_payload() -> dict:
    return {
        "schema_version": "1.0.0",
        "mapping_id": "map-demo",
        "mapping_version": "1.0.0",
        "description": "Stage 7 demo calibration mapping",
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
                        "expected": "hw-demo",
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


def price_snapshot() -> PriceSnapshot:
    return PriceSnapshot.model_validate(
        {
            "snapshot_id": "price-demo",
            "currency": {"code": "CNY"},
            "price_unit": "per_1k_units",
            "prices": {"input_tokens": 2.0, "output_tokens": 4.0},
        }
    )


def external_observation(question_id: str, request_index: int = 0) -> dict:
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


def external_document(question_ids=("q-1",), **overrides) -> dict:
    payload = {
        "schema_version": "1.0.0",
        "import_id": "import-demo",
        "origin": "external_measured",
        "protocol_id": "proto-demo-stage7",
        "protocol_version": "1.0.0",
        "eval_set_id": "eval-demo",
        "eval_set_version": "1.0.0",
        "candidate_id": "cand-demo",
        "probe_name": "external-probe",
        "probe_version": "1.0.0",
        "executor": "ci",
        "trace_id": "trace-demo-1",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "observations": [
            external_observation(question_id, index)
            for index, question_id in enumerate(question_ids)
        ],
        "notes": ["measured by external harness"],
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 公共准备
# ---------------------------------------------------------------------------
def banner(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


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


def report_row(db_path: Path, report_id: str) -> tuple:
    with sqlite3.connect(db_path) as connection:
        return connection.execute(
            "SELECT report_json, report_digest FROM reports WHERE report_id = ?",
            (report_id,),
        ).fetchone()


def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="stage7-demo-"))
    db_path = workdir / "stage7-demo.sqlite3"
    init_db(db_path)
    print(f"临时工作目录: {workdir}")

    # 基线（阶段 6）：case_01 default 画像 + test-only 目录快照 → 报告/推荐
    bundle = load_case_bundle("case_01_low_risk_low_load_low_budget")
    profile = next(v.input for v in bundle.variants if v.variant_id == "default")
    save_company_profile(db_path, profile)
    snapshot = build_catalog_snapshot(
        TEST_CATALOG_ROOT,
        snapshot_id="stage7-demo-snapshot",
        created_at=SNAPSHOT_AT,
        trace_id=profile.trace_id,
    )
    baseline = generate_and_save_report(
        db_path, profile.trace_id, engine_catalog_snapshot=snapshot
    )
    baseline_report_id = baseline["report_id"]
    baseline_recommendation_id = baseline["recommendation_id"]
    print(f"基线报告: {baseline_report_id}  基线推荐: {baseline_recommendation_id}")
    print(f"基线固定复算: {recompute_report(db_path, baseline_report_id).status}")

    # ===================== 路径 A：离线模拟探针 =====================
    banner("路径 A：离线模拟探针（协议 → 执行 → 聚合 → 比较 → 被拒校准）")
    # 先把协议/评测集/映射写成 JSON 文件并严格加载，体验“协议即文档”
    protocol_path = workdir / "protocol.json"
    eval_set_path = workdir / "eval_set.json"
    mapping_path = workdir / "mapping.json"
    protocol_path.write_text(
        json.dumps(protocol_payload(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    eval_set_path.write_text(
        json.dumps(
            eval_set_payload([("q-1", ("doc-1",)), ("q-2", ("doc-1",))]),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    mapping_path.write_text(
        json.dumps(mapping_payload(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    from app.services.benchmark_contracts import load_eval_set, load_metric_mapping, load_protocol

    protocol: BenchmarkProtocol = load_protocol(protocol_path)
    eval_set: EvalSet = load_eval_set(eval_set_path)
    mapping: MetricToEstimateMapping = load_metric_mapping(mapping_path)
    # 同一函数也接受内存 mapping（文档构造演示）
    assert validate_protocol_document(protocol_payload()) is not None
    assert validate_eval_set_document(eval_set_payload([("q-1", ("doc-1",))])) is not None
    assert validate_metric_mapping_document(mapping_payload()) is not None
    print("协议/评测集/映射严格校验通过（版本 1.0.0，无 NaN/重复键/超限）")

    behavior = SimulatedBehavior(timeout_question_ids=(), failure_question_ids=())
    sim_result = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(behavior=behavior, seed=7),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-demo-sim",
        trace_id="trace-demo-sim",
        price_snapshot=price_snapshot(),
    )
    assert sim_result.simulated is True
    assert sim_result.origin == "simulated"
    assert sim_result.metric_metadata["simulated"] is True
    print(
        f"模拟运行 run-demo-sim: status={sim_result.status} outcome={sim_result.outcome} "
        f"origin={sim_result.origin} simulated={sim_result.simulated}"
    )
    agg = sim_result.aggregate_result
    assert agg is not None
    metrics = agg.aggregate_metrics
    print(
        "聚合结果:"
        f" recall@2={_retrieval(agg, 'recall_at_k', 2)}"
        f" hit_rate@2={_retrieval(agg, 'hit_rate_at_k', 2)}"
        f" mrr={_retrieval(agg, 'mrr')}"
    )
    print(
        f"时延(ms): first_token P50={metrics.first_token_latency.p50.value:.1f} "
        f"P95={metrics.first_token_latency.p95.value:.1f} | "
        f"full_answer P50={metrics.full_answer_latency.p50.value:.1f} "
        f"P95={metrics.full_answer_latency.p95.value:.1f}"
    )
    print(
        f"成功率={metrics.success_rate.value:.2f} "
        f"失败率={metrics.failure_rate.value:.2f} "
        f"无效比例={metrics.invalid_ratio.value:.2f} "
        f"单位成本(每成功任务)={metrics.cost_per_successful_task.value}"
    )
    print("模拟运行所有指标标记 simulated=True，绝不参与正式校准/正式报告。")

    # 可比较性：同协议可比；仅模型或硬件不同则不可比
    same = check_comparability(protocol, protocol)
    print(f"可比较性(同协议): comparable={same.comparable} reasons={len(same.reasons)}")
    assert same.comparable is True
    other_model = BenchmarkProtocol.model_validate(
        protocol_payload(
            candidates=[
                {
                    **protocol_payload()["candidates"][0],
                    "generation_model": {"model_id": "model-b", "provider": "test-provider"},
                }
            ]
        )
    )
    mismatch = check_comparability(protocol, other_model)
    print(
        f"可比较性(更换生成模型): comparable={mismatch.comparable} "
        f"reasons={[reason.code for reason in mismatch.reasons]}"
    )
    assert mismatch.comparable is False
    other_hw = protocol_payload()
    other_hw["environment"] = copy.deepcopy(other_hw["environment"])
    other_hw["environment"]["hardware"][0]["hardware_id"] = "hw-other"
    hw_outcome = check_comparability(
        protocol, BenchmarkProtocol.model_validate(other_hw)
    )
    print(
        f"可比较性(更换硬件): comparable={hw_outcome.comparable} "
        f"reasons={[reason.code for reason in hw_outcome.reasons]}"
    )
    assert hw_outcome.comparable is False

    # 路径 A 收尾：模拟运行尝试校准 → 被拒（simulated 永不校准）
    sim_cal = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-demo-sim",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
        created_at="2026-12-16T01:00:00Z",
        version_id="calver-demo-sim",
    )
    print(
        f"模拟运行申请校准: status={sim_cal.status} "
        f"reasons={_format_reasons(sim_cal.reasons)} "
        f"new_report={sim_cal.version.new_report_id}"
    )
    assert sim_cal.status == "needs_new_test"
    assert sim_cal.reasons[0].code == "simulated_origin"
    assert sim_cal.version.new_report_id is None
    assert sim_cal.version.estimates[LATENCY_FIELD] == baseline_estimates()[LATENCY_FIELD]
    print("模拟运行被拒，基线估算原样保留（不归零），未生成新报告/新推荐。")

    # ===================== 路径 B：合格实测导入 =====================
    banner("路径 B：合格实测结果导入（合成测试夹具；口径校验 → 校准 → 新推荐/新报告 → 复算）")
    print(
        "【声明】路径 B 的 observations/external_real run 是为验证导入→校准→重新推荐→复算"
        "链路而构造的合成测试夹具；origin=external_measured 仅用于契约/链路验证，"
        "不是真实模型或企业实测数据，不得作为真实 PoC/校准依据。"
    )
    document_payload = external_document(question_ids=("q-1", "q-2"))
    # 口径校验：mapping 已加载，模拟“先校验协议/评测集身份再导入”的边界
    document = validate_external_results_document(
        document_payload, source="demo-import"
    )
    print(
        f"导入文档校验通过: origin={document.origin} simulated={document.simulated} "
        f"observations={len(document.observations)} "
        "(合成测试夹具；origin=external_measured 仅用于链路验证，非真实实测数据)"
    )
    imported = import_external_benchmark_run(
        db_path,
        document_payload,
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-demo-real",
        price_snapshot=price_snapshot(),
    )
    print(
        f"导入运行 run-demo-real: status={imported.status} outcome={imported.outcome} "
        f"origin={imported.origin} simulated={imported.simulated}"
    )
    assert imported.status == "complete"
    assert imported.outcome == "pass"
    assert imported.origin == "external_real"

    before_report = report_row(db_path, baseline_report_id)
    before_recompute = recompute_report(db_path, baseline_report_id)
    assert before_recompute.status == "matched"

    calibration = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-demo-real",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
        created_at="2026-12-16T01:00:00Z",
        version_id="calver-demo-real",
    )
    print(
        f"校准: status={calibration.status} reasons={len(calibration.reasons)} "
        f"applied_fields={calibration.version.applied_fields}"
    )
    assert calibration.status == "calibrated"
    calibrated_estimates = calibration.version.estimates
    print(
        f"实测校准后: {LATENCY_FIELD} lower/upper="
        f"{calibrated_estimates[LATENCY_FIELD].lower}/{calibrated_estimates[LATENCY_FIELD].upper}"
        f" unit={calibrated_estimates[LATENCY_FIELD].unit}"
    )
    print(
        f"实测校准后: {QUALITY_FIELD} lower/upper="
        f"{calibrated_estimates[QUALITY_FIELD].lower}/{calibrated_estimates[QUALITY_FIELD].upper}"
    )
    print(
        f"未映射字段保留基线: capacity={calibrated_estimates[CAPACITY_FIELD]} "
        f"unknown={calibrated_estimates[UNKNOWN_FIELD].value_status}"
    )
    recalc = calibration.recalculation
    assert recalc is not None
    print(
        f"重新推荐/报告: new_recommendation={recalc.new_recommendation_id} "
        f"new_report={recalc.new_report_id} "
        f"recompute={recalc.recompute_status} differences={recalc.recompute_differences}"
    )
    assert recalc.recompute_status == "matched"
    assert recalc.recompute_differences == 0
    assert recalc.new_report_id != baseline_report_id
    assert recalc.new_recommendation_id != baseline_recommendation_id

    new_report = get_report_record(db_path, recalc.new_report_id)
    provenance = new_report["report"]["provenance"]
    assert provenance is not None
    print(
        "新报告 provenance: "
        f"run_ids={provenance['run_ids']} "
        f"trace_ids={provenance['benchmark_trace_ids']} "
        f"calibration_version_id={provenance['calibration_version_id']} "
        f"baseline_report_id={provenance['baseline_report_id']} "
        f"metric_changes={[c['estimate_field'] for c in provenance['metric_changes']]}"
    )
    new_recompute = recompute_report(db_path, recalc.new_report_id)
    print(f"新报告固定复算: status={new_recompute.status}")
    assert new_recompute.status == "matched"
    assert list(new_recompute.differences) == []
    old_recompute = recompute_report(db_path, baseline_report_id)
    assert old_recompute.status == "matched"
    assert report_row(db_path, baseline_report_id) == before_report
    print("旧报告/旧推荐字节未变（基线报告 digest 与复算结果保持一致）。")

    # ===================== 路径 C：被拒校准案例 =====================
    banner("路径 C：被拒校准案例（partial 导入、未达标合成透传夹具）")
    # C1：只覆盖 q-1，而评测集要求 q-1 与 q-2 → partial，不能校准
    partial_eval_set = EvalSet.model_validate(
        eval_set_payload([("q-1", ("doc-1",)), ("q-2", ("doc-2",))])
    )
    partial_doc = external_document(question_ids=("q-1",), trace_id="trace-demo-partial")
    partial_import = import_external_benchmark_run(
        db_path,
        partial_doc,
        protocol=protocol,
        eval_set=partial_eval_set,
        run_id="run-demo-partial",
        price_snapshot=price_snapshot(),
    )
    print(
        f"C1 部分覆盖导入: status={partial_import.status} "
        f"limit_reasons={partial_import.limit_reasons}"
    )
    assert partial_import.status == "partial"
    partial_cal = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=protocol,
        run_id="run-demo-partial",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=partial_eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
        created_at="2026-12-16T01:00:00Z",
        version_id="calver-demo-partial",
    )
    print(
        f"C1 校准被拒: status={partial_cal.status} "
        f"reasons={_format_reasons(partial_cal.reasons)} "
        f"new_report={partial_cal.version.new_report_id}"
    )
    assert partial_cal.status == "needs_new_test"
    assert partial_cal.reasons[0].code == "run_partial"
    assert partial_cal.version.new_report_id is None
    assert partial_cal.version.estimates == baseline_estimates()

    # C2：合成透传夹具运行（origin=external_real 仅用于链路验证）但
    #     recall@2 = 0.5 < 阈值 0.9 → verdict=fail，不能校准
    strict_payload = protocol_payload()
    strict_payload["thresholds"]["pass_criteria"][0]["threshold"] = 0.9
    strict_protocol = BenchmarkProtocol.model_validate(strict_payload)
    strict_eval_set = EvalSet.model_validate(
        eval_set_payload([("q-1", ("doc-1", "doc-2"))])
    )
    fail_doc = external_document(
        question_ids=("q-1",), trace_id="trace-demo-fail-verdict"
    )
    fail_import = import_external_benchmark_run(
        db_path,
        fail_doc,
        protocol=strict_protocol,
        eval_set=strict_eval_set,
        run_id="run-demo-fail",
        price_snapshot=price_snapshot(),
    )
    print(
        f"C2 未达标合成透传夹具运行: status={fail_import.status} outcome={fail_import.outcome} "
        f"(recall@2={_retrieval(fail_import.aggregate_result, 'recall_at_k', 2)} < 0.9)"
    )
    assert fail_import.outcome == "fail"
    fail_cal = apply_calibration(
        db_path,
        mapping=mapping,
        protocol=strict_protocol,
        run_id="run-demo-fail",
        baseline_report_id=baseline_report_id,
        baseline_estimates=baseline_estimates(),
        eval_set=strict_eval_set,
        target_template_id="lightweight_api",
        score_targets={LATENCY_FIELD: 100.0, "quality": 2.0},
        created_at="2026-12-16T01:00:00Z",
        version_id="calver-demo-fail",
    )
    print(
        f"C2 校准被拒: status={fail_cal.status} "
        f"reasons={_format_reasons(fail_cal.reasons)} "
        f"new_report={fail_cal.version.new_report_id}"
    )
    assert fail_cal.status == "needs_new_test"
    assert fail_cal.reasons[0].code == "verdict_not_pass"
    assert fail_cal.version.new_report_id is None
    assert fail_cal.version.estimates == baseline_estimates()
    print("C1/C2 均未生成新报告/新推荐，估算字段原样保留，绝不写成 0。")

    # ===================== 安全边界小结 =====================
    banner("安全边界小结")
    # 限额 partial：max_requests=1 限制模拟探针，保留已采集部分
    limited = run_benchmark(
        db_path=db_path,
        adapter=SimulatedAdapter(seed=7),
        protocol=protocol,
        eval_set=eval_set,
        run_id="run-demo-limited",
        trace_id="trace-demo-limited",
        limits=ExecutionLimits(max_requests=1),
    )
    print(
        f"限额运行(max_requests=1): status={limited.status} "
        f"limit_reasons={limited.limit_reasons} simulated={limited.simulated}"
    )
    assert limited.status == "partial"
    # 未授权外部适配器默认拒绝，不创建 run
    from app.services.benchmark_adapters import AdapterBoundaryError, ExternalRealAdapter

    try:
        run_benchmark(
            db_path=db_path,
            adapter=ExternalRealAdapter(),
            protocol=protocol,
            eval_set=eval_set,
            run_id="run-demo-ext",
            trace_id="trace-demo-ext",
        )
        raise AssertionError("unauthorised external adapter must be refused")
    except AdapterBoundaryError as exc:
        print(f"未授权外部适配器被拒: code={exc.code}，未创建 run")
    assert get_run(db_path, "run-demo-ext") is None
    print("全程零外网、零付费调用；simulated 结果只存在于模拟运行记录中。")

    print()
    print("阶段 7 体验路径演示全部通过（A 模拟 / B 合格实测校准 / C 被拒校准）。")
    return 0


def _retrieval(aggregate_result, metric_name: str, k: int | None = None):
    for item in aggregate_result.aggregate_metrics.retrieval_metrics:
        if item.metric_name == metric_name and item.k == k:
            return item.value.value
    raise AssertionError(f"metric {metric_name}@{k} not reported")


def _format_reasons(reasons) -> list[str]:
    """按 (code, category) 聚合拒绝原因用于打印，并附带涉及的 estimate_field。

    只做展示层去重；持久化的 per-entry CalibrationReason 与拒绝语义不受影响。
    """
    grouped: dict[tuple[str, str], list[str | None]] = {}
    for reason in reasons:
        grouped.setdefault((reason.code, reason.category), []).append(reason.estimate_field)
    formatted: list[str] = []
    for (code, category), fields in grouped.items():
        label = f"{code}/{category}"
        if len(fields) > 1:
            label += f" ×{len(fields)}"
        unique_fields = sorted({field for field in fields if field})
        if unique_fields:
            label += f" [{', '.join(unique_fields)}]"
        formatted.append(label)
    return formatted


if __name__ == "__main__":
    raise SystemExit(main())
