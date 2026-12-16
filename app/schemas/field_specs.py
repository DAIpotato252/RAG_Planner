"""Single source of truth for CompanyProfile field UI metadata and presets.

Every input field on the Pydantic models carries ``x-ui`` metadata produced by
:func:`ui`.  The exported JSON Schema, the appendix-A field coverage report and
the range preset tables are all derived from this module, so there is no
hand-maintained second copy of the field specification.

Preset semantics
----------------
* ``lower`` / ``upper`` are already converted into the canonical unit of the
  owning field (``unit``): GB for document size/memory, TB for storage, major
  currency units for budgets (1 万 = 10 000 major units), ``percent`` for
  ratios, integer counts for count fields.
* A ``None`` bound means unbounded on that side.  The matching
  ``*_inclusive`` flag is always ``false`` when the bound is ``None``.
* ``lower_inclusive`` / ``upper_inclusive`` define a closed ``[a, b]`` interval
  when ``true`` and an open ``(a, b)`` boundary when ``false``.
"""

from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------------------
# Numeric bounds used both by validators and by x-ui ``allowed_range``.
# ---------------------------------------------------------------------------
MAX_COUNT = 1_000_000_000_000
MAX_USERS = 1_000_000_000
MAX_QUESTIONS_PER_DAY = 1_000_000
MAX_ANSWER_CHARS = 10_000_000
MAX_SECONDS = 86_400
MAX_GB = 1_000_000
MAX_TB = 1_000_000
MAX_MONEY = 1_000_000_000_000
MAX_YEARS = 1_000
MAX_SERVER_COUNT = 10_000
MAX_GPU_COUNT = 1_024
MAX_GPU_MEMORY_GB = 4_096
MAX_CPU_CORES = 65_536
MAX_SOCKETS = 64

# ---------------------------------------------------------------------------
# Appendix refs.  "A.x <字段>" strings match the exact appendix-A table rows
# (checked by tests against RAG_Planner开发计划.md).  Non-appendix refs are
# synthetic containers / envelope metadata.
# ---------------------------------------------------------------------------
ENVELOPE_REF = "E 公共信封"
GROUP_REF_PREFIX = "G 分组: "
DEVICE_GROUP_STRUCT_REF = "G 设备分组结构"

STEP_TITLES: dict[int, str] = {
    1: "项目与场景",
    2: "文档规模与格式",
    3: "使用规模与时延",
    4: "数据、安全与权限",
    5: "部署方式与已有设备",
    6: "预算、运维与偏好",
    7: "示例文件导入与本地分析",
}

# ---------------------------------------------------------------------------
# Preset tables.  Each preset: id, label (from appendix A), bounds, unit.
# ---------------------------------------------------------------------------
_RAW_PRESETS: dict[str, list[dict[str, Any]]] = {
    "document_total_size": [
        {"id": "lt_1gb", "label": "<1 GB", "lower": 0, "upper": 1, "lower_inclusive": False, "upper_inclusive": False, "unit": "GB"},
        {"id": "1_to_10gb", "label": "1～10 GB", "lower": 1, "upper": 10, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "10_to_100gb", "label": "10～100 GB", "lower": 10, "upper": 100, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "100gb_to_1tb", "label": "100 GB～1 TB", "lower": 100, "upper": 1024, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "1_to_10tb", "label": "1～10 TB", "lower": 1024, "upper": 10240, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "gt_10tb", "label": ">10 TB", "lower": 10240, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "unit": "GB"},
    ],
    "file_count": [
        {"id": "lt_100", "label": "<100", "lower": 0, "upper": 100, "lower_inclusive": True, "upper_inclusive": False, "unit": "files"},
        {"id": "100_to_1000", "label": "100～1,000", "lower": 100, "upper": 1000, "lower_inclusive": True, "upper_inclusive": True, "unit": "files"},
        {"id": "1000_to_10000", "label": "1,000～10,000", "lower": 1000, "upper": 10000, "lower_inclusive": True, "upper_inclusive": True, "unit": "files"},
        {"id": "10k_to_100k", "label": "1万～10万", "lower": 10000, "upper": 100000, "lower_inclusive": True, "upper_inclusive": True, "unit": "files"},
        {"id": "100k_to_1m", "label": "10万～100万", "lower": 100000, "upper": 1000000, "lower_inclusive": True, "upper_inclusive": True, "unit": "files"},
        {"id": "gt_1m", "label": ">100万", "lower": 1000000, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "unit": "files"},
    ],
    "page_count": [
        {"id": "lt_10k", "label": "<1万", "lower": 0, "upper": 10000, "lower_inclusive": True, "upper_inclusive": False, "unit": "pages"},
        {"id": "10k_to_100k", "label": "1万～10万", "lower": 10000, "upper": 100000, "lower_inclusive": True, "upper_inclusive": True, "unit": "pages"},
        {"id": "100k_to_1m", "label": "10万～100万", "lower": 100000, "upper": 1000000, "lower_inclusive": True, "upper_inclusive": True, "unit": "pages"},
        {"id": "1m_to_10m", "label": "100万～1,000万", "lower": 1000000, "upper": 10000000, "lower_inclusive": True, "upper_inclusive": True, "unit": "pages"},
        {"id": "gt_10m", "label": ">1,000万", "lower": 10000000, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "unit": "pages"},
    ],
    "share_ratio": [
        {"id": "almost_none", "label": "几乎无（<5%）", "lower": 0, "upper": 5, "lower_inclusive": True, "upper_inclusive": False, "unit": "percent"},
        {"id": "few", "label": "少量（5%～20%）", "lower": 5, "upper": 20, "lower_inclusive": True, "upper_inclusive": True, "unit": "percent"},
        {"id": "some", "label": "部分（20%～50%）", "lower": 20, "upper": 50, "lower_inclusive": True, "upper_inclusive": True, "unit": "percent"},
        {"id": "many", "label": "较多（50%～80%）", "lower": 50, "upper": 80, "lower_inclusive": True, "upper_inclusive": True, "unit": "percent"},
        {"id": "most", "label": "绝大部分（>80%）", "lower": 80, "upper": 100, "lower_inclusive": False, "upper_inclusive": True, "unit": "percent"},
    ],
    "update_scale": [
        {"id": "lt_1pct", "label": "<1%", "lower": 0, "upper": 1, "lower_inclusive": True, "upper_inclusive": False, "unit": "percent"},
        {"id": "1_to_5pct", "label": "1%～5%", "lower": 1, "upper": 5, "lower_inclusive": True, "upper_inclusive": True, "unit": "percent"},
        {"id": "5_to_20pct", "label": "5%～20%", "lower": 5, "upper": 20, "lower_inclusive": True, "upper_inclusive": True, "unit": "percent"},
        {"id": "20_to_50pct", "label": "20%～50%", "lower": 20, "upper": 50, "lower_inclusive": True, "upper_inclusive": True, "unit": "percent"},
        {"id": "gt_50pct", "label": ">50%", "lower": 50, "upper": 100, "lower_inclusive": False, "upper_inclusive": True, "unit": "percent"},
    ],
    "daily_active_users": [
        {"id": "1_to_10", "label": "1～10", "lower": 1, "upper": 10, "lower_inclusive": True, "upper_inclusive": True, "unit": "people"},
        {"id": "11_to_50", "label": "11～50", "lower": 11, "upper": 50, "lower_inclusive": True, "upper_inclusive": True, "unit": "people"},
        {"id": "51_to_200", "label": "51～200", "lower": 51, "upper": 200, "lower_inclusive": True, "upper_inclusive": True, "unit": "people"},
        {"id": "201_to_1000", "label": "201～1,000", "lower": 201, "upper": 1000, "lower_inclusive": True, "upper_inclusive": True, "unit": "people"},
        {"id": "1001_to_10000", "label": "1,001～10,000", "lower": 1001, "upper": 10000, "lower_inclusive": True, "upper_inclusive": True, "unit": "people"},
        {"id": "gt_10000", "label": ">10,000", "lower": 10000, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "unit": "people"},
    ],
    "questions_per_user_per_day": [
        {"id": "1_to_5", "label": "1～5", "lower": 1, "upper": 5, "lower_inclusive": True, "upper_inclusive": True, "unit": "questions_per_person_per_day"},
        {"id": "6_to_20", "label": "6～20", "lower": 6, "upper": 20, "lower_inclusive": True, "upper_inclusive": True, "unit": "questions_per_person_per_day"},
        {"id": "21_to_50", "label": "21～50", "lower": 21, "upper": 50, "lower_inclusive": True, "upper_inclusive": True, "unit": "questions_per_person_per_day"},
        {"id": "51_to_100", "label": "51～100", "lower": 51, "upper": 100, "lower_inclusive": True, "upper_inclusive": True, "unit": "questions_per_person_per_day"},
        {"id": "gt_100", "label": ">100", "lower": 100, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "unit": "questions_per_person_per_day"},
    ],
    "acceptable_wait_time": [
        {"id": "lt_2s", "label": "<2 秒", "lower": 0, "upper": 2, "lower_inclusive": False, "upper_inclusive": False, "unit": "seconds"},
        {"id": "2_to_5s", "label": "2～5 秒", "lower": 2, "upper": 5, "lower_inclusive": True, "upper_inclusive": True, "unit": "seconds"},
        {"id": "5_to_10s", "label": "5～10 秒", "lower": 5, "upper": 10, "lower_inclusive": True, "upper_inclusive": True, "unit": "seconds"},
        {"id": "10_to_30s", "label": "10～30 秒", "lower": 10, "upper": 30, "lower_inclusive": True, "upper_inclusive": True, "unit": "seconds"},
        {"id": "gt_30s", "label": ">30 秒", "lower": 30, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "unit": "seconds"},
    ],
    "memory_total_gb": [
        {"id": "32gb", "label": "32 GB", "lower": 32, "upper": 32, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "64gb", "label": "64 GB", "lower": 64, "upper": 64, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "128gb", "label": "128 GB", "lower": 128, "upper": 128, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "256gb", "label": "256 GB", "lower": 256, "upper": 256, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "512gb", "label": "512 GB", "lower": 512, "upper": 512, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "1tb", "label": "1 TB", "lower": 1024, "upper": 1024, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
        {"id": "2tb", "label": "2 TB", "lower": 2048, "upper": 2048, "lower_inclusive": True, "upper_inclusive": True, "unit": "GB"},
    ],
    "storage_capacity_tb": [
        {"id": "lt_1tb", "label": "<1 TB", "lower": 0, "upper": 1, "lower_inclusive": False, "upper_inclusive": False, "unit": "TB"},
        {"id": "1_to_4tb", "label": "1～4 TB", "lower": 1, "upper": 4, "lower_inclusive": True, "upper_inclusive": True, "unit": "TB"},
        {"id": "4_to_16tb", "label": "4～16 TB", "lower": 4, "upper": 16, "lower_inclusive": True, "upper_inclusive": True, "unit": "TB"},
        {"id": "16_to_64tb", "label": "16～64 TB", "lower": 16, "upper": 64, "lower_inclusive": True, "upper_inclusive": True, "unit": "TB"},
        {"id": "gt_64tb", "label": ">64 TB", "lower": 64, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "unit": "TB"},
    ],
    "one_time_budget": [
        {"id": "lt_50k", "label": "<5 万", "lower": 0, "upper": 50000, "lower_inclusive": True, "upper_inclusive": False, "unit": "major"},
        {"id": "50k_to_200k", "label": "5～20 万", "lower": 50000, "upper": 200000, "lower_inclusive": True, "upper_inclusive": True, "unit": "major"},
        {"id": "200k_to_500k", "label": "20～50 万", "lower": 200000, "upper": 500000, "lower_inclusive": True, "upper_inclusive": True, "unit": "major"},
        {"id": "500k_to_1m", "label": "50～100 万", "lower": 500000, "upper": 1000000, "lower_inclusive": True, "upper_inclusive": True, "unit": "major"},
        {"id": "1m_to_5m", "label": "100～500 万", "lower": 1000000, "upper": 5000000, "lower_inclusive": True, "upper_inclusive": True, "unit": "major"},
        {"id": "gt_5m", "label": ">500 万", "lower": 5000000, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "unit": "major"},
    ],
    "monthly_budget": [
        {"id": "lt_5k", "label": "<0.5 万", "lower": 0, "upper": 5000, "lower_inclusive": True, "upper_inclusive": False, "unit": "major"},
        {"id": "5k_to_20k", "label": "0.5～2 万", "lower": 5000, "upper": 20000, "lower_inclusive": True, "upper_inclusive": True, "unit": "major"},
        {"id": "20k_to_50k", "label": "2～5 万", "lower": 20000, "upper": 50000, "lower_inclusive": True, "upper_inclusive": True, "unit": "major"},
        {"id": "50k_to_200k", "label": "5～20 万", "lower": 50000, "upper": 200000, "lower_inclusive": True, "upper_inclusive": True, "unit": "major"},
        {"id": "gt_200k", "label": ">20 万", "lower": 200000, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "unit": "major"},
    ],
}

# Freeze presets so callers cannot accidentally mutate the shared tables.
PRESETS: dict[str, tuple[dict[str, Any], ...]] = {
    owner: tuple(dict(item) for item in items) for owner, items in _RAW_PRESETS.items()
}


def preset_bounds(owner: str) -> dict[str, dict[str, Any]]:
    """Return ``{preset_id: {lower, upper, lower_inclusive, upper_inclusive}}``."""
    return {
        item["id"]: {
            "lower": item["lower"],
            "upper": item["upper"],
            "lower_inclusive": item["lower_inclusive"],
            "upper_inclusive": item["upper_inclusive"],
        }
        for item in PRESETS[owner]
    }


def preset_ui(owner: str) -> list[dict[str, Any]]:
    """Return a JSON-serialisable copy of a preset table for ``x-ui``."""
    return [dict(item) for item in PRESETS[owner]]


def allowed_range(
    *,
    minimum: float | int,
    maximum: float | int | None,
    integer: bool,
    allow_zero: bool,
) -> dict[str, Any]:
    return {
        "min": minimum,
        "max": maximum,
        "integer": integer,
        "allow_zero": allow_zero,
    }


def ui(
    *,
    appendix_ref: str,
    step: int,
    control: str,
    required: bool = False,
    required_when: dict[str, Any] | None = None,
    show_when: dict[str, Any] | None = None,
    unit: str | None = None,
    range_spec: dict[str, Any] | None = None,
    presets: list[dict[str, Any]] | None = None,
    supports_custom: bool = False,
    unknown_handling: str = "not_allowed",
    label: str | None = None,
    normalization: str | None = None,
    system_managed: bool = False,
    item_control: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Build the ``json_schema_extra`` payload carrying one field's ``x-ui``.

    The keys cover every requirement of the task: wizard step, control type,
    required flag / condition, unit or allowed range, preset tiers, custom
    support, unknown handling and conditional display.
    """
    meta: dict[str, Any] = {
        "appendix_ref": appendix_ref,
        "label": label or appendix_ref.split(" ", 1)[-1],
        "step": step,
        "step_title": STEP_TITLES.get(step, "公共信封与分组"),
        "control": control,
        "required": required,
        "required_when": required_when,
        "show_when": show_when if show_when is not None else required_when,
        "unit": unit,
        "allowed_range": range_spec,
        "presets": presets,
        "supports_custom": supports_custom,
        "unknown_handling": unknown_handling,
    }
    if normalization is not None:
        meta["normalization"] = normalization
    if system_managed:
        meta["system_managed"] = True
    if item_control is not None:
        meta["item_control"] = item_control
    if notes is not None:
        meta["notes"] = notes
    return {"x-ui": meta}


# ===========================================================================
# Stable assessment code registry (shared by input_validation + schema export)
# ===========================================================================
HARD_CONFLICT_CODES: tuple[dict[str, str], ...] = (
    {
        "code": "data_egress_public_api_conflict",
        "rule": "Any of the four data-egress fields is explicitly false while deployment.deployment_mode is public_model_api.",
    },
    {
        "code": "external_service_not_allowed_conflict",
        "rule": "security.external_service_permission is not_allowed while deployment.deployment_mode requires an external service (public_model_api, public_cloud, or hybrid).",
    },
    {
        "code": "acl_prefilter_conflict",
        "rule": "security.acl_granularity is none while security.must_acl_prefilter is true.",
    },
    {
        "code": "high_risk_safeguards_conflict",
        "rule": "project.query_types contains high_risk_decision_support while any of must_provide_citation / must_retain_audit / must_human_review is explicitly false.",
    },
    {
        "code": "unrestricted_region_egress_conflict",
        "rule": "external_service_regions contains unrestricted while external_service_permission is allowed_specific and any of the four data-egress fields is explicitly false. This additional hard conflict is a fail-closed interpretation of an unrestricted external destination.",
    },
)

CONFIRMATION_CODES: tuple[dict[str, str], ...] = (
    {
        "code": "unknown_data_boundary_public_api_confirmation",
        "rule": "At least one data-egress field is unknown while deployment.deployment_mode is public_model_api. Not a hard conflict, but blocks readiness until the tenant confirms each data boundary.",
    },
    {
        "code": "unknown_data_boundary_confirmation",
        "rule": "At least one data-egress field is unknown while deployment.deployment_mode is public_cloud or hybrid (both may send data to external infrastructure).",
    },
    {
        "code": "unknown_external_service_confirmation",
        "rule": "external_service_permission is unknown while the deployment mode needs an external service (public_model_api, public_cloud or hybrid).",
    },
    {
        "code": "unknown_security_rule_confirmation",
        "rule": "A safety rule needed by the selected deployment/query configuration is unknown, e.g. must_acl_prefilter while acl_granularity is not none, or citation/audit/human review while high-risk decision support is selected.",
    },
    {
        "code": "unknown_high_risk_safeguards_confirmation",
        "rule": "High-risk decision support is selected while must_provide_citation / must_retain_audit / must_human_review is unknown.",
    },
    {
        "code": "unknown_realtime_integration_confirmation",
        "rule": "needs_realtime_business_systems is unknown, or it is true while external_service_permission is unknown.",
    },
    {
        "code": "unknown_budget_boundary_confirmation",
        "rule": "budget_is_hard_cap is unknown, a budget range is unknown while its currency is known, or a currency is unknown.",
    },
    {
        "code": "unrestricted_region_confirmation",
        "rule": "external_service_regions contains unrestricted or a permitted region is unknown; requires explicit confirmation.",
    },
)

WARNING_CODES: tuple[dict[str, str], ...] = (
    {
        "code": "memory_availability_unknown",
        "rule": "An existing server group has unknown currently-available memory; it must not be treated as fully free.",
    },
    {
        "code": "gpu_memory_availability_unknown",
        "rule": "A server group has GPU cards but available GPU memory is unknown; it must not be treated as fully free, so high-quality inference capacity is unconfirmed.",
    },
    {
        "code": "device_path_unknown",
        "rule": "device_path is unknown; existing devices cannot be used as a confirmed capacity baseline.",
    },
    {
        "code": "high_risk_review_unknown",
        "rule": "High-risk decision support is selected and citation/audit/human review is unknown (not explicitly required), so the safeguard must be confirmed.",
    },
    {
        "code": "realtime_system_permission_unknown",
        "rule": "Realtime business systems are needed or unknown while external service permission is unknown; integration feasibility is unconfirmed.",
    },
    {
        "code": "sensitive_data_region_unknown",
        "rule": "Data is sensitive or highly sensitive, external services are allowed only for specific regions, and the region list is unknown.",
    },
    {
        "code": "sample_missing",
        "rule": "No sample is imported; document statistics stay at low-confidence manual ranges.",
    },
)


__all__ = [
    "CONFIRMATION_CODES",
    "DEVICE_GROUP_STRUCT_REF",
    "ENVELOPE_REF",
    "GROUP_REF_PREFIX",
    "HARD_CONFLICT_CODES",
    "MAX_ANSWER_CHARS",
    "MAX_COUNT",
    "MAX_CPU_CORES",
    "MAX_GB",
    "MAX_GPU_COUNT",
    "MAX_GPU_MEMORY_GB",
    "MAX_MONEY",
    "MAX_QUESTIONS_PER_DAY",
    "MAX_SECONDS",
    "MAX_SERVER_COUNT",
    "MAX_SOCKETS",
    "MAX_TB",
    "MAX_USERS",
    "MAX_YEARS",
    "PRESETS",
    "STEP_TITLES",
    "WARNING_CODES",
    "allowed_range",
    "preset_bounds",
    "preset_ui",
    "ui",
]
