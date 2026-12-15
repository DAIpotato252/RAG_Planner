"""Semantic assessment of a structurally valid CompanyProfile.

This module runs *after* Pydantic structural validation.  It never repairs or
coerces the input; it only reports stable, machine-readable findings:

* ``hard_conflicts`` – mutually exclusive requirements; any entry blocks the
  profile (``status=blocked``).  Save is still allowed as a draft.
* ``required_confirmations`` – items the user must explicitly confirm before
  the profile can be considered ready (unknown safety boundaries, unknown
  budgets, etc.).
* ``unknown_fields`` – every field explicitly marked unknown, including those
  with no dedicated confirmation code.
* ``warnings`` – lower-severity notes for the report and UI.

Unknown is never equal to ``true`` or ``false``: an unknown data-egress field
paired with ``public_model_api`` is *not* a hard conflict, but it is never
treated as permission either; it produces the
``unknown_data_boundary_public_api_confirmation`` required confirmation and
blocks readiness until confirmed.
"""

from __future__ import annotations

from typing import Any, Callable

from app.schemas import company_profile as cp
from app.schemas.common import (
    InputAssessment,
    Issue,
    NormalizedRange,
    Quantity,
    StrictModel,
    ValueStatus,
)

__all__ = [
    "TRISTATE_FIELD_NAMES",
    "assess_company_profile",
]

TRISTATE_FIELD_NAMES = frozenset(
    {
        "raw_documents_egress_allowed",
        "retrieval_chunks_egress_allowed",
        "user_query_egress_allowed",
        "model_output_egress_allowed",
        "must_acl_prefilter",
        "must_provide_citation",
        "must_retain_audit",
        "must_human_review",
        "needs_realtime_business_systems",
        "has_access_logs",
        "budget_is_hard_cap",
        "external_analysis_authorized",
    }
)

_EGRESS_FIELDS: tuple[tuple[str, str], ...] = (
    ("raw_documents_egress_allowed", "原始文档"),
    ("retrieval_chunks_egress_allowed", "检索片段"),
    ("user_query_egress_allowed", "用户问题/提示词"),
    ("model_output_egress_allowed", "模型输出"),
)

_EXTERNAL_SERVICE_MODES = frozenset(
    {
        cp.DeploymentMode.PUBLIC_MODEL_API,
        cp.DeploymentMode.PUBLIC_CLOUD,
        cp.DeploymentMode.HYBRID,
    }
)

_EXTERNAL_EGRESS_CONFIRMATION_MODES = frozenset(
    {
        cp.DeploymentMode.PUBLIC_CLOUD,
        cp.DeploymentMode.HYBRID,
    }
)

_HIGH_RISK_SAFEGUARDS: tuple[tuple[str, str], ...] = (
    ("must_provide_citation", "来源引用"),
    ("must_retain_audit", "审计记录"),
    ("must_human_review", "人工复核"),
)


def _issue(
    code: str,
    message: str,
    field_paths: list[str] | tuple[str, ...] = (),
    suggestion: str | None = None,
) -> Issue:
    return Issue(
        code=code,
        message=message,
        field_paths=[str(path) for path in field_paths],
        suggestion=suggestion,
    )


def _fmt(paths: list[str]) -> str:
    return "、".join(paths) if paths else "(none)"


def _walk_unknowns(node: Any, prefix: str, out: list[str]) -> None:
    """Collect explicit ``value_status=unknown`` and TriState unknown paths."""
    if isinstance(node, list):
        for index, item in enumerate(node):
            _walk_unknowns(item, f"{prefix}[{index}]", out)
        return
    if not isinstance(node, StrictModel):
        return
    if isinstance(node, cp.PreferenceRanking):
        if node.value_status is ValueStatus.UNKNOWN and prefix:
            out.append(prefix)
        return
    if isinstance(node, NormalizedRange) or isinstance(node, Quantity):
        if node.value_status is ValueStatus.UNKNOWN and prefix:
            out.append(prefix)
        return
    for name in type(node).model_fields:
        value = getattr(node, name)
        path = f"{prefix}.{name}" if prefix else name
        if name == "value_status":
            continue
        if name in TRISTATE_FIELD_NAMES:
            if value == "unknown":
                out.append(path)
            continue
        if isinstance(value, (StrictModel, list)):
            _walk_unknowns(value, path, out)


_UNKNOWN_ENUM_CHECKS: tuple[tuple[str, Callable[[cp.CompanyProfile], bool]], ...] = (
    ("project.existing_rag_system", lambda p: p.project.existing_rag_system is cp.ExistingRagSystem.UNKNOWN),
    ("documents.scale_basis", lambda p: p.documents.scale_basis is cp.ScaleBasis.UNKNOWN),
    ("documents.file_formats", lambda p: cp.FileFormat.UNKNOWN in p.documents.file_formats),
    ("documents.languages", lambda p: cp.Language.UNKNOWN in p.documents.languages),
    ("documents.update_frequency", lambda p: p.documents.update_frequency is cp.UpdateFrequency.UNKNOWN),
    ("documents.retention_period", lambda p: p.documents.retention_period is cp.RetentionPeriod.UNKNOWN),
    ("workload.main_usage_periods", lambda p: p.workload.main_usage_periods is cp.UsagePeriodPattern.IRREGULAR_UNKNOWN),
    ("workload.request_concentration", lambda p: p.workload.request_concentration is cp.RequestConcentration.UNKNOWN),
    ("workload.latency_metric", lambda p: p.workload.latency_metric is cp.LatencyMetric.UNKNOWN),
    ("workload.answer_length", lambda p: p.workload.answer_length is cp.AnswerLength.UNKNOWN),
    ("security.data_sensitivity", lambda p: p.security.data_sensitivity is cp.DataSensitivity.UNKNOWN),
    (
        "security.external_service_permission",
        lambda p: p.security.external_service_permission is cp.ExternalServicePermission.UNKNOWN,
    ),
    (
        "security.external_service_regions",
        lambda p: bool(p.security.external_service_regions)
        and cp.ExternalServiceRegion.UNKNOWN in p.security.external_service_regions,
    ),
    (
        "security.explicit_requirements",
        lambda p: cp.ExplicitRequirement.UNKNOWN in p.security.explicit_requirements,
    ),
    (
        "security.personal_data_involved",
        lambda p: p.security.personal_data_involved is cp.PersonalDataInvolvement.UNKNOWN,
    ),
    ("security.acl_granularity", lambda p: p.security.acl_granularity is cp.AclGranularity.UNKNOWN),
    (
        "security.acceptable_error_risk",
        lambda p: p.security.acceptable_error_risk is cp.AcceptableErrorRisk.UNKNOWN,
    ),
    ("deployment.deployment_mode", lambda p: p.deployment.deployment_mode is cp.DeploymentMode.UNKNOWN),
    ("deployment.device_path", lambda p: p.deployment.device_path is cp.DevicePath.UNKNOWN),
    (
        "deployment.servers[].network_conditions",
        lambda p: any(
            server.network_conditions is cp.NetworkCondition.UNKNOWN
            for server in (p.deployment.servers or [])
        ),
    ),
    (
        "deployment.servers[].utilization",
        lambda p: any(
            server.utilization is cp.DeviceUtilization.UNKNOWN
            for server in (p.deployment.servers or [])
        ),
    ),
    ("budget_preferences.ops_staff", lambda p: p.budget_preferences.ops_staff is cp.OpsStaff.UNKNOWN),
    (
        "budget_preferences.ops_capabilities",
        lambda p: cp.OpsCapability.NONE_OR_UNKNOWN in p.budget_preferences.ops_capabilities,
    ),
    (
        "budget_preferences.acceptable_complexity",
        lambda p: p.budget_preferences.acceptable_complexity is cp.AcceptableComplexity.UNKNOWN,
    ),
    (
        "sample.sample_representativeness",
        lambda p: p.sample.sample_representativeness is cp.SampleRepresentativeness.UNKNOWN,
    ),
)


def assess_company_profile(profile: cp.CompanyProfile) -> InputAssessment:
    """Assess a validated CompanyProfile for conflicts, confirmations and unknowns."""
    if not isinstance(profile, cp.CompanyProfile):
        raise TypeError("assess_company_profile expects a validated CompanyProfile instance")

    hard_conflicts: list[Issue] = []
    required_confirmations: list[Issue] = []
    warnings: list[Issue] = []
    unknown_fields: list[Issue] = []

    security = profile.security
    deployment = profile.deployment
    documents = profile.documents
    workload = profile.workload
    budget = profile.budget_preferences
    sample = profile.sample

    mode = deployment.deployment_mode
    needs_external = mode in _EXTERNAL_SERVICE_MODES

    # ------------------------------------------------------------------
    # Data-egress fields (explicit false / explicit unknown)
    # ------------------------------------------------------------------
    false_egress: list[str] = []
    unknown_egress: list[str] = []
    for field_name, label in _EGRESS_FIELDS:
        path = f"security.{field_name}"
        value = getattr(security, field_name)
        if value is False:
            false_egress.append(path)
        elif value == "unknown":
            unknown_egress.append(path)

    # 1) explicit false egress + public model API -> hard conflict
    if false_egress and mode is cp.DeploymentMode.PUBLIC_MODEL_API:
        hard_conflicts.append(
            _issue(
                "data_egress_public_api_conflict",
                f"部署方式选择了公共模型 API（public_model_api），但以下数据出域字段明确为 false："
                f"{_fmt(false_egress)}。明确禁止出域的数据不能经公共模型 API 处理。",
                [*false_egress, "deployment.deployment_mode"],
                suggestion="改用本地/私有化部署，或将 deployment_mode 调整为不违反出域约束的方案；"
                "不得把 false 改为 true 来绕过约束。",
            )
        )

    # 2) external service not allowed + external-service deployment -> hard conflict
    if (
        security.external_service_permission is cp.ExternalServicePermission.NOT_ALLOWED
        and needs_external
    ):
        hard_conflicts.append(
            _issue(
                "external_service_not_allowed_conflict",
                f"security.external_service_permission=not_allowed，但 deployment.deployment_mode="
                f"{mode.value} 需要外部服务（public_model_api、public_cloud、hybrid 均按需要外部服务处理）。",
                [
                    "security.external_service_permission",
                    "deployment.deployment_mode",
                ],
                suggestion="选择 enterprise_local / private_cloud 等不依赖外部服务的部署方式，"
                "或先获得合规的外部服务授权后再调整 external_service_permission。",
            )
        )

    # 3) ACL granularity none + prefilter required -> hard conflict
    if (
        security.acl_granularity is cp.AclGranularity.NONE
        and security.must_acl_prefilter is True
    ):
        hard_conflicts.append(
            _issue(
                "acl_prefilter_conflict",
                "security.acl_granularity=none（无权限模型）与 security.must_acl_prefilter=true"
                "（必须检索前权限过滤）互相矛盾。",
                ["security.acl_granularity", "security.must_acl_prefilter"],
                suggestion="将 acl_granularity 调整为组织结构/角色/文档或个人级别，或明确不需要检索前权限过滤"
                "（must_acl_prefilter=false）并经确认。",
            )
        )

    # 4) high-risk decision support + missing safeguard -> hard conflict
    high_risk = cp.QueryType.HIGH_RISK_DECISION_SUPPORT in profile.project.query_types
    high_risk_false: list[str] = []
    high_risk_unknown: list[str] = []
    if high_risk:
        for field_name, label in _HIGH_RISK_SAFEGUARDS:
            value = getattr(security, field_name)
            path = f"security.{field_name}"
            if value is False:
                high_risk_false.append(path)
            elif value == "unknown":
                high_risk_unknown.append(path)
        if high_risk_false:
            hard_conflicts.append(
                _issue(
                    "high_risk_safeguards_conflict",
                    f"project.query_types 含 high_risk_decision_support（高风险决策支持），但以下保障字段"
                    f"明确为 false：{_fmt(high_risk_false)}。",
                    ["project.query_types", *high_risk_false],
                    suggestion="高风险决策支持必须保留来源引用、审计记录和人工复核；"
                    "将对应字段设为 true，或从 query_types 移除高风险决策支持。",
                )
            )

    # 5) unrestricted region + explicit egress prohibition -> fail-closed conflict
    regions = security.external_service_regions or []
    if (
        security.external_service_permission is cp.ExternalServicePermission.ALLOWED_SPECIFIC
        and cp.ExternalServiceRegion.UNRESTRICTED in regions
        and false_egress
    ):
        hard_conflicts.append(
            _issue(
                "unrestricted_region_egress_conflict",
                "external_service_regions 含 unrestricted（不限区域），同时存在明确禁止出域的数据："
                f"{_fmt(false_egress)}。地域不受限的外部服务无法保证这些数据不出境/不出域。",
                [
                    "security.external_service_regions",
                    *false_egress,
                ],
                suggestion="将外部服务区域限制为 domestic_only 或明确的指定国家/企业批准区域，"
                "或改用不依赖外部服务的部署方式。",
            )
        )

    # ------------------------------------------------------------------
    # Required confirmations
    # ------------------------------------------------------------------
    # Unknown egress + public model API: never treated as allowed, but not a
    # hard conflict.  Exact code required by the product contract.
    if unknown_egress and mode is cp.DeploymentMode.PUBLIC_MODEL_API:
        required_confirmations.append(
            _issue(
                "unknown_data_boundary_public_api_confirmation",
                f"部署方式为公共模型 API（public_model_api），但以下数据出域字段为 unknown："
                f"{_fmt(unknown_egress)}。unknown 不等于允许出域，确认前不得按公共 API 可用处理。",
                [*unknown_egress, "deployment.deployment_mode"],
                suggestion="逐项确认原始文档、检索片段、用户问题/提示词、模型输出是否允许离开内网；"
                "确认前保持 public_model_api 不可用。",
            )
        )
    elif unknown_egress and mode in _EXTERNAL_EGRESS_CONFIRMATION_MODES:
        required_confirmations.append(
            _issue(
                "unknown_data_boundary_confirmation",
                f"部署方式 {mode.value} 涉及外部服务，但以下数据出域字段为 unknown："
                f"{_fmt(unknown_egress)}。unknown 不等于允许出域，需确认后方可评估外部服务方案。",
                [*unknown_egress, "deployment.deployment_mode"],
                suggestion="逐项确认数据出域边界。",
            )
        )

    # External service permission unknown while the deployment needs it.
    if (
        security.external_service_permission is cp.ExternalServicePermission.UNKNOWN
        and needs_external
    ):
        required_confirmations.append(
            _issue(
                "unknown_external_service_confirmation",
                f"security.external_service_permission=unknown，而部署方式 {mode.value} 需要外部服务；"
                "确认前不得把 unknown 当作允许。",
                ["security.external_service_permission", "deployment.deployment_mode"],
                suggestion="确认是否允许调用外部服务（允许时给出区域范围，不允许时选择本地/私有化方案）。",
            )
        )

    # External service regions: unknown or unrestricted need explicit confirmation.
    if (
        security.external_service_permission is cp.ExternalServicePermission.ALLOWED_SPECIFIC
        and cp.ExternalServiceRegion.UNKNOWN in regions
    ):
        required_confirmations.append(
            _issue(
                "unknown_external_service_confirmation",
                "security.external_service_regions=unknown：允许的外部服务区域尚未明确。",
                ["security.external_service_regions"],
                suggestion="明确允许外部服务的区域（国内/指定国家/企业批准区域/不限区域）。",
            )
        )
    if (
        security.external_service_permission is cp.ExternalServicePermission.ALLOWED_SPECIFIC
        and cp.ExternalServiceRegion.UNRESTRICTED in regions
    ):
        required_confirmations.append(
            _issue(
                "unrestricted_region_confirmation",
                "security.external_service_regions 含 unrestricted（不限区域），需要显式确认数据可能被发送至任意区域。",
                ["security.external_service_regions"],
                suggestion="确认是否接受不限区域；如数据敏感，应改为 domestic_only 或明确区域。",
            )
        )

    # ACL prefilter unknown while an ACL model exists.
    if (
        security.must_acl_prefilter == "unknown"
        and security.acl_granularity
        not in (cp.AclGranularity.NONE, cp.AclGranularity.UNKNOWN)
    ):
        required_confirmations.append(
            _issue(
                "unknown_security_rule_confirmation",
                "security.must_acl_prefilter=unknown：已选择权限粒度（acl_granularity="
                f"{security.acl_granularity.value}），但检索前权限过滤是否必须尚未确认。",
                ["security.must_acl_prefilter", "security.acl_granularity"],
                suggestion="确认是否必须检索前权限过滤；敏感环境默认建议为 true。",
            )
        )

    # High-risk decision support: unknown safeguard fields need confirmation.
    if high_risk and high_risk_unknown:
        required_confirmations.append(
            _issue(
                "unknown_high_risk_safeguards_confirmation",
                f"query_types 含 high_risk_decision_support，但以下保障字段为 unknown："
                f"{_fmt(high_risk_unknown)}。unknown 不等于已满足要求。",
                ["project.query_types", *high_risk_unknown],
                suggestion="确认引用、审计、人工复核要求；高风险场景要求三者均明确为 true。",
            )
        )

    # Realtime business systems unknown or unknown integration feasibility.
    if security.needs_realtime_business_systems == "unknown":
        required_confirmations.append(
            _issue(
                "unknown_realtime_integration_confirmation",
                "security.needs_realtime_business_systems=unknown：是否需要连接实时业务系统尚未确认。",
                ["security.needs_realtime_business_systems"],
                suggestion="确认是否需要连接 ERP/CRM/工单等实时业务系统及系统类型。",
            )
        )
    if (
        security.needs_realtime_business_systems is True
        and security.external_service_permission is cp.ExternalServicePermission.UNKNOWN
    ):
        required_confirmations.append(
            _issue(
                "unknown_realtime_integration_confirmation",
                "需要连接实时业务系统（needs_realtime_business_systems=true），但 external_service_permission=unknown；"
                "实时系统集成可行性未确认。",
                [
                    "security.needs_realtime_business_systems",
                    "security.external_service_permission",
                ],
                suggestion="确认外部服务授权及业务系统接入范围。",
            )
        )

    # Budget boundary unknowns.
    budget_unknown_paths: list[str] = []
    if budget.one_time_budget.value_status is ValueStatus.UNKNOWN:
        budget_unknown_paths.append("budget_preferences.one_time_budget")
    if budget.monthly_budget.value_status is ValueStatus.UNKNOWN:
        budget_unknown_paths.append("budget_preferences.monthly_budget")
    if budget.budget_is_hard_cap == "unknown":
        budget_unknown_paths.append("budget_preferences.budget_is_hard_cap")
    if budget_unknown_paths:
        required_confirmations.append(
            _issue(
                "unknown_budget_boundary_confirmation",
                f"预算边界存在 unknown：{_fmt(budget_unknown_paths)}。未知预算只能给出条件化方案，"
                "不得当作 0 或无限预算。",
                budget_unknown_paths,
                suggestion="确认一次性预算、月度预算及是否为硬上限（币种已知时给出金额范围）。",
            )
        )

    # ------------------------------------------------------------------
    # Warnings
    # ------------------------------------------------------------------
    for server_index, server in enumerate(deployment.servers or []):
        if server.memory_available_gb.value_status is ValueStatus.UNKNOWN:
            warnings.append(
                _issue(
                    "memory_availability_unknown",
                    f"deployment.servers[{server_index}] 的当前可用内存为 unknown，不得假设全部空闲。",
                    [f"deployment.servers[{server_index}].memory_available_gb"],
                    suggestion="补录当前可用内存（而非总内存）；在补录前按最不利假设评估容量。",
                )
            )
        if server.gpu.mode is not cp.GpuMode.NONE:
            for card_index, card in enumerate(server.gpu.cards or []):
                if card.available_memory_gb.value_status is ValueStatus.UNKNOWN:
                    warnings.append(
                        _issue(
                            "gpu_memory_availability_unknown",
                            f"deployment.servers[{server_index}].gpu.cards[{card_index}] 的当前可用显存为 unknown，"
                            "不得假设全部空闲。",
                            [
                                f"deployment.servers[{server_index}].gpu.cards[{card_index}].available_memory_gb"
                            ],
                            suggestion="补录当前可用显存；在补录前按最不利假设评估 GPU 推理容量。",
                        )
                    )
    if deployment.device_path is cp.DevicePath.UNKNOWN:
        warnings.append(
            _issue(
                "device_path_unknown",
                "deployment.device_path=unknown：是否使用已有设备尚未确认，已有设备不能作为确定的容量基线。",
                ["deployment.device_path"],
                suggestion="确认使用已有设备、按预算新购或未知；未知时按不确定容量给出条件化方案。",
            )
        )
    if high_risk and high_risk_unknown:
        warnings.append(
            _issue(
                "high_risk_review_unknown",
                f"高风险决策支持已选择，但保障字段仍为 unknown：{_fmt(high_risk_unknown)}。",
                ["project.query_types", *high_risk_unknown],
                suggestion="在推荐前确认来源引用、审计和人工复核要求。",
            )
        )
    if (
        security.needs_realtime_business_systems == "unknown"
        or (
            security.needs_realtime_business_systems is True
            and security.external_service_permission is cp.ExternalServicePermission.UNKNOWN
        )
    ):
        warnings.append(
            _issue(
                "realtime_system_permission_unknown",
                "实时业务系统需求或外部服务授权仍为 unknown，集成可行性未确认。",
                [
                    "security.needs_realtime_business_systems",
                    "security.external_service_permission",
                ],
                suggestion="确认实时业务系统需求与外部服务授权。",
            )
        )
    if (
        security.data_sensitivity in (cp.DataSensitivity.SENSITIVE, cp.DataSensitivity.HIGHLY_SENSITIVE)
        and security.external_service_permission is cp.ExternalServicePermission.ALLOWED_SPECIFIC
        and cp.ExternalServiceRegion.UNKNOWN in regions
    ):
        warnings.append(
            _issue(
                "sensitive_data_region_unknown",
                "数据敏感等级为敏感/高度敏感，允许外部服务但允许区域为 unknown。",
                ["security.data_sensitivity", "security.external_service_regions"],
                suggestion="确认允许的外部服务区域，避免敏感数据出境。",
            )
        )
    if sample.sample_provided in (None, cp.SampleProvided.CANNOT_PROVIDE) and (
        sample.analysis_result_confirmation is None
    ):
        warnings.append(
            _issue(
                "sample_missing",
                "未导入样本且没有分析结果确认：文档统计只能停留在低置信度手工区间。",
                ["sample.sample_provided", "sample.analysis_result_confirmation"],
                suggestion="建议导入样本并本地分析，或明确记录无法提供样本及手工估算区间。",
            )
        )

    # ------------------------------------------------------------------
    # Unknown fields inventory (explicit unknowns only)
    # ------------------------------------------------------------------
    discovered: list[str] = []
    _walk_unknowns(profile, "", discovered)
    for path, check in _UNKNOWN_ENUM_CHECKS:
        if check(profile):
            discovered.append(path)
    seen: set[str] = set()
    unknown_fields: list[str] = []
    for path in discovered:
        if path in seen:
            continue
        seen.add(path)
        unknown_fields.append(path)

    status = "blocked" if hard_conflicts else "ready"
    return InputAssessment(
        status=status,
        hard_conflicts=hard_conflicts,
        required_confirmations=required_confirmations,
        unknown_fields=unknown_fields,
        warnings=warnings,
    )
