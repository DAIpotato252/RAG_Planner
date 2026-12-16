"""Architecture template contract: stable component/capability vocabulary.

Four architecture templates are declared as versioned YAML files under
``architectures/`` (``lightweight_api.yaml``, ``private_single_node.yaml``,
``hybrid.yaml``, ``distributed.yaml``).  This module is the single definition
of their shape and of the stable component / capability vocabulary that the
rule catalog and the standard cases reference by name.

Source: ``RAG_Planner开发计划.md`` sections 5.4, 5.5, 6, 7 and appendix A.10.
The templates carry *qualitative execution prerequisites only*; no QPS,
latency, GPU memory, price or node-count numbers are invented.  Any numeric
prerequisite that is not backed by a source is represented by an explicit
``status: unknown`` / ``value: null`` placeholder.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, field_validator, model_validator

from app.schemas.catalogs import UnknownableText
from app.schemas.common import (
    Confidence,
    SourceVersions,
    StrictBool,
    StrictModel,
    UtcDatetime,
    ensure_unique,
    non_blank_text,
)

__all__ = [
    "ARCHITECTURE_SCHEMA_VERSION",
    "ArchitectureCapabilities",
    "ArchitectureCatalog",
    "ArchitectureComponent",
    "ArchitectureConstraint",
    "ArchitectureId",
    "ArchitectureTemplate",
    "ArchitectureVocabulary",
    "Applicability",
    "CapabilityId",
    "ComponentId",
    "ComponentPlacement",
    "ComponentRequirement",
    "ComponentRole",
    "DeploymentForm",
    "ExecutionPrerequisites",
    "ExternalServiceDependency",
    "GpuRequirement",
    "RequirementLevel",
    "ResourcePrerequisites",
    "Semver",
    "architecture_vocabulary",
]

ARCHITECTURE_SCHEMA_VERSION = "1.0.0"

Semver = Annotated[
    str,
    StringConstraints(
        pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$",
        min_length=5,
        max_length=64,
    ),
]
ConstraintId = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$", max_length=64)
]


class ArchitectureId(str, Enum):
    """Stable architecture template identifiers (development plan 5.5)."""

    LIGHTWEIGHT_API = "lightweight_api"
    PRIVATE_SINGLE_NODE = "private_single_node"
    HYBRID = "hybrid"
    DISTRIBUTED = "distributed"


class ComponentId(str, Enum):
    """Stable component identifiers referenced by templates, rules and cases."""

    API_GATEWAY = "api_gateway"
    DOCUMENT_PARSER = "document_parser"
    EMBEDDING_MODEL = "embedding_model"
    VECTOR_STORE = "vector_store"
    RETRIEVAL_SERVICE = "retrieval_service"
    RERANKER = "reranker"
    PUBLIC_LLM_API = "public_llm_api"
    LOCAL_LLM_INFERENCE = "local_llm_inference"
    BUSINESS_API_TOOL = "business_api_tool"
    ACL_POLICY_SERVICE = "acl_policy_service"
    CITATION_SERVICE = "citation_service"
    AUDIT_LOG_SERVICE = "audit_log_service"
    HUMAN_REVIEW_CONSOLE = "human_review_console"
    CACHE_SERVICE = "cache_service"
    TASK_QUEUE = "task_queue"
    MONITORING = "monitoring"


class CapabilityId(str, Enum):
    """Stable capability identifiers required by hard constraints and add-ons."""

    EXTERNAL_MODEL_API = "external_model_api"
    LOCAL_DATA_PROCESSING = "local_data_processing"
    LOCAL_GENERATION_INFERENCE = "local_generation_inference"
    BUSINESS_TOOL_INTEGRATION = "business_tool_integration"
    ACL_PREFILTER = "acl_prefilter"
    CITATION = "citation"
    STRICT_CITATION = "strict_citation"
    AUDIT = "audit"
    HUMAN_REVIEW = "human_review"
    CACHE_ISOLATION = "cache_isolation"
    HORIZONTAL_SCALING = "horizontal_scaling"
    INDEPENDENT_COMPONENT_SCALING = "independent_component_scaling"


class ComponentRole(str, Enum):
    INGRESS = "ingress"
    PARSING = "parsing"
    EMBEDDING = "embedding"
    INDEXING = "indexing"
    RETRIEVAL = "retrieval"
    RERANKING = "reranking"
    GENERATION = "generation"
    BUSINESS_TOOL = "business_tool"
    ACCESS_CONTROL = "access_control"
    CITATION = "citation"
    AUDIT = "audit"
    HUMAN_REVIEW = "human_review"
    CACHING = "caching"
    MESSAGING = "messaging"
    OBSERVABILITY = "observability"


class ComponentPlacement(str, Enum):
    LOCAL = "local"
    PRIVATE_INFRASTRUCTURE = "private_infrastructure"
    LOCAL_OR_PRIVATE = "local_or_private"
    EXTERNAL_SERVICE = "external_service"
    DISTRIBUTED_NODES = "distributed_nodes"


class ComponentRequirement(str, Enum):
    REQUIRED = "required"
    OPTIONAL = "optional"
    CONDITIONAL = "conditional"


class DeploymentForm(str, Enum):
    EXTERNAL_API = "external_api"
    SINGLE_NODE = "single_node"
    HYBRID_SPLIT = "hybrid_split"
    DISTRIBUTED_CLUSTER = "distributed_cluster"


class ExternalServiceDependency(str, Enum):
    REQUIRED = "required"
    CONDITIONAL = "conditional"
    NOT_USED = "not_used"


class RequirementLevel(str, Enum):
    REQUIRED = "required"
    OPTIONAL = "optional"
    NOT_REQUIRED = "not_required"


class GpuRequirement(str, Enum):
    REQUIRED = "required"
    REQUIRED_FOR_LOCAL_GENERATION = "required_for_local_generation"
    NOT_REQUIRED = "not_required"


class ArchitectureComponent(StrictModel):
    """A named role in a template; references the stable component vocabulary."""

    id: ComponentId
    role: ComponentRole
    placement: ComponentPlacement
    requirement: ComponentRequirement


class ArchitectureCapabilities(StrictModel):
    """Base capabilities plus the attachable high-compliance add-on layer.

    Development plan 5.5: permission prefiltering, audit, human review, strict
    citation and cache isolation are an *additional layer*, not a separate
    architecture template.
    """

    base: Annotated[list[CapabilityId], Field(min_length=1, max_length=32)]
    compliance_layer_addons: Annotated[list[CapabilityId], Field(max_length=32)]

    @field_validator("base", "compliance_layer_addons")
    @classmethod
    def _unique(cls, value: list[CapabilityId]) -> list[CapabilityId]:
        return ensure_unique(value)

    @model_validator(mode="after")
    def _disjoint(self) -> "ArchitectureCapabilities":
        overlap = set(self.base) & set(self.compliance_layer_addons)
        if overlap:
            raise ValueError(
                "capabilities must not appear in both base and compliance_layer_addons: "
                + ", ".join(sorted(item.value for item in overlap))
            )
        return self


class ArchitectureConstraint(StrictModel):
    """Qualitative template constraint with a stable identifier."""

    id: ConstraintId
    description: non_blank_text(500)


class Applicability(StrictModel):
    """Qualitative suitability statements (no numeric capacity claims)."""

    suitable_when: Annotated[list[non_blank_text(300)], Field(min_length=1, max_length=20)]
    unsuitable_when: Annotated[list[non_blank_text(300)], Field(min_length=1, max_length=20)]


class ExecutionPrerequisites(StrictModel):
    """Execution prerequisites of a template (not performance data)."""

    external_services: ExternalServiceDependency
    external_service_authorization_required: StrictBool
    data_egress_constraints_apply: StrictBool
    local_generation_inference: RequirementLevel
    local_data_processing: RequirementLevel
    horizontal_scaling_target: StrictBool

    @model_validator(mode="after")
    def _consistent_external_services(self) -> "ExecutionPrerequisites":
        if self.external_services is ExternalServiceDependency.NOT_USED:
            if self.external_service_authorization_required:
                raise ValueError(
                    "external_service_authorization_required must be false when "
                    "external_services=not_used"
                )
            if self.data_egress_constraints_apply:
                raise ValueError(
                    "data_egress_constraints_apply must be false when external_services=not_used"
                )
        else:
            if not self.external_service_authorization_required:
                raise ValueError(
                    "external_service_authorization_required must be true when the template "
                    "uses external services"
                )
            if not self.data_egress_constraints_apply:
                raise ValueError(
                    "data_egress_constraints_apply must be true when the template uses "
                    "external services"
                )
        return self


class ResourcePrerequisites(StrictModel):
    """Qualitative resource prerequisites; unsourced minimums stay ``unknown``."""

    gpu_requirement: GpuRequirement
    minimum_resources: UnknownableText
    notes: Annotated[list[non_blank_text(300)], Field(max_length=20)]


class ArchitectureTemplate(StrictModel):
    """A versioned architecture template (development plan 5.5 and 6)."""

    schema_version: Literal["1.0.0"]
    id: ArchitectureId
    version: Semver
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: Annotated[list[non_blank_text(500)], Field(max_length=20)]
    confidence: Confidence
    description: non_blank_text(1000)
    deployment_form: DeploymentForm
    prerequisites: ExecutionPrerequisites
    resource_prerequisites: ResourcePrerequisites
    components: Annotated[list[ArchitectureComponent], Field(min_length=1, max_length=32)]
    capabilities: ArchitectureCapabilities
    constraints: Annotated[list[ArchitectureConstraint], Field(min_length=1, max_length=32)]
    applicability: Applicability

    @field_validator("components")
    @classmethod
    def _unique_components(
        cls, value: list[ArchitectureComponent]
    ) -> list[ArchitectureComponent]:
        ids = [component.id for component in value]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate component ids in architecture template")
        return value

    @field_validator("constraints")
    @classmethod
    def _unique_constraints(
        cls, value: list[ArchitectureConstraint]
    ) -> list[ArchitectureConstraint]:
        ids = [constraint.id for constraint in value]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate constraint ids in architecture template")
        return value

    @model_validator(mode="after")
    def _consistent_gpu_requirement(self) -> "ArchitectureTemplate":
        local_generation = self.prerequisites.local_generation_inference
        gpu = self.resource_prerequisites.gpu_requirement
        if gpu is GpuRequirement.REQUIRED:
            if local_generation is not RequirementLevel.REQUIRED:
                raise ValueError(
                    "gpu_requirement=required requires local_generation_inference=required"
                )
        if gpu is GpuRequirement.REQUIRED_FOR_LOCAL_GENERATION:
            if local_generation is RequirementLevel.NOT_REQUIRED:
                raise ValueError(
                    "gpu_requirement=required_for_local_generation requires local "
                    "generation inference to be at least optional"
                )
        if gpu is GpuRequirement.NOT_REQUIRED and local_generation is not RequirementLevel.NOT_REQUIRED:
            raise ValueError(
                "local_generation_inference must be not_required when gpu_requirement=not_required"
            )
        # A template that performs local generation inference must declare the
        # matching component and capability so the engine can check rule
        # requirements; a template without local generation must declare neither.
        has_component = any(
            component.id is ComponentId.LOCAL_LLM_INFERENCE for component in self.components
        )
        capability_declared = CapabilityId.LOCAL_GENERATION_INFERENCE in self.capabilities.base
        if local_generation is RequirementLevel.NOT_REQUIRED:
            if has_component or capability_declared:
                raise ValueError(
                    "local generation component/capability is only allowed when "
                    "local_generation_inference is required or optional"
                )
        elif not (has_component and capability_declared):
            raise ValueError(
                f"local_generation_inference={local_generation.value} requires both the "
                "local_llm_inference component and the local_generation_inference "
                "capability"
            )
        return self


class ArchitectureCatalog(StrictModel):
    """Loaded set of architecture templates with unique identifiers."""

    schema_version: Literal["1.0.0"] = "1.0.0"
    templates: Annotated[list[ArchitectureTemplate], Field(min_length=1, max_length=32)]

    @model_validator(mode="after")
    def _unique_ids(self) -> "ArchitectureCatalog":
        ids = [template.id for template in self.templates]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate architecture template ids")
        return self

    def get(self, template_id: str | ArchitectureId) -> ArchitectureTemplate:
        target = template_id.value if isinstance(template_id, ArchitectureId) else template_id
        for template in self.templates:
            if template.id.value == target:
                return template
        raise KeyError(target)


@dataclass(frozen=True)
class ArchitectureVocabulary:
    """Stable identifiers used by templates, rules and standard cases."""

    architectures: tuple[str, ...]
    components: tuple[str, ...]
    capabilities: tuple[str, ...]
    component_roles: tuple[str, ...]
    component_placements: tuple[str, ...]
    component_requirements: tuple[str, ...]
    deployment_forms: tuple[str, ...]


def architecture_vocabulary() -> ArchitectureVocabulary:
    """Return the static architecture/component/capability vocabulary."""

    def _values(enum_cls: Any) -> tuple[str, ...]:
        return tuple(item.value for item in enum_cls)

    return ArchitectureVocabulary(
        architectures=_values(ArchitectureId),
        components=_values(ComponentId),
        capabilities=_values(CapabilityId),
        component_roles=_values(ComponentRole),
        component_placements=_values(ComponentPlacement),
        component_requirements=_values(ComponentRequirement),
        deployment_forms=_values(DeploymentForm),
    )
