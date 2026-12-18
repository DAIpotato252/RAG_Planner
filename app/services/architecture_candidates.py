"""Deterministic architecture candidate generation for Phase 3.

Each of the four catalog architecture templates becomes exactly one concrete
candidate.  A candidate is kept even when it is infeasible: infeasibility is
recorded as structured violations so the caller can explain every exclusion and
emit an :class:`~app.schemas.recommendation.ExcludedOption`.

Responsibilities:
* apply rule effects from the deterministic rule evaluator (exclusions,
  required components, required capabilities);
* never fabricate components or capabilities a template does not offer;
* promote optional/conditional components to required and record the upgrade;
* check template prerequisites (external services, local generation, GPU) and
  cite a rule that exists in the loaded rule trees;
* apply the mandatory capability floor from ``recommendations.yaml``.

The module does not depend on an LLM, document analysis or formal cost data.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Mapping

from pydantic import Field

from app.schemas.architectures import (
    ArchitectureCatalog,
    ArchitectureId,
    ArchitectureTemplate,
    CapabilityId,
    ComponentId,
)
from app.schemas.common import RuleReference, StrictModel
from app.schemas.company_profile import CompanyProfile, GpuMode
from app.schemas.policy_rules import RuleEvaluationResult, RuleHit
from app.schemas.recommendation import ExclusionReasonCode, TierName
from app.schemas.recommendation_trace import (
    CandidateTrace,
    CandidateViolationTrace,
    CapabilityRequirementTrace,
    ComponentUpgradeTrace,
    PrerequisiteCheckTrace,
)
from app.schemas.rules import QualityFloorRule

GPU_PRECONDITION_RULE_ID = "local_infrastructure_gpu_precondition"
#: Component that provides each capability (``None`` means the template itself
#: provides it without a dedicated component).
CAPABILITY_PROVIDER: dict[CapabilityId, ComponentId | None] = {
    CapabilityId.EXTERNAL_MODEL_API: ComponentId.PUBLIC_LLM_API,
    CapabilityId.LOCAL_DATA_PROCESSING: None,
    CapabilityId.LOCAL_GENERATION_INFERENCE: ComponentId.LOCAL_LLM_INFERENCE,
    CapabilityId.BUSINESS_TOOL_INTEGRATION: ComponentId.BUSINESS_API_TOOL,
    CapabilityId.ACL_PREFILTER: ComponentId.ACL_POLICY_SERVICE,
    CapabilityId.CITATION: ComponentId.CITATION_SERVICE,
    CapabilityId.STRICT_CITATION: ComponentId.CITATION_SERVICE,
    CapabilityId.AUDIT: ComponentId.AUDIT_LOG_SERVICE,
    CapabilityId.HUMAN_REVIEW: ComponentId.HUMAN_REVIEW_CONSOLE,
    CapabilityId.CACHE_ISOLATION: ComponentId.CACHE_SERVICE,
    CapabilityId.HORIZONTAL_SCALING: None,
    CapabilityId.INDEPENDENT_COMPONENT_SCALING: None,
}

#: Component role -> stable human readable name, component type, placement.
#: (Placement/requirement come from the template; names/types are presentation
#: data and contain no invented numbers.)
COMPONENT_TYPE_BY_ID: dict[ComponentId, str] = {
    ComponentId.API_GATEWAY: "orchestration",
    ComponentId.DOCUMENT_PARSER: "other",
    ComponentId.EMBEDDING_MODEL: "embedding_model",
    ComponentId.VECTOR_STORE: "vector_store",
    ComponentId.RETRIEVAL_SERVICE: "retrieval",
    ComponentId.RERANKER: "reranker_model",
    ComponentId.PUBLIC_LLM_API: "generation_model",
    ComponentId.LOCAL_LLM_INFERENCE: "generation_model",
    ComponentId.BUSINESS_API_TOOL: "business_tool",
    ComponentId.ACL_POLICY_SERVICE: "acl_prefilter",
    ComponentId.CITATION_SERVICE: "citation",
    ComponentId.AUDIT_LOG_SERVICE: "audit",
    ComponentId.HUMAN_REVIEW_CONSOLE: "human_review",
    ComponentId.CACHE_SERVICE: "infrastructure",
    ComponentId.TASK_QUEUE: "infrastructure",
    ComponentId.MONITORING: "infrastructure",
}

COMPONENT_NAME_BY_ID: dict[ComponentId, str] = {
    ComponentId.API_GATEWAY: "统一 API 网关",
    ComponentId.DOCUMENT_PARSER: "文档解析服务",
    ComponentId.EMBEDDING_MODEL: "向量化模型",
    ComponentId.VECTOR_STORE: "向量存储",
    ComponentId.RETRIEVAL_SERVICE: "检索服务",
    ComponentId.RERANKER: "重排序模型",
    ComponentId.PUBLIC_LLM_API: "公共大模型 API 接入",
    ComponentId.LOCAL_LLM_INFERENCE: "本地大模型推理",
    ComponentId.BUSINESS_API_TOOL: "业务系统工具",
    ComponentId.ACL_POLICY_SERVICE: "访问控制策略服务",
    ComponentId.CITATION_SERVICE: "引用服务",
    ComponentId.AUDIT_LOG_SERVICE: "审计日志服务",
    ComponentId.HUMAN_REVIEW_CONSOLE: "人工复核控制台",
    ComponentId.CACHE_SERVICE: "缓存服务",
    ComponentId.TASK_QUEUE: "任务队列",
    ComponentId.MONITORING: "监控与告警",
}

#: Rule id -> default reason code when the rule's action carries no explicit
#: ``reason_code`` (constraint rules have none in the Phase 2 catalog).
RULE_REASON_CODE: dict[str, ExclusionReasonCode] = {
    "block_public_llm_for_private_data": ExclusionReasonCode.FORBIDDEN_EGRESS,
    "block_external_services_when_not_allowed": ExclusionReasonCode.EXTERNAL_SERVICE_NOT_ALLOWED,
    "fail_closed_on_unknown_data_boundary": ExclusionReasonCode.DATA_BOUNDARY_UNKNOWN,
    "fail_closed_on_unknown_external_service_permission": ExclusionReasonCode.DATA_BOUNDARY_UNKNOWN,
    "exclude_local_inference_without_gpu": ExclusionReasonCode.GPU_UNAVAILABLE,
    "local_infrastructure_gpu_precondition": ExclusionReasonCode.GPU_UNAVAILABLE,
    "zero_hard_budget_cap": ExclusionReasonCode.BUDGET_EXCEEDED,
    "require_high_risk_safeguards": ExclusionReasonCode.HIGH_RISK_SAFEGUARD_MISSING,
    "require_human_review_when_requested": ExclusionReasonCode.HIGH_RISK_SAFEGUARD_MISSING,
    "require_audit_when_requested": ExclusionReasonCode.HIGH_RISK_SAFEGUARD_MISSING,
    "require_citation_when_requested": ExclusionReasonCode.HIGH_RISK_SAFEGUARD_MISSING,
    "require_acl_prefilter": ExclusionReasonCode.ACL_PREFILTER_MISSING,
    "fail_closed_on_unknown_acl_requirement": ExclusionReasonCode.ACL_PREFILTER_MISSING,
    "require_business_tool_for_realtime_order": ExclusionReasonCode.REALTIME_TOOL_MISSING,
    "fail_closed_on_unknown_realtime_integration": ExclusionReasonCode.REALTIME_TOOL_MISSING,
    "high_concurrency_requires_scalable_architecture": ExclusionReasonCode.OTHER,
}

DEFAULT_GPU_UNLOCK_CONDITIONS: tuple[str, ...] = (
    "补充既有服务器的 GPU 配置（catalog 或 custom 模式）后重新评估本地部署。",
    "若允许使用外部服务或出域，可改为公共模型 API 方案后重新评估。",
)

ALL_TIERS: tuple[TierName, ...] = (
    TierName.ECONOMIC,
    TierName.BALANCED,
    TierName.HIGH_QUALITY,
)

#: Architecture template id -> deterministic human readable display name.
ARCHITECTURE_NAME_BY_ID: dict[str, str] = {
    "lightweight_api": "公共模型 API 轻量接入架构",
    "private_single_node": "单机私有化部署架构",
    "hybrid": "混合部署架构",
    "distributed": "分布式私有化部署架构",
}

MAX_MESSAGE = 900


class CandidateBuildError(ValueError):
    """Raised when the candidate catalog cannot be evaluated consistently."""


class CandidateBuildResult(StrictModel):
    """Candidates plus the architecture version map used in the trace."""

    candidates: tuple[CandidateTrace, ...]
    architecture_versions: dict[str, str]


def gpu_available(profile: CompanyProfile) -> bool:
    """Return True when any declared server has a catalog/custom GPU."""
    servers = profile.deployment.servers or []
    return any(
        server.gpu.mode in (GpuMode.CATALOG, GpuMode.CUSTOM) for server in servers
    )


def _hit_reason_code(hit: RuleHit) -> ExclusionReasonCode:
    if hit.effects.reason_code is not None:
        return hit.effects.reason_code
    return RULE_REASON_CODE.get(hit.rule_id, ExclusionReasonCode.OTHER)


def _hit_field_paths(hit: RuleHit) -> tuple[str, ...]:
    paths: list[str] = []
    for matched in hit.matched_inputs:
        if matched.field and matched.field not in paths:
            paths.append(matched.field)
    return tuple(paths)


def _hit_ref(hit: RuleHit) -> RuleReference:
    return RuleReference(rule_id=hit.rule_id, rule_version=hit.rule_version)


def _dedupe_refs(refs) -> tuple[RuleReference, ...]:
    """De-duplicate rule references (RuleReference is not hashable)."""
    seen: set[tuple[str, str]] = set()
    unique: list[RuleReference] = []
    for ref in refs:
        key = (ref.rule_id, ref.rule_version)
        if key in seen:
            continue
        seen.add(key)
        unique.append(ref)
    return tuple(unique)


def _hit_rule_kind(hit: RuleHit) -> str:
    if hit.rule_kind in ("hard_constraint", "policy", "quality_floor"):
        return hit.rule_kind
    return "policy"


def _template_gpu_constraint(template: ArchitectureTemplate) -> str | None:
    for constraint in template.constraints:
        if "gpu" in constraint.id.lower():
            return constraint.id
    return None


def _template_constraint_for_local(template: ArchitectureTemplate) -> str | None:
    for constraint in template.constraints:
        lowered = constraint.id.lower()
        if "local_gpu" in lowered or "local_generation" in lowered:
            return constraint.id
    return _template_gpu_constraint(template)


def _truncate(text: str, limit: int = MAX_MESSAGE) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


class _ViolationCollector:
    """Collects violations with deterministic de-duplication."""

    def __init__(self) -> None:
        self._items: "OrderedDict[tuple[str, str, str, str | None], CandidateViolationTrace]" = OrderedDict()

    def add(
        self,
        *,
        rule_id: str,
        rule_version: str,
        rule_kind: str,
        reason_code: ExclusionReasonCode,
        message: str,
        field_paths: tuple[str, ...] = (),
        unlock_conditions: tuple[str, ...] = (),
        template_constraint_id: str | None = None,
    ) -> None:
        if rule_kind not in (
            "hard_constraint",
            "policy",
            "quality_floor",
            "architecture_prerequisite",
            "template_capability",
            "template_component",
        ):
            raise CandidateBuildError(f"unsupported violation rule_kind: {rule_kind!r}")
        key = (rule_id, rule_version, reason_code.value, template_constraint_id)
        existing = self._items.get(key)
        if existing is not None:
            merged_paths = tuple(
                path for path in (*existing.field_paths, *field_paths)
            )
            merged_paths = tuple(dict.fromkeys(merged_paths))
            merged_unlock = tuple(
                dict.fromkeys((*existing.unlock_conditions, *unlock_conditions))
            )
            extra = message.strip()
            merged_message = existing.message
            if extra and extra not in merged_message:
                merged_message = f"{merged_message}；{extra}"
            self._items[key] = existing.model_copy(
                update={
                    "message": _truncate(merged_message),
                    "field_paths": merged_paths,
                    "unlock_conditions": merged_unlock,
                }
            )
            return
        self._items[key] = CandidateViolationTrace(
            rule_id=rule_id,
            rule_version=rule_version,
            rule_kind=rule_kind,  # type: ignore[arg-type]
            reason_code=reason_code,
            message=_truncate(message),
            field_paths=tuple(dict.fromkeys(field_paths)),
            unlock_conditions=tuple(dict.fromkeys(unlock_conditions)),
            template_constraint_id=template_constraint_id,
        )

    def items(self) -> tuple[CandidateViolationTrace, ...]:
        return tuple(self._items.values())


def build_architecture_candidates(
    profile: CompanyProfile,
    evaluation: RuleEvaluationResult,
    templates: ArchitectureCatalog,
    *,
    quality_floor: QualityFloorRule,
    rule_versions: Mapping[str, str],
) -> CandidateBuildResult:
    """Build the four deterministic candidates from rules and templates."""
    hits = tuple(evaluation.hits)
    excluded_architecture_hits: dict[str, list[RuleHit]] = {}
    excluded_component_hits: dict[str, list[RuleHit]] = {}
    required_component_hits: dict[str, list[RuleHit]] = {}
    required_capability_hits: dict[str, list[RuleHit]] = {}

    for hit in hits:
        for architecture in hit.effects.exclude_architectures:
            excluded_architecture_hits.setdefault(architecture, []).append(hit)
        for component in hit.effects.exclude_components:
            excluded_component_hits.setdefault(component, []).append(hit)
        for component in hit.effects.require_components:
            required_component_hits.setdefault(component, []).append(hit)
        for capability in hit.effects.require_capabilities:
            required_capability_hits.setdefault(capability, []).append(hit)

    quality_ref = RuleReference(rule_id=quality_floor.id, rule_version=quality_floor.version)
    quality_caps = [cap.value for cap in quality_floor.action.mandatory_capabilities]

    # Ordered required capability list (rule order, then quality floor order).
    required_caps_ordered: list[str] = []
    for capability in required_capability_hits:
        if capability not in required_caps_ordered:
            required_caps_ordered.append(capability)
    for capability in quality_caps:
        if capability not in required_caps_ordered:
            required_caps_ordered.append(capability)

    cap_refs: dict[str, list[RuleReference]] = {}
    for capability, cap_hits in required_capability_hits.items():
        cap_refs[capability] = [_hit_ref(hit) for hit in cap_hits]
    for capability in quality_caps:
        refs = cap_refs.setdefault(capability, [])
        if quality_ref not in refs:
            refs.append(quality_ref)

    required_components_ordered = list(required_component_hits.keys())
    gpu_ok = gpu_available(profile)

    # Locate the GPU policy hit (if triggered) for unlock conditions.
    gpu_policy_hit: RuleHit | None = None
    for hit in hits:
        if hit.rule_id == GPU_PRECONDITION_RULE_ID:
            gpu_policy_hit = hit
            break

    candidates: list[CandidateTrace] = []
    architecture_versions: dict[str, str] = {}
    for template in templates.templates:
        architecture_versions[template.id.value] = template.version
        candidate = _build_candidate(
            template=template,
            profile=profile,
            gpu_ok=gpu_ok,
            excluded_architecture_hits=excluded_architecture_hits,
            excluded_component_hits=excluded_component_hits,
            required_component_hits=required_component_hits,
            required_components_ordered=required_components_ordered,
            required_caps_ordered=required_caps_ordered,
            cap_refs=cap_refs,
            required_capability_hits=required_capability_hits,
            quality_ref=quality_ref,
            quality_caps=quality_caps,
            gpu_policy_hit=gpu_policy_hit,
            rule_versions=rule_versions,
        )
        candidates.append(candidate)
    return CandidateBuildResult(
        candidates=tuple(candidates),
        architecture_versions=architecture_versions,
    )


def _build_candidate(
    *,
    template: ArchitectureTemplate,
    profile: CompanyProfile,
    gpu_ok: bool,
    excluded_architecture_hits: Mapping[str, list[RuleHit]],
    excluded_component_hits: Mapping[str, list[RuleHit]],
    required_component_hits: Mapping[str, list[RuleHit]],
    required_components_ordered: list[str],
    required_caps_ordered: list[str],
    cap_refs: Mapping[str, list[RuleReference]],
    required_capability_hits: Mapping[str, list[RuleHit]],
    quality_ref: RuleReference,
    quality_caps: list[str],
    gpu_policy_hit: RuleHit | None,
    rule_versions: Mapping[str, str],
) -> CandidateTrace:
    tid = template.id.value
    components_by_id = {component.id.value: component for component in template.components}
    component_order = [component.id.value for component in template.components]
    base_caps = [cap.value for cap in template.capabilities.base]
    addon_caps = [cap.value for cap in template.capabilities.compliance_layer_addons]
    offered_caps = set(base_caps) | set(addon_caps)

    selected: "OrderedDict[str, None]" = OrderedDict()
    upgrades: list[ComponentUpgradeTrace] = []
    prereq_checks: list[PrerequisiteCheckTrace] = []
    notes: list[str] = []
    violations = _ViolationCollector()
    cap_traces: dict[str, CapabilityRequirementTrace] = {}

    def add_violation_for_hit(
        hit: RuleHit,
        message: str,
        *,
        template_constraint_id: str | None = None,
    ) -> None:
        violations.add(
            rule_id=hit.rule_id,
            rule_version=hit.rule_version,
            rule_kind=_hit_rule_kind(hit),
            reason_code=_hit_reason_code(hit),
            message=message,
            field_paths=_hit_field_paths(hit),
            unlock_conditions=tuple(hit.effects.unlock_conditions),
            template_constraint_id=template_constraint_id,
        )

    def add_capability_gap(capability: str, tid_value: str) -> None:
        hits_for_cap = required_capability_hits.get(capability, [])
        if hits_for_cap:
            for hit in hits_for_cap:
                add_violation_for_hit(
                    hit,
                    f"架构模板 {tid_value} 不提供规则要求的能力 {capability}，不能伪造该能力。",
                )
            return
        violations.add(
            rule_id=quality_ref.rule_id,
            rule_version=quality_ref.rule_version,
            rule_kind="quality_floor",
            reason_code=ExclusionReasonCode.QUALITY_GATE_NOT_MET,
            message=f"架构模板 {tid_value} 缺少质量门槛必需能力 {capability}，候选被排除。",
        )

    gpu_constraint_id = _template_gpu_constraint(template)
    gpu_unlock: tuple[str, ...] = DEFAULT_GPU_UNLOCK_CONDITIONS
    gpu_policy_version = rule_versions.get(GPU_PRECONDITION_RULE_ID)
    if gpu_policy_hit is not None:
        gpu_unlock = tuple(gpu_policy_hit.effects.unlock_conditions) or gpu_unlock

    # 1) Architecture-level rule exclusions.
    for hit in excluded_architecture_hits.get(tid, []):
        add_violation_for_hit(
            hit,
            f"规则 {hit.rule_id} 排除架构模板 {tid}：{hit.reason}",
        )

    # 2) Template required components are always part of the candidate.
    for component in template.components:
        if component.requirement.value == "required":
            selected[component.id.value] = None

    # 3) Base capabilities that need a provider component are part of the
    #    template's default concrete shape (unless the provider is excluded).
    for capability in base_caps:
        provider = CAPABILITY_PROVIDER.get(CapabilityId(capability))
        if provider is None:
            continue
        provider_id = provider.value
        if provider_id not in components_by_id:
            violations.add(
                rule_id=quality_ref.rule_id,
                rule_version=quality_ref.rule_version,
                rule_kind="template_capability",
                reason_code=ExclusionReasonCode.QUALITY_GATE_NOT_MET,
                message=f"架构模板 {tid} 声明了基础能力 {capability}，但没有对应组件 {provider_id}。",
            )
            continue
        if provider_id in excluded_component_hits:
            # Already reported below when the provider is part of the selected
            # shape; this covers optional providers such as hybrid local model.
            continue
        if capability == CapabilityId.LOCAL_GENERATION_INFERENCE.value:
            # Hybrid-style optional local generation is included only when a
            # GPU is actually confirmed.
            if provider_id in selected or gpu_ok:
                selected[provider_id] = None
                if provider_id not in components_by_id or template.components[
                    component_order.index(provider_id)
                ].requirement.value != "required":
                    notes.append(
                        f"GPU 已确认，模板 {tid} 纳入本地推理组件 {provider_id} 以支撑本地生成能力。"
                    )
        else:
            selected[provider_id] = None

    # 4) Rule-required components: add, upgrade or report template gap.
    for component_id in required_components_ordered:
        requiring_hits = required_component_hits.get(component_id, [])
        if component_id not in components_by_id:
            for hit in requiring_hits:
                violations.add(
                    rule_id=hit.rule_id,
                    rule_version=hit.rule_version,
                    rule_kind="template_component",
                    reason_code=_hit_reason_code(hit),
                    message=(
                        f"规则 {hit.rule_id} 要求必需组件 {component_id}，"
                        f"但架构模板 {tid} 不提供该组件，不能伪造。"
                    ),
                    field_paths=_hit_field_paths(hit),
                    unlock_conditions=tuple(hit.effects.unlock_conditions),
                )
            continue
        component = components_by_id[component_id]
        was_selected = component_id in selected
        selected[component_id] = None
        if component.requirement.value != "required" and not was_selected:
            refs = _dedupe_refs(_hit_ref(hit) for hit in requiring_hits)
            rule_labels = "、".join(f"{hit.rule_id}" for hit in requiring_hits)
            upgrades.append(
                ComponentUpgradeTrace(
                    template_id=template.id,
                    component_id=component.id,
                    capability=None,
                    previous_requirement=component.requirement.value,  # type: ignore[arg-type]
                    reason=_truncate(
                        f"规则 {rule_labels} 要求组件 {component_id}，"
                        f"将其从 {component.requirement.value} 提升为 required。",
                        500,
                    ),
                    rule_refs=refs,
                )
            )

    # 5) Required capabilities (rule hits + quality floor).
    for capability in required_caps_ordered:
        refs = _dedupe_refs(cap_refs.get(capability, []))
        provider = CAPABILITY_PROVIDER.get(CapabilityId(capability))
        provider_id = provider.value if provider is not None else None
        if capability not in offered_caps:
            cap_traces[capability] = CapabilityRequirementTrace(
                capability=CapabilityId(capability),
                provider_component=provider,
                satisfied=False,
                reason=_truncate(
                    f"架构模板 {tid} 不提供必需能力 {capability}，不能伪造该能力。",
                    500,
                ),
                rule_refs=refs,
            )
            add_capability_gap(capability, tid)
            continue
        if provider is None:
            # Template-inherent capability (only valid if declared in base).
            if capability in base_caps:
                cap_traces[capability] = CapabilityRequirementTrace(
                    capability=CapabilityId(capability),
                    provider_component=None,
                    satisfied=True,
                    reason=_truncate(
                        f"能力 {capability} 由架构模板 {tid} 自身提供。", 500
                    ),
                    rule_refs=refs,
                )
            else:
                cap_traces[capability] = CapabilityRequirementTrace(
                    capability=CapabilityId(capability),
                    provider_component=None,
                    satisfied=False,
                    reason=_truncate(
                        f"架构模板 {tid} 声明的附加能力 {capability} 缺少可用实现。", 500
                    ),
                    rule_refs=refs,
                )
                add_capability_gap(capability, tid)
            continue
        if provider_id not in components_by_id:
            cap_traces[capability] = CapabilityRequirementTrace(
                capability=CapabilityId(capability),
                provider_component=provider,
                satisfied=False,
                reason=_truncate(
                    f"架构模板 {tid} 不提供能力 {capability} 所需组件 {provider_id}，不能伪造。",
                    500,
                ),
                rule_refs=refs,
            )
            add_capability_gap(capability, tid)
            continue
        excluded_hits = excluded_component_hits.get(provider_id, [])
        if excluded_hits:
            cap_traces[capability] = CapabilityRequirementTrace(
                capability=CapabilityId(capability),
                provider_component=provider,
                satisfied=False,
                reason=_truncate(
                    f"必需能力 {capability} 的提供组件 {provider_id} 被规则排除。", 500
                ),
                rule_refs=refs,
            )
            for hit in excluded_hits:
                add_violation_for_hit(
                    hit,
                    f"必需能力 {capability} 的提供组件 {provider_id} 被规则 {hit.rule_id} 排除：{hit.reason}",
                )
            continue
        component = components_by_id[provider_id]
        was_selected = provider_id in selected
        selected[provider_id] = None
        if component.requirement.value != "required" and not was_selected:
            upgrades.append(
                ComponentUpgradeTrace(
                    template_id=template.id,
                    component_id=component.id,
                    capability=CapabilityId(capability),
                    previous_requirement=component.requirement.value,  # type: ignore[arg-type]
                    reason=_truncate(
                        f"为补齐必需能力 {capability}，将组件 {provider_id} "
                        f"从 {component.requirement.value} 提升为 required。",
                        500,
                    ),
                    rule_refs=refs,
                )
            )
        cap_traces[capability] = CapabilityRequirementTrace(
            capability=CapabilityId(capability),
            provider_component=provider,
            satisfied=True,
            reason=_truncate(
                f"必需能力 {capability} 由组件 {provider_id} 提供。", 500
            ),
            rule_refs=refs,
        )

    # 6) Selected components excluded by rules -> violations.
    for component_id in list(selected.keys()):
        for hit in excluded_component_hits.get(component_id, []):
            add_violation_for_hit(
                hit,
                f"规则 {hit.rule_id} 排除组件 {component_id}，该组件是架构 {tid} 的必需组成部分：{hit.reason}",
            )

    # 7) Generation availability: every candidate must retain a generation
    #    component (public API or local inference).
    generation_ids = {ComponentId.PUBLIC_LLM_API.value, ComponentId.LOCAL_LLM_INFERENCE.value}
    if not (set(selected) & generation_ids):
        cited = False
        for provider_id in (ComponentId.PUBLIC_LLM_API.value, ComponentId.LOCAL_LLM_INFERENCE.value):
            for hit in excluded_component_hits.get(provider_id, []):
                cited = True
                add_violation_for_hit(
                    hit,
                    f"架构 {tid} 没有可用的生成组件：{provider_id} 被规则 {hit.rule_id} 排除。",
                )
                break
        if not cited:
            if gpu_policy_version is not None:
                violations.add(
                    rule_id=GPU_PRECONDITION_RULE_ID,
                    rule_version=gpu_policy_version,
                    rule_kind="policy",
                    reason_code=ExclusionReasonCode.GPU_UNAVAILABLE,
                    message=f"架构 {tid} 缺少可用生成组件，且本地 GPU 前提未确认。",
                    unlock_conditions=gpu_unlock,
                    template_constraint_id=_template_constraint_for_local(template),
                )
            else:
                fallback_id = template.constraints[0].id if template.constraints else "architecture_prerequisite"
                violations.add(
                    rule_id=fallback_id,
                    rule_version=template.version,
                    rule_kind="architecture_prerequisite",
                    reason_code=ExclusionReasonCode.GPU_UNAVAILABLE,
                    message=f"架构 {tid} 缺少可用生成组件，且本地 GPU 前提未确认。",
                    unlock_conditions=gpu_unlock,
                    template_constraint_id=_template_constraint_for_local(template),
                )

    # 8) Prerequisite checks (GPU, external services, local generation).
    gpu_requirement = template.resource_prerequisites.gpu_requirement.value
    if gpu_requirement == "required" and not gpu_ok:
        if gpu_policy_version is not None:
            violations.add(
                rule_id=GPU_PRECONDITION_RULE_ID,
                rule_version=gpu_policy_version,
                rule_kind="policy",
                reason_code=ExclusionReasonCode.GPU_UNAVAILABLE,
                message=(
                    f"架构模板 {tid} 要求本地 GPU，但公司档案未确认任何 catalog/custom GPU 服务器。"
                ),
                unlock_conditions=gpu_unlock,
                template_constraint_id=gpu_constraint_id,
            )
            gpu_refs = (RuleReference(rule_id=GPU_PRECONDITION_RULE_ID, rule_version=gpu_policy_version),)
        else:
            fallback_constraint = gpu_constraint_id or (
                template.constraints[0].id if template.constraints else "architecture_prerequisite"
            )
            violations.add(
                rule_id=fallback_constraint,
                rule_version=template.version,
                rule_kind="architecture_prerequisite",
                reason_code=ExclusionReasonCode.GPU_UNAVAILABLE,
                message=f"架构模板 {tid} 要求本地 GPU，但公司档案未确认 GPU 服务器。",
                unlock_conditions=gpu_unlock,
                template_constraint_id=gpu_constraint_id,
            )
            gpu_refs = ()
    else:
        gpu_refs = ()

    local_req = template.prerequisites.local_generation_inference.value
    local_selected = ComponentId.LOCAL_LLM_INFERENCE.value in selected
    gpu_check_passed = True
    if gpu_requirement == "required":
        gpu_check_passed = gpu_ok
    elif gpu_requirement == "required_for_local_generation":
        gpu_check_passed = (not local_selected) or gpu_ok
    prereq_checks.append(
        PrerequisiteCheckTrace(
            check_id="gpu_availability",
            passed=gpu_check_passed,
            detail=_truncate(
                "公司档案已确认 catalog/custom GPU 服务器。"
                if gpu_ok
                else "公司档案未确认任何 catalog/custom GPU 服务器。",
                500,
            ),
            rule_refs=gpu_refs,
        )
    )
    if local_req == "required":
        local_passed = local_selected and gpu_ok
        local_refs = gpu_refs if not local_passed else ()
    elif local_req == "optional":
        local_passed = True
        local_refs = ()
    else:
        local_passed = not local_selected or gpu_ok
        local_refs = ()
    prereq_checks.append(
        PrerequisiteCheckTrace(
            check_id="local_generation",
            passed=local_passed,
            detail=_truncate(
                f"模板本地生成要求={local_req}，"
                f"本次{'已' if local_selected else '未'}纳入本地推理组件"
                f"{'，且 GPU 已确认' if gpu_ok else '，且 GPU 未确认'}。",
                500,
            ),
            rule_refs=local_refs,
        )
    )

    external_mode = template.prerequisites.external_services.value
    public_selected = ComponentId.PUBLIC_LLM_API.value in selected
    if external_mode == "required":
        external_passed = public_selected and ComponentId.PUBLIC_LLM_API.value not in excluded_component_hits
        external_refs = tuple(
            _hit_ref(hit)
            for hit in excluded_component_hits.get(ComponentId.PUBLIC_LLM_API.value, [])
        )
    elif external_mode == "conditional":
        external_passed = True
        external_refs = ()
    else:
        external_passed = not public_selected
        external_refs = ()
    prereq_checks.append(
        PrerequisiteCheckTrace(
            check_id="external_services",
            passed=external_passed,
            detail=_truncate(
                f"模板外部服务依赖={external_mode}，公共模型 API 组件"
                f"{'已' if public_selected else '未'}纳入"
                f"{'（被规则排除）' if ComponentId.PUBLIC_LLM_API.value in excluded_component_hits else ''}。",
                500,
            ),
            rule_refs=external_refs,
        )
    )

    # 9) Capability closure.
    capabilities: "OrderedDict[str, None]" = OrderedDict()
    for capability in base_caps:
        provider = CAPABILITY_PROVIDER.get(CapabilityId(capability))
        provider_id = provider.value if provider is not None else None
        if provider_id is None or provider_id in selected:
            capabilities[capability] = None
    for capability in required_caps_ordered:
        if capability in capabilities:
            continue
        if capability in offered_caps:
            provider = CAPABILITY_PROVIDER.get(CapabilityId(capability))
            provider_id = provider.value if provider is not None else None
            if provider_id is None or provider_id in selected:
                capabilities[capability] = None
    # Addon capabilities are concrete whenever their provider component made
    # it into the selected shape (e.g. business_api_tool required by a rule
    # also supplies business_tool_integration).
    for capability in addon_caps:
        if capability in capabilities:
            continue
        provider = CAPABILITY_PROVIDER.get(CapabilityId(capability))
        provider_id = provider.value if provider is not None else None
        if provider_id is not None and provider_id in selected:
            capabilities[capability] = None

    # 10) Quality floor check (must hold for every feasible candidate).
    missing_quality = [cap for cap in quality_caps if cap not in capabilities]
    quality_passed = not missing_quality
    if missing_quality:
        for cap in missing_quality:
            if cap not in cap_traces or cap_traces[cap].satisfied:
                violations.add(
                    rule_id=quality_ref.rule_id,
                    rule_version=quality_ref.rule_version,
                    rule_kind="quality_floor",
                    reason_code=ExclusionReasonCode.QUALITY_GATE_NOT_MET,
                    message=(
                        f"架构模板 {tid} 未满足质量门槛必需能力 {cap}，质量门不通过，候选被排除。"
                    ),
                )
    prereq_checks.append(
        PrerequisiteCheckTrace(
            check_id="quality_floor",
            passed=quality_passed,
            detail=_truncate(
                "质量门槛必需能力全部满足。"
                if quality_passed
                else f"质量门槛缺少能力：{'、'.join(missing_quality)}。",
                500,
            ),
            rule_refs=(quality_ref,) if not quality_passed else (),
        )
    )

    # Re-run capability trace satisfaction consistent with closure.
    final_cap_traces: list[CapabilityRequirementTrace] = []
    for capability in required_caps_ordered:
        trace = cap_traces.get(capability)
        if trace is None:
            satisfied = capability in capabilities
            trace = CapabilityRequirementTrace(
                capability=CapabilityId(capability),
                provider_component=CAPABILITY_PROVIDER.get(CapabilityId(capability)),
                satisfied=satisfied,
                reason=_truncate(
                    f"能力 {capability} {'已' if satisfied else '未'}由架构模板 {tid} 提供。",
                    500,
                ),
                rule_refs=_dedupe_refs(cap_refs.get(capability, [])),
            )
        final_cap_traces.append(trace)

    component_ids = tuple(
        ComponentId(component_id)
        for component_id in component_order
        if component_id in selected
    )
    required_caps_tuple = tuple(CapabilityId(cap) for cap in required_caps_ordered)
    violation_items = violations.items()
    candidate = CandidateTrace(
        template_id=template.id,
        template_version=template.version,
        deployment_form=template.deployment_form.value,
        feasible=not violation_items,
        component_ids=component_ids,
        capabilities=tuple(CapabilityId(cap) for cap in capabilities),
        required_capabilities=required_caps_tuple,
        upgrades=tuple(upgrades),
        capability_requirements=tuple(final_cap_traces),
        prerequisite_checks=tuple(prereq_checks),
        violations=violation_items,
        notes=tuple(notes),
    )
    return candidate


__all__ = [
    "ALL_TIERS",
    "CAPABILITY_PROVIDER",
    "COMPONENT_NAME_BY_ID",
    "COMPONENT_TYPE_BY_ID",
    "CandidateBuildError",
    "CandidateBuildResult",
    "RULE_REASON_CODE",
    "build_architecture_candidates",
    "gpu_available",
]
