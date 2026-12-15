"""Architecture template data tests (T4).

Covers: the four versioned YAML templates, stable component/capability
vocabulary, execution prerequisites, absence of invented performance numbers,
loader negative controls and serialization round-trips.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from app.schemas.architectures import (
    ArchitectureCapabilities,
    ArchitectureCatalog,
    ArchitectureId,
    ArchitectureTemplate,
    CapabilityId,
    ComponentId,
    ComponentPlacement,
    ComponentRequirement,
    DeploymentForm,
    ExternalServiceDependency,
    GpuRequirement,
    RequirementLevel,
)
from app.services.catalog_loader import (
    ARCHITECTURES_DIR,
    CatalogLoadError,
    architecture_ids,
    capability_ids,
    component_ids,
    load_architecture,
    load_architectures,
    load_architecture_templates,
    template_vocabulary,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_IDS = (
    "lightweight_api",
    "private_single_node",
    "hybrid",
    "distributed",
)
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$")


@pytest.fixture(scope="module")
def templates() -> ArchitectureCatalog:
    return load_architectures()


def _template_dicts(catalog: ArchitectureCatalog) -> dict[str, dict[str, Any]]:
    return {
        template.id.value: template.model_dump(mode="json")
        for template in catalog.templates
    }


def _write_templates(root: Path, documents: dict[str, dict[str, Any]]) -> None:
    directory = root / ARCHITECTURES_DIR
    directory.mkdir(parents=True, exist_ok=True)
    for file_id, document in documents.items():
        (directory / f"{file_id}.yaml").write_text(
            yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )


def _leaves(value: Any) -> list[Any]:
    if isinstance(value, dict):
        result: list[Any] = []
        for item in value.values():
            result.extend(_leaves(item))
        return result
    if isinstance(value, list):
        result = []
        for item in value:
            result.extend(_leaves(item))
        return result
    return [value]


# ---------------------------------------------------------------------------
# Positive: four templates, unique ids, versions
# ---------------------------------------------------------------------------
class TestTemplateCatalog:
    def test_exactly_four_template_files(self) -> None:
        directory = PROJECT_ROOT / ARCHITECTURES_DIR
        files = sorted(path.name for path in directory.glob("*.yaml"))
        assert files == sorted(f"{template_id}.yaml" for template_id in EXPECTED_IDS)

    def test_four_templates_loaded_with_unique_stable_ids(
        self, templates: ArchitectureCatalog
    ) -> None:
        assert isinstance(templates, ArchitectureCatalog)
        assert len(templates.templates) == 4
        ids = tuple(template.id.value for template in templates.templates)
        assert ids == EXPECTED_IDS
        assert len(set(ids)) == 4
        assert architecture_ids() == EXPECTED_IDS

    def test_template_metadata_versioned(self, templates: ArchitectureCatalog) -> None:
        for template in templates.templates:
            assert template.schema_version == "1.0.0"
            assert SEMVER.match(template.version), template.version
            assert template.version == "1.0.0"
            assert template.created_at.tzinfo is not None
            assert template.source_versions.root, template.id
            assert template.assumptions, template.id
            assert template.description.strip()
            assert template.applicability.suitable_when
            assert template.applicability.unsuitable_when
            assert template.constraints
            assert template.confidence.value == "low"

    def test_load_alias_and_explicit_root_equivalent(
        self, templates: ArchitectureCatalog
    ) -> None:
        assert load_architecture_templates(PROJECT_ROOT) == templates
        assert load_architectures(PROJECT_ROOT) == templates
        assert load_architecture("hybrid", PROJECT_ROOT).id is ArchitectureId.HYBRID
        assert load_architecture(ArchitectureId.HYBRID).id is ArchitectureId.HYBRID
        for template_id in EXPECTED_IDS:
            assert templates.get(template_id).id.value == template_id

    def test_unknown_template_id_rejected(
        self, templates: ArchitectureCatalog
    ) -> None:
        with pytest.raises(CatalogLoadError):
            load_architecture("not_an_architecture")

    # -----------------------------------------------------------------------
    # Vocabulary consistency
    # -----------------------------------------------------------------------
    def test_vocabulary_stable_and_consistent(
        self, templates: ArchitectureCatalog
    ) -> None:
        vocabulary = template_vocabulary()
        assert tuple(vocabulary.architectures) == EXPECTED_IDS
        assert component_ids() == vocabulary.components
        assert capability_ids() == vocabulary.capabilities
        assert len(set(vocabulary.components)) == len(vocabulary.components)
        assert len(set(vocabulary.capabilities)) == len(vocabulary.capabilities)

        for required_component in (
            "public_llm_api",
            "local_llm_inference",
            "business_api_tool",
            "acl_policy_service",
            "citation_service",
            "audit_log_service",
            "human_review_console",
        ):
            assert required_component in vocabulary.components
        for required_capability in (
            "external_model_api",
            "local_data_processing",
            "local_generation_inference",
            "business_tool_integration",
            "acl_prefilter",
            "citation",
            "strict_citation",
            "audit",
            "human_review",
            "cache_isolation",
        ):
            assert required_capability in vocabulary.capabilities

        for template in templates.templates:
            component_ids_in_template = [c.id for c in template.components]
            assert len(component_ids_in_template) == len(set(component_ids_in_template))
            for component in template.components:
                assert component.id.value in vocabulary.components
                assert component.role.value in vocabulary.component_roles
                assert component.placement.value in vocabulary.component_placements
                assert component.requirement.value in vocabulary.component_requirements
            for capability in (
                template.capabilities.base + template.capabilities.compliance_layer_addons
            ):
                assert capability.value in vocabulary.capabilities
            assert not (
                set(template.capabilities.base)
                & set(template.capabilities.compliance_layer_addons)
            )
            assert template.deployment_form.value in vocabulary.deployment_forms

    # -----------------------------------------------------------------------
    # Execution prerequisites (qualitative, not performance data)
    # -----------------------------------------------------------------------
    def test_lightweight_api_prerequisites(
        self, templates: ArchitectureCatalog
    ) -> None:
        template = templates.get("lightweight_api")
        prerequisites = template.prerequisites
        assert prerequisites.external_services is ExternalServiceDependency.REQUIRED
        assert prerequisites.external_service_authorization_required is True
        assert prerequisites.data_egress_constraints_apply is True
        assert prerequisites.local_generation_inference is RequirementLevel.NOT_REQUIRED
        assert prerequisites.horizontal_scaling_target is False
        assert template.deployment_form is DeploymentForm.EXTERNAL_API
        assert template.resource_prerequisites.gpu_requirement is GpuRequirement.NOT_REQUIRED
        assert CapabilityId.EXTERNAL_MODEL_API in template.capabilities.base
        components = {c.id: c for c in template.components}
        assert components[ComponentId.PUBLIC_LLM_API].placement is ComponentPlacement.EXTERNAL_SERVICE
        assert components[ComponentId.PUBLIC_LLM_API].requirement is ComponentRequirement.REQUIRED
        assert ComponentId.LOCAL_LLM_INFERENCE not in components
        assert CapabilityId.LOCAL_GENERATION_INFERENCE not in template.capabilities.base

    def test_private_single_node_prerequisites(
        self, templates: ArchitectureCatalog
    ) -> None:
        template = templates.get("private_single_node")
        prerequisites = template.prerequisites
        assert prerequisites.external_services is ExternalServiceDependency.NOT_USED
        assert prerequisites.external_service_authorization_required is False
        assert prerequisites.data_egress_constraints_apply is False
        assert prerequisites.local_generation_inference is RequirementLevel.REQUIRED
        assert prerequisites.local_data_processing is RequirementLevel.REQUIRED
        assert prerequisites.horizontal_scaling_target is False
        assert template.deployment_form is DeploymentForm.SINGLE_NODE
        assert template.resource_prerequisites.gpu_requirement is GpuRequirement.REQUIRED
        assert CapabilityId.LOCAL_GENERATION_INFERENCE in template.capabilities.base
        assert CapabilityId.LOCAL_DATA_PROCESSING in template.capabilities.base
        components = {c.id: c for c in template.components}
        assert ComponentId.LOCAL_LLM_INFERENCE in components
        assert components[ComponentId.LOCAL_LLM_INFERENCE].requirement is ComponentRequirement.REQUIRED
        assert ComponentId.PUBLIC_LLM_API not in components

    def test_hybrid_prerequisites(self, templates: ArchitectureCatalog) -> None:
        template = templates.get("hybrid")
        prerequisites = template.prerequisites
        assert prerequisites.external_services is ExternalServiceDependency.CONDITIONAL
        assert prerequisites.external_service_authorization_required is True
        assert prerequisites.data_egress_constraints_apply is True
        assert prerequisites.local_generation_inference is RequirementLevel.OPTIONAL
        assert prerequisites.horizontal_scaling_target is False
        assert template.deployment_form is DeploymentForm.HYBRID_SPLIT
        assert (
            template.resource_prerequisites.gpu_requirement
            is GpuRequirement.REQUIRED_FOR_LOCAL_GENERATION
        )
        assert CapabilityId.EXTERNAL_MODEL_API in template.capabilities.base
        assert CapabilityId.LOCAL_GENERATION_INFERENCE in template.capabilities.base
        assert CapabilityId.LOCAL_DATA_PROCESSING in template.capabilities.base
        components = {c.id: c for c in template.components}
        assert components[ComponentId.LOCAL_LLM_INFERENCE].requirement is ComponentRequirement.OPTIONAL
        assert components[ComponentId.PUBLIC_LLM_API].requirement is ComponentRequirement.OPTIONAL
        constraint_ids = {constraint.id for constraint in template.constraints}
        assert "external_services_conditional" in constraint_ids

    def test_distributed_prerequisites(self, templates: ArchitectureCatalog) -> None:
        template = templates.get("distributed")
        prerequisites = template.prerequisites
        assert prerequisites.external_services is ExternalServiceDependency.NOT_USED
        assert prerequisites.external_service_authorization_required is False
        assert prerequisites.data_egress_constraints_apply is False
        assert prerequisites.local_generation_inference is RequirementLevel.REQUIRED
        assert prerequisites.local_data_processing is RequirementLevel.REQUIRED
        assert prerequisites.horizontal_scaling_target is True
        assert template.deployment_form is DeploymentForm.DISTRIBUTED_CLUSTER
        assert template.resource_prerequisites.gpu_requirement is GpuRequirement.REQUIRED
        assert CapabilityId.HORIZONTAL_SCALING in template.capabilities.base
        assert CapabilityId.INDEPENDENT_COMPONENT_SCALING in template.capabilities.base
        assert CapabilityId.LOCAL_GENERATION_INFERENCE in template.capabilities.base
        components = {c.id: c for c in template.components}
        assert ComponentId.LOCAL_LLM_INFERENCE in components
        assert ComponentId.TASK_QUEUE in components
        assert ComponentId.PUBLIC_LLM_API not in components

    def test_template_external_service_and_data_egress_flags(
        self, templates: ArchitectureCatalog
    ) -> None:
        using_external = {"lightweight_api", "hybrid"}
        for template in templates.templates:
            uses_external = template.prerequisites.external_services is not (
                ExternalServiceDependency.NOT_USED
            )
            assert template.prerequisites.data_egress_constraints_apply is uses_external
            assert template.prerequisites.external_service_authorization_required is uses_external
            assert (template.id.value in using_external) is uses_external

    def test_no_invented_numeric_performance_data(
        self, templates: ArchitectureCatalog
    ) -> None:
        for template in templates.templates:
            minimum = template.resource_prerequisites.minimum_resources
            assert minimum.status.value == "unknown"
            assert minimum.value is None
            payload = template.model_dump(mode="json")
            numbers = [
                leaf
                for leaf in _leaves(payload)
                if isinstance(leaf, (int, float)) and not isinstance(leaf, bool)
            ]
            assert numbers == [], f"{template.id}: unexpected numeric data {numbers}"
            forbidden_keys = {
                "qps",
                "latency",
                "throughput",
                "latency_ms",
                "price",
                "cost",
                "vram",
                "memory_gb",
                "gpu_memory_gb",
                "nodes",
                "node_count",
                "tokens_per_second",
            }
            found_keys: set[str] = set()

            def collect(value: Any) -> None:
                if isinstance(value, dict):
                    found_keys.update(value.keys())
                    for item in value.values():
                        collect(item)
                elif isinstance(value, list):
                    for item in value:
                        collect(item)

            collect(payload)
            assert not (found_keys & forbidden_keys), template.id

    # -----------------------------------------------------------------------
    # Serialization round-trips
    # -----------------------------------------------------------------------
    def test_serialization_roundtrip_in_process(
        self, templates: ArchitectureCatalog
    ) -> None:
        for template in templates.templates:
            assert (
                ArchitectureTemplate.model_validate_json(template.model_dump_json())
                == template
            )
        assert (
            ArchitectureCatalog.model_validate_json(templates.model_dump_json())
            == templates
        )

    def test_serialization_roundtrip_through_loader(
        self, templates: ArchitectureCatalog, tmp_path: Path
    ) -> None:
        _write_templates(tmp_path, _template_dicts(templates))
        reloaded = load_architectures(tmp_path)
        assert reloaded == templates
        for original, reloaded_template in zip(templates.templates, reloaded.templates):
            assert reloaded_template.model_dump_json() == original.model_dump_json()

    # -----------------------------------------------------------------------
    # Loader negative controls
    # -----------------------------------------------------------------------
    def test_loader_rejects_id_file_mismatch(
        self, templates: ArchitectureCatalog, tmp_path: Path
    ) -> None:
        documents = _template_dicts(templates)
        documents["lightweight_api"]["id"] = "private_single_node"
        _write_templates(tmp_path, documents)
        with pytest.raises(CatalogLoadError, match="does not match file name"):
            load_architectures(tmp_path)

    def test_loader_rejects_missing_and_unexpected_files(
        self, templates: ArchitectureCatalog, tmp_path: Path
    ) -> None:
        documents = _template_dicts(templates)
        documents.pop("hybrid")
        _write_templates(tmp_path, documents)
        with pytest.raises(CatalogLoadError, match="missing architecture template files"):
            load_architectures(tmp_path)

        other = tmp_path / "extra"
        documents = _template_dicts(templates)
        documents["extra_template"] = copy.deepcopy(documents["hybrid"])
        documents["extra_template"]["id"] = "hybrid"
        _write_templates(other, documents)
        with pytest.raises(CatalogLoadError, match="unexpected architecture template files"):
            load_architectures(other)

    def test_loader_rejects_unknown_field_and_invalid_enum(
        self, templates: ArchitectureCatalog, tmp_path: Path
    ) -> None:
        documents = _template_dicts(templates)
        documents["lightweight_api"]["qps"] = 100
        _write_templates(tmp_path / "unknown", documents)
        with pytest.raises(CatalogLoadError, match="validation failed"):
            load_architectures(tmp_path / "unknown")

        documents = _template_dicts(templates)
        documents["lightweight_api"]["deployment_form"] = "invented_form"
        _write_templates(tmp_path / "enum", documents)
        with pytest.raises(CatalogLoadError, match="validation failed"):
            load_architectures(tmp_path / "enum")

    def test_loader_rejects_duplicate_yaml_key(
        self, templates: ArchitectureCatalog, tmp_path: Path
    ) -> None:
        documents = _template_dicts(templates)
        _write_templates(tmp_path, documents)
        target = tmp_path / ARCHITECTURES_DIR / "lightweight_api.yaml"
        target.write_text(
            'schema_version: "1.0.0"\nschema_version: "1.0.0"\n', encoding="utf-8"
        )
        with pytest.raises(CatalogLoadError, match="invalid YAML"):
            load_architectures(tmp_path)

    def test_loader_rejects_duplicate_template_ids_direct(
        self, templates: ArchitectureCatalog
    ) -> None:
        with pytest.raises(ValidationError):
            ArchitectureCatalog(templates=[templates.templates[0], templates.templates[0]])

    def test_loader_rejects_duplicate_component_ids(
        self, templates: ArchitectureCatalog
    ) -> None:
        payload = templates.get("lightweight_api").model_dump(mode="json")
        payload["components"].append(copy.deepcopy(payload["components"][0]))
        with pytest.raises(ValidationError):
            ArchitectureTemplate.model_validate(payload)

    def test_loader_rejects_inconsistent_external_and_gpu_prerequisites(
        self, templates: ArchitectureCatalog
    ) -> None:
        payload = templates.get("lightweight_api").model_dump(mode="json")
        payload["prerequisites"]["data_egress_constraints_apply"] = False
        with pytest.raises(ValidationError):
            ArchitectureTemplate.model_validate(payload)

        payload = templates.get("private_single_node").model_dump(mode="json")
        payload["resource_prerequisites"]["gpu_requirement"] = "not_required"
        with pytest.raises(ValidationError):
            ArchitectureTemplate.model_validate(payload)

        payload = templates.get("private_single_node").model_dump(mode="json")
        payload["resource_prerequisites"]["gpu_requirement"] = "required"
        payload["prerequisites"]["local_generation_inference"] = "not_required"
        payload["components"] = [
            component
            for component in payload["components"]
            if component["id"] != "local_llm_inference"
        ]
        payload["capabilities"]["base"] = [
            cap for cap in payload["capabilities"]["base"] if cap != "local_generation_inference"
        ]
        with pytest.raises(ValidationError):
            ArchitectureTemplate.model_validate(payload)

        payload = templates.get("lightweight_api").model_dump(mode="json")
        payload["capabilities"]["base"].append("acl_prefilter")
        with pytest.raises(ValidationError):
            ArchitectureTemplate.model_validate(payload)

    def test_loader_rejects_capability_in_both_layers(self) -> None:
        with pytest.raises(ValidationError):
            ArchitectureCapabilities(
                base=[CapabilityId.CITATION], compliance_layer_addons=[CapabilityId.CITATION]
            )
