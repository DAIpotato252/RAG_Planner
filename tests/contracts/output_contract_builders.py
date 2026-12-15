"""Shared builders for the Recommendation/Report contract tests.

These are test helpers only: no business logic, no ranking, no cost
calculation.  They construct minimal, internally consistent instances of the
output contracts from the T3 runtime models so tests can focus on one
invariant at a time.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from app.schemas.common import (
    FormulaReference,
    Issue,
    canonical_json_digest,
)
from app.schemas.company_profile import (
    COMPANY_PROFILE_SCHEMA_ID,
    CompanyProfile,
)
from app.schemas.recommendation import (
    RECOMMENDATION_SCHEMA_ID,
    CostEstimate,
    ExcludedOption,
    GeneratedSolution,
    NoSolution,
    NoSolutionReason,
    QualityGateReference,
    Recommendation,
    RecommendationReferences,
    ResourceRequirement,
    Risk,
    SolutionComponent,
    TierGenerationStatus,
    TierName,
    TierResult,
)
from app.schemas.report import (
    REPORT_SCHEMA_ID,
    CalculationSnapshot,
    CatalogSnapshot,
    ConfirmationItem,
    DerivedParameter,
    InputSnapshot,
    OutputContractVersion,
    PocStep,
    RecalculationInfo,
    Report,
    ReportDisplay,
    ReportSection,
    ReportStatus,
    ReportTraceability,
    ReportVersionStamp,
    RuleSnapshot,
    SECTION_DEFAULT_TITLES,
    SECTION_ORDER,
)

ROOT = Path(__file__).resolve().parents[2]
PROFILES_DIR = ROOT / "tests" / "fixtures" / "profiles"

SOURCE_VERSIONS = {
    "profile_schema": "1.0.0",
    "catalog_snapshot": "catalog-2026-12-15",
    "rule_set": "rules-1.0.0",
}
PRICE_SNAPSHOT_ID = "price_snapshot_2026_12_15"
RULE_SET_ID = "rules_rag_mvp"
RULE_SET_VERSION = "1.0.0"
CATALOG_SNAPSHOT_ID = "catalog_2026_12_15"
QUALITY_GATE_ID = "quality_floor_default"
QUALITY_GATE_VERSION = "1.0.0"
FORMULA_ID = "cost_formula_estimate"
FORMULA_VERSION = "1.0.0"
CREATED_AT = "2026-12-15T03:00:00Z"
RULE_SNAPSHOT_ID = "rule_snapshot_001"
RULE_CATALOG_VERSION = "catalog-1.0.0"
CALCULATION_SNAPSHOT_ID = "calculation_snapshot_001"


# ---------------------------------------------------------------------------
# CompanyProfile => InputSnapshot
# ---------------------------------------------------------------------------
def load_profile_raw(name: str = "minimal") -> dict[str, Any]:
    with (PROFILES_DIR / f"{name}.json").open(encoding="utf-8") as handle:
        return json.load(handle)


def load_profile(name: str = "minimal") -> CompanyProfile:
    return CompanyProfile.model_validate(load_profile_raw(name))


def make_input_snapshot(
    profile_name: str = "minimal", snapshot_id: str = "snapshot_profile_001"
) -> InputSnapshot:
    raw = load_profile_raw(profile_name)
    profile = CompanyProfile.model_validate(raw)
    return InputSnapshot(
        snapshot_id=snapshot_id,
        trace_id=profile.trace_id,
        schema_version="1.0.0",
        captured_at=raw["created_at"],
        canonical_sha256=canonical_json_digest(raw),
        profile=raw,
    )


def make_rule_snapshot(
    snapshot_id: str = RULE_SNAPSHOT_ID,
    rule_set_id: str = RULE_SET_ID,
    rule_set_version: str = RULE_SET_VERSION,
) -> RuleSnapshot:
    content = {
        "rule_set_id": rule_set_id,
        "rule_set_version": rule_set_version,
        "rules": [
            {
                "rule_id": "require_private_data_boundary",
                "rule_version": "1.0.0",
            }
        ],
    }
    return RuleSnapshot(
        snapshot_id=snapshot_id,
        schema_version="1.0.0",
        source="rules/rule_set.yaml",
        content_sha256=canonical_json_digest(content),
        content=content,
        rule_set_id=rule_set_id,
        rule_set_version=rule_set_version,
    )


def make_catalog_snapshot(
    snapshot_id: str = CATALOG_SNAPSHOT_ID,
    catalog_version: str = RULE_CATALOG_VERSION,
) -> CatalogSnapshot:
    content = {
        "catalog_snapshot_id": snapshot_id,
        "catalog_version": catalog_version,
        "entries": [],
    }
    return CatalogSnapshot(
        snapshot_id=snapshot_id,
        schema_version="1.0.0",
        source="catalogs/catalog.yaml",
        content_sha256=canonical_json_digest(content),
        content=content,
        catalog_version=catalog_version,
    )


def make_calculation_snapshot(
    *,
    cost_status: str = "estimated",
    currency_code: str = "CNY",
    monthly_lower: float = 5000.0,
    formula_id: str = FORMULA_ID,
    formula_version: str = FORMULA_VERSION,
    price_snapshot_id: str = PRICE_SNAPSHOT_ID,
    snapshot_id: str = CALCULATION_SNAPSHOT_ID,
) -> CalculationSnapshot:
    """Calculation snapshot that keeps an unknown cost visibly unknown."""
    unknown = cost_status == "unknown"
    return CalculationSnapshot(
        snapshot_id=snapshot_id,
        schema_version="1.0.0",
        source="calculation/cost_formula.yaml",
        formula_id=formula_id,
        formula_version=formula_version,
        input_references=[
            "deployment.servers",
            "budget_preferences.monthly_budget",
            f"price_snapshot:{price_snapshot_id}",
        ],
        parameters={"quantity": 1, "period": "monthly"},
        unit=f"{currency_code}_per_month",
        result_status="unknown" if unknown else "known",
        result=None if unknown else monthly_lower,
        price_snapshot_id=price_snapshot_id,
    )


# ---------------------------------------------------------------------------
# Recommendation builders
# ---------------------------------------------------------------------------
def currency(code: str = "CNY") -> dict[str, Any]:
    return {"code": code}


def money_range(
    lower: float | None,
    upper: float | None,
    *,
    currency_code: str = "CNY",
    lower_inclusive: bool = True,
    upper_inclusive: bool = True,
    unknown: bool = False,
) -> dict[str, Any]:
    if unknown:
        return {
            "value_status": "unknown",
            "currency": currency(currency_code),
            "unit": "major",
        }
    return {
        "value_status": "known",
        "lower": lower,
        "upper": upper,
        "lower_inclusive": lower_inclusive,
        "upper_inclusive": upper_inclusive,
        "currency": currency(currency_code),
        "unit": "major",
    }


def cost_estimate(
    status: str = "estimated",
    *,
    one_time_known: bool = True,
    monthly_known: bool = True,
    one_time: tuple[float, float] = (80000.0, 120000.0),
    monthly: tuple[float, float] = (8000.0, 12000.0),
    currency_code: str = "CNY",
    price_snapshot_id: str = PRICE_SNAPSHOT_ID,
    formula_id: str = FORMULA_ID,
    formula_version: str = FORMULA_VERSION,
) -> dict[str, Any]:
    if status == "unknown":
        one_time_known = False
        monthly_known = False
    return {
        "status": status,
        "currency": currency(currency_code),
        "one_time": {
            "period": "one_time",
            "amount": money_range(
                one_time[0] if one_time_known else None,
                one_time[1] if one_time_known else None,
                currency_code=currency_code,
                unknown=not one_time_known,
            ),
        },
        "monthly": {
            "period": "monthly",
            "amount": money_range(
                monthly[0] if monthly_known else None,
                monthly[1] if monthly_known else None,
                currency_code=currency_code,
                unknown=not monthly_known,
            ),
        },
        "price_snapshot_id": price_snapshot_id,
        "formula_id": formula_id,
        "formula_version": formula_version,
        "region": "中国大陆",
        "tax_basis": "不含税",
        "includes_operations": True,
        "includes_monitoring": True,
        "includes_manual_review": False,
        "included_categories": [
            "vector_index_storage",
            "generation_inference",
            "monitoring_and_evaluation",
        ],
        "excluded_categories": ["manual_review", "network"],
        "confidence": "medium",
        "assumptions": ["价格快照固定为测试用示例值"],
        "notes": [],
    }


def quality_gate(
    gate_id: str = QUALITY_GATE_ID,
    gate_version: str = QUALITY_GATE_VERSION,
) -> dict[str, Any]:
    return {"gate_id": gate_id, "gate_version": gate_version, "verdict": "passed"}


def risk(
    code: str = "ocr_quality",
    *,
    tier_scope: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "risk_code": code,
        "summary": "扫描件 OCR 质量风险",
        "description": "扫描件占比高时 OCR 识别质量可能不达标。",
        "impact": "影响检索召回和答案引用准确性。",
        "severity": "medium",
        "mitigation": "PoC 阶段抽样评估 OCR 准确率，并设置人工复核兜底。",
        "field_paths": ["documents.scan_ratio"],
        "rule_refs": [{"rule_id": "risk_rule_ocr", "rule_version": "1.0.0"}],
        "tier_scope": list(tier_scope or []),
    }


def resource_requirement() -> dict[str, Any]:
    return {
        "resource_type": "gpu_memory",
        "description": "单卡可用显存不得低于整机需求",
        "value_status": "unknown",
        "value": None,
        "unit": "GB",
        "basis": "企业未填写当前可用显存，不假设空闲",
    }


def solution_for_tier(
    tier: str,
    *,
    cost_status: str = "estimated",
    currency_code: str = "CNY",
    price_snapshot_id: str = PRICE_SNAPSHOT_ID,
    gate_id: str = QUALITY_GATE_ID,
    gate_version: str = QUALITY_GATE_VERSION,
    formula_id: str = FORMULA_ID,
    formula_version: str = FORMULA_VERSION,
    one_time: tuple[float, float] | None = None,
    monthly: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Deterministic, distinct per-tier solution payload for tests."""
    scaling = {"economic": 1.0, "balanced": 1.6, "high_quality": 2.4}[tier]
    one_time = one_time or (50000.0 * scaling, 80000.0 * scaling)
    monthly = monthly or (5000.0 * scaling, 8000.0 * scaling)
    return {
        "architecture_template_id": f"arch_{tier}",
        "architecture_template_version": "1.0.0",
        "summary": f"{tier} 档测试方案：私有化检索增强生成",
        "components": [
            {
                "component_id": f"component_{tier}_generation_model",
                "component_name": f"{tier} 生成模型",
                "component_type": "generation_model",
                "role": "基于检索片段生成带引用的回答",
                "configuration": {"model_ref": f"model_{tier}"},
                "quantity": 1,
            },
            {
                "component_id": f"component_{tier}_vector_store",
                "component_name": f"{tier} 向量存储",
                "component_type": "vector_store",
                "role": "保存向量索引和检索元数据",
                "configuration": {"mode": "embedded"},
            },
        ],
        "resource_requirements": [resource_requirement()],
        "cost_estimate": cost_estimate(
            cost_status,
            one_time_known=(cost_status != "unknown"),
            monthly_known=(cost_status != "unknown"),
            one_time=tuple(one_time),
            monthly=tuple(monthly),
            currency_code=currency_code,
            price_snapshot_id=price_snapshot_id,
            formula_id=formula_id,
            formula_version=formula_version,
        ),
        "rationale": [f"按 {tier} 档口径生成的测试理由。"],
        "confidence": "medium",
        "risks": [risk(tier_scope=[tier])],
        "assumptions": ["假设企业允许在本地部署模型。"],
        "quality_gate": quality_gate(gate_id, gate_version),
    }


def not_generated_tier(
    tier: str, reason: str = "预算上限下该档位成本不可接受。"
) -> dict[str, Any]:
    return {
        "tier": tier,
        "status": "not_generated",
        "solution": None,
        "not_generated_reason": reason,
        "unlock_conditions": ["提高一次性预算或降低质量门槛后重新评估。"],
    }


def generated_tier(tier: str, **solution_kwargs: Any) -> dict[str, Any]:
    return {
        "tier": tier,
        "status": "generated",
        "solution": solution_for_tier(tier, **solution_kwargs),
        "not_generated_reason": None,
        "unlock_conditions": [],
    }


def generated_tiers_for_status(
    status: str, *, cost_status: str = "estimated", **solution_common: Any
) -> list[str]:
    if status == "recommended":
        return ["economic", "balanced", "high_quality"]
    if status == "partial":
        return ["economic", "balanced"]
    return []


def excluded_option() -> dict[str, Any]:
    return {
        "candidate": {
            "candidate_id": "candidate_local_gpu_7b",
            "candidate_name": "本地无 GPU 的 7B 模型方案",
            "candidate_type": "architecture_template",
        },
        "reason_code": "gpu_unavailable",
        "message": "设备路径未知且未确认可用 GPU，不能假设 GPU 可用。",
        "rule_id": "exclude_local_inference_without_gpu",
        "rule_version": "1.0.0",
        "field_paths": ["deployment.device_path"],
        "tier_scope": ["economic"],
    }


def no_solution_block(blocked: bool = False) -> dict[str, Any]:
    return {
        "summary": (
            "存在硬冲突，不能给出推荐方案。"
            if blocked
            else "在现有硬约束与目录下不存在可行方案。"
        ),
        "reasons": [
            {
                "reason_code": (
                    "forbidden_egress" if blocked else "budget_exceeded"
                ),
                "message": (
                    "数据禁止出域，但部署方式选择了公共模型 API。"
                    if blocked
                    else "所有可行候选都超过硬预算上限。"
                ),
                "rule": {
                    "rule_id": (
                        "require_private_data_boundary"
                        if blocked
                        else "budget_hard_cap"
                    ),
                    "rule_version": "1.0.0",
                },
            }
        ],
        "unmet_conditions": ["数据边界不允许使用公共模型 API。"],
        "unlock_conditions": [
            "将数据出域边界改为允许，或改用企业内网部署后重新评估。"
        ],
        "missing_information": [],
        "blocking_conflict_codes": (
            ["data_egress_public_api_conflict"] if blocked else []
        ),
    }


def make_recommendation(
    status: str = "recommended",
    *,
    cost_status: str = "estimated",
    generated_tiers: list[str] | None = None,
    price_snapshot_id: str = PRICE_SNAPSHOT_ID,
    currency_code: str = "CNY",
    gate_id: str = QUALITY_GATE_ID,
    gate_version: str = QUALITY_GATE_VERSION,
    profile_name: str = "minimal",
    trace_id: str | None = None,
    recommendation_id: str = "recommendation_test_001",
) -> Recommendation:
    raw_profile = load_profile_raw(profile_name)
    profile = CompanyProfile.model_validate(raw_profile)
    trace = trace_id or profile.trace_id
    if generated_tiers is None:
        generated_tiers = generated_tiers_for_status(status)
    tiers: list[dict[str, Any]] = []
    for tier in TierName:
        if tier.value in generated_tiers:
            tiers.append(
                generated_tier(
                    tier.value,
                    cost_status=cost_status,
                    currency_code=currency_code,
                    price_snapshot_id=price_snapshot_id,
                    gate_id=gate_id,
                    gate_version=gate_version,
                )
            )
        else:
            tiers.append(not_generated_tier(tier.value))
    payload: dict[str, Any] = {
        "id": recommendation_id,
        "schema_version": "1.0.0",
        "created_at": CREATED_AT,
        "source_versions": profile.model_dump(mode="json")["source_versions"],
        "assumptions": ["推荐契约测试样例，不代表真实目录与价格。"],
        "confidence": "medium",
        "trace_id": trace,
        "references": {
            "input_trace_id": trace,
            "input_snapshot_id": "snapshot_profile_001",
            "rule_snapshot_id": "rule_snapshot_001",
            "catalog_snapshot_id": CATALOG_SNAPSHOT_ID,
            "calculation_snapshot_id": "calculation_snapshot_001",
            "rule_set_id": RULE_SET_ID,
            "rule_set_version": RULE_SET_VERSION,
        },
        "status": status,
        "tiers": tiers,
        "excluded_options": [excluded_option()] if status != "recommended" else [],
        "risks": [risk()],
        "required_confirmations": [],
        "missing_information": [],
        "warnings": [],
        "no_solution": (
            no_solution_block(status == "blocked_by_hard_conflict")
            if status in {"no_suitable_solution", "blocked_by_hard_conflict"}
            else None
        ),
    }
    return Recommendation.model_validate(payload)


# ---------------------------------------------------------------------------
# Report builders
# ---------------------------------------------------------------------------
REPORT_STATUS_BY_RECOMMENDATION = {
    "recommended": "complete",
    "partial": "partial_with_rationale",
    "no_suitable_solution": "no_solution",
    "blocked_by_hard_conflict": "blocked_by_hard_conflict",
}


def make_sections() -> list[dict[str, Any]]:
    return [
        {
            "section_code": code.value,
            "title": SECTION_DEFAULT_TITLES[code],
            "display_order": index + 1,
            "content_markdown": f"{SECTION_DEFAULT_TITLES[code]}（测试用正文，含用户文本 <原样保存>）。",
            "key_points": [],
        }
        for index, code in enumerate(SECTION_ORDER)
    ]


def make_report(
    recommendation_status: str = "recommended",
    *,
    cost_status: str = "estimated",
    profile_name: str = "minimal",
    generated_tiers: list[str] | None = None,
    report_id: str = "report_test_001",
    recommendation_id: str = "recommendation_test_001",
    snapshot_id: str = "snapshot_profile_001",
) -> Report:
    rec = make_recommendation(
        recommendation_status,
        cost_status=cost_status,
        generated_tiers=generated_tiers,
        profile_name=profile_name,
        recommendation_id=recommendation_id,
    )
    rec_json = rec.model_dump(mode="json")
    profile_raw = load_profile_raw(profile_name)
    profile = CompanyProfile.model_validate(profile_raw)
    snapshot = make_input_snapshot(profile_name, snapshot_id)
    rule_snapshot = make_rule_snapshot()
    catalog_snapshot = make_catalog_snapshot()
    status = REPORT_STATUS_BY_RECOMMENDATION[recommendation_status]

    tiers = rec_json["tiers"]
    generated = [tier for tier in tiers if tier["status"] == "generated"]
    if generated:
        chosen = generated[0]
        plan = deepcopy(chosen["solution"])
        cost = plan["cost_estimate"]
        recalculation = {
            "cost_status": cost["status"],
            "formula_id": cost["formula_id"],
            "formula_version": cost["formula_version"],
            "price_snapshot_id": cost["price_snapshot_id"],
            "regime": "测试用固定价格快照，非正式估算。",
            "formula_parameters": {"quantity": 1},
            "steps": ["读取价格快照", "按公式汇总一次性与月度成本"],
            "deterministic": True,
        }
        mvt = chosen["tier"]
        poc_steps = [
            {
                "step_no": 1,
                "title": "检索质量抽样",
                "goal": "验证检索命中率满足验收门槛",
                "method": "抽取 50 个问题，人工判定期望文档与命中情况",
                "pass_criteria": "命中率达到预设阈值",
                "data_needed": ["测试问题集"],
            }
        ]
        gate = plan["quality_gate"]
        formulas = [{"formula_id": cost["formula_id"], "formula_version": cost["formula_version"]}]
        quality_gate_id = gate["gate_id"]
        quality_gate_version = gate["gate_version"]
        monthly_lower = cost["monthly"]["amount"].get("lower")
        calculation_snapshot = make_calculation_snapshot(
            cost_status=cost["status"],
            currency_code=cost["currency"]["code"],
            monthly_lower=0.0 if monthly_lower is None else monthly_lower,
            formula_id=cost["formula_id"],
            formula_version=cost["formula_version"],
            price_snapshot_id=cost["price_snapshot_id"],
        )
    else:
        chosen = None
        plan = None
        cost = None
        recalculation = None
        mvt = None
        poc_steps = []
        formulas = []
        quality_gate_id = QUALITY_GATE_ID
        quality_gate_version = QUALITY_GATE_VERSION
        calculation_snapshot = make_calculation_snapshot(cost_status="unknown")

    payload: dict[str, Any] = {
        "id": report_id,
        "schema_version": "1.0.0",
        "created_at": CREATED_AT,
        "source_versions": profile.model_dump(mode="json")["source_versions"],
        "assumptions": ["报告契约测试样例。"],
        "confidence": "medium",
        "trace_id": rec_json["trace_id"],
        "recommendation_id": rec_json["id"],
        "status": status,
        "title": "RAG Planner 推荐报告（测试样例）",
        "tiers": tiers,
        "minimum_viable_tier": mvt,
        "minimum_plan": plan,
        "cost_summary": cost,
        "recalculation": recalculation,
        "sections": make_sections(),
        "derived_parameters": [
            {
                "name": "峰值请求速率",
                "symbol": "peak_qps",
                "value_status": "known",
                "value": 0.5,
                "unit": "requests_per_second",
                "basis": "按日活与人均问题数推导的测试值。",
                "formula": "peak_qps = daily_requests * peak_factor / active_seconds",
                "assumptions": ["假设峰值系数为测试值。"],
                "source_field_paths": ["workload.daily_active_users"],
            },
            {
                "name": "可用 GPU 显存",
                "symbol": None,
                "value_status": "unknown",
                "value": None,
                "unit": "GB",
                "basis": "输入未提供可用显存，不假设空闲。",
                "formula": None,
                "assumptions": [],
                "source_field_paths": ["deployment.device_path"],
            },
        ],
        "poc_validation_steps": poc_steps,
        "input_snapshot": snapshot.model_dump(mode="json"),
        "rule_snapshot": rule_snapshot.model_dump(mode="json"),
        "catalog_snapshot": catalog_snapshot.model_dump(mode="json"),
        "calculation_snapshot": calculation_snapshot.model_dump(mode="json"),
        "confirmations": [
            {
                "code": "unknown_data_boundary_public_api_confirmation",
                "message": "数据出域边界为 unknown，未确认前不得视作允许公共 API。",
                "field_paths": ["security.user_query_egress_allowed"],
                "status": "pending",
                "suggestion": "请确认用户问题是否允许发送至公共模型 API。",
            }
        ],
        "unknowns": [],
        "excluded_options": rec_json["excluded_options"],
        "risks": rec_json["risks"],
        "missing_information": rec_json["missing_information"],
        "no_solution": rec_json["no_solution"],
        "traceability": {
            "profile_snapshot_id": snapshot_id,
            "recommendation_id": rec_json["id"],
            "recommendation_references": rec_json["references"],
            "rule_digest": rule_snapshot.content_sha256,
            "catalog_digest": catalog_snapshot.content_sha256,
        },
        "version_stamp": {
            "contracts": [
                {
                    "contract": "company_profile",
                    "schema_version": "1.0.0",
                    "schema_id": COMPANY_PROFILE_SCHEMA_ID,
                },
                {
                    "contract": "recommendation",
                    "schema_version": "1.0.0",
                    "schema_id": RECOMMENDATION_SCHEMA_ID,
                },
                {
                    "contract": "report",
                    "schema_version": "1.0.0",
                    "schema_id": REPORT_SCHEMA_ID,
                },
            ],
            "rule_set_id": RULE_SET_ID,
            "rule_set_version": RULE_SET_VERSION,
            "catalog_snapshot_id": CATALOG_SNAPSHOT_ID,
            "quality_gate_id": quality_gate_id,
            "quality_gate_version": quality_gate_version,
            "formula_versions": formulas,
        },
        "display": {
            "amount_decimals": 2,
            "percent_decimals": 1,
            "thousands_separator": ",",
            "currency_display": "code",
            "missing_value_text": "未知",
            "date_format": "YYYY-MM-DD",
            "html_escape_required": True,
        },
    }
    return Report.model_validate(payload)
