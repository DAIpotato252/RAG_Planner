"""CompanyProfile input contract (appendix A.2-A.8), Pydantic v2.

Source of truth
---------------
The runtime models below are the only definition of the input contract.
``export_company_profile_schema`` derives ``contracts/company_profile.schema.json``
from them; every field carries ``x-ui`` metadata built by
:mod:`app.schemas.field_specs` (step, control, requiredness/conditions, unit,
allowed range, presets, custom support, unknown handling, appendix reference).
The ``x-field-coverage`` section of the exported schema is derived from the
same ``x-ui`` metadata and covers every appendix-A table row.

Semantics worth knowing
-----------------------
* TriState fields accept only a JSON boolean or the exact string ``"unknown"``.
  They are required (never defaulted) for every safety/permission/egress field.
* Non-tristate inputs express unknown-ness explicitly: ranges/quantities and
  preference rankings carry ``value_status`` (``known`` requires data,
  ``unknown`` requires null values), enums list ``unknown`` where appendix A
  offers "不确定", optional enums without such an option are omitted/null and
  are never defaulted to a value.
* Conditional fields are required only while their condition holds and must be
  absent/empty otherwise; the conditions live in the ``x-ui`` metadata and in
  the model validators.
* Server groups represent ``count`` identical machines; CPU, memory, GPU and
  storage fields inside a group are per machine.
* ``assess_company_profile`` performs cross-field semantic checks (hard
  conflicts, confirmations, unknown fields, warnings) after Pydantic structural
  validation; structural errors never reach the assessment.
"""

from __future__ import annotations

import ipaddress
import re
from collections import OrderedDict
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal

from pydantic import AfterValidator, Field, StringConstraints, field_validator, model_validator

from app.schemas.common import (
    CONTRACT_SCHEMA_VERSION,
    Confidence,
    CurrencyCode,
    CurrencySpec,
    FieldPath,
    FiniteNumber,
    InputAssessment,
    Issue,
    MoneyRange,
    NormalizedRange,
    Quantity,
    SourceVersions,
    StrictBool,
    StrictInt,
    StrictModel,
    TraceId,
    TriState,
    UtcDatetime,
    ValueStatus,
    ensure_unique,
    non_blank_text,
    stripped_text,
)
from app.schemas.field_specs import (
    DEVICE_GROUP_STRUCT_REF,
    ENVELOPE_REF,
    GROUP_REF_PREFIX,
    MAX_ANSWER_CHARS,
    MAX_COUNT,
    MAX_CPU_CORES,
    MAX_GB,
    MAX_GPU_COUNT,
    MAX_GPU_MEMORY_GB,
    MAX_MONEY,
    MAX_QUESTIONS_PER_DAY,
    MAX_SECONDS,
    MAX_SERVER_COUNT,
    MAX_SOCKETS,
    MAX_TB,
    MAX_USERS,
    MAX_YEARS,
    allowed_range,
    preset_bounds,
    preset_ui,
    ui,
)

__all__ = [
    "AcceptableComplexity",
    "AcceptableErrorRisk",
    "AcceptableWaitTimeRange",
    "AclGranularity",
    "AnalysisLimits",
    "AnalysisResultConfirmation",
    "AnalysisResultSummary",
    "AnswerLength",
    "AnswerLengthRange",
    "BudgetPreferences",
    "BusinessSystemType",
    "CloudPlatformInfo",
    "CompanyProfile",
    "CpuCoreCountBasis",
    "CpuSpec",
    "CurrencyCode",
    "DailyActiveUsersRange",
    "DataSensitivity",
    "Deployment",
    "DeploymentMode",
    "DevicePath",
    "DeviceUtilization",
    "Documents",
    "DocumentSizeRange",
    "ExistingRagSystem",
    "ExplicitRequirement",
    "ExternalServicePermission",
    "ExternalServiceRegion",
    "FileCountRange",
    "FileFormat",
    "GigabyteQuantity",
    "GpuCardGroup",
    "GpuConfig",
    "GpuMode",
    "HardwareSelection",
    "Industry",
    "Language",
    "LatencyMetric",
    "LaunchGoal",
    "MemoryTotalRange",
    "MonthlyBudgetRange",
    "NetworkCondition",
    "OneTimeBudgetRange",
    "OpsCapability",
    "OpsStaff",
    "PageCountRange",
    "PeakWindow",
    "PersonalDataInvolvement",
    "PreferenceDimension",
    "PreferenceRanking",
    "Project",
    "QueryType",
    "RequestConcentration",
    "RetentionPeriod",
    "RetentionYearsRange",
    "Sample",
    "SampleProvided",
    "SampleRepresentativeness",
    "SampleSelectionMethod",
    "SampleSource",
    "SampleSourceMode",
    "ScaleBasis",
    "Security",
    "ServerGroup",
    "ServerType",
    "ShareRatioRange",
    "StorageCapacityRange",
    "StorageGroup",
    "StorageType",
    "TimeWindow",
    "UpdateFrequency",
    "UpdateScaleRange",
    "UsagePeriodPattern",
    "UsageScenario",
    "UserGroup",
    "UtilizationRatioRange",
    "Workload",
    "WorkingDays",
    "assess_company_profile",
    "build_field_coverage",
    "export_company_profile_schema",
]

# ===========================================================================
# Enumerations (string values are the canonical JSON values)
# ===========================================================================


class Industry(str, Enum):
    MANUFACTURING = "manufacturing"
    ENERGY = "energy"
    FINANCE = "finance"
    RETAIL = "retail"
    HEALTHCARE = "healthcare"
    GOVERNMENT = "government"
    EDUCATION = "education"
    INTERNET_SOFTWARE = "internet_software"
    PROFESSIONAL_SERVICES = "professional_services"
    OTHER = "other"


class UsageScenario(str, Enum):
    INTERNAL_KNOWLEDGE_QA = "internal_knowledge_qa"
    POLICY_PROCESS_LOOKUP = "policy_process_lookup"
    CUSTOMER_SERVICE_ASSIST = "customer_service_assist"
    R_AND_D_KNOWLEDGE_BASE = "r_and_d_knowledge_base"
    CONTRACT_TENDER_SEARCH = "contract_tender_search"
    REPORT_GENERATION = "report_generation"
    OTHER = "other"


class QueryType(str, Enum):
    STATIC_DOC_QA = "static_doc_qa"
    REALTIME_BUSINESS_QUERY = "realtime_business_query"
    HIGH_RISK_DECISION_SUPPORT = "high_risk_decision_support"
    CROSS_SYSTEM_OPERATION = "cross_system_operation"
    CONTENT_SUMMARY_GENERATION = "content_summary_generation"


class UserGroup(str, Enum):
    EMPLOYEES = "employees"
    CUSTOMER_SERVICE = "customer_service"
    R_AND_D = "r_and_d"
    MANAGEMENT = "management"
    EXTERNAL_CUSTOMERS = "external_customers"
    PARTNERS = "partners"


class LaunchGoal(str, Enum):
    EVALUATION_ONLY = "evaluation_only"
    POC_2_4_WEEKS = "poc_2_4_weeks"
    PILOT_1_3_MONTHS = "pilot_1_3_months"
    EXISTING_SYSTEM_MODERNIZATION = "existing_system_modernization"


class ExistingRagSystem(str, Enum):
    NONE = "none"
    KEYWORD_SEARCH = "keyword_search"
    VECTOR_SEARCH = "vector_search"
    FULL_RAG = "full_rag"
    UNKNOWN = "unknown"


class ScaleBasis(str, Enum):
    TOTAL_SIZE = "total_size"
    FILE_COUNT = "file_count"
    PAGE_COUNT = "page_count"
    UNKNOWN = "unknown"


class FileFormat(str, Enum):
    PDF = "pdf"
    WORD = "word"
    PPT = "ppt"
    EXCEL = "excel"
    TXT_MARKDOWN = "txt_markdown"
    HTML = "html"
    IMAGE_SCAN = "image_scan"
    EMAIL = "email"
    OTHER = "other"
    UNKNOWN = "unknown"


class Language(str, Enum):
    CHINESE = "chinese"
    ENGLISH = "english"
    CHINESE_ENGLISH_MIXED = "chinese_english_mixed"
    OTHER = "other"
    UNKNOWN = "unknown"


class UpdateFrequency(str, Enum):
    STATIC = "static"
    MONTHLY = "monthly"
    WEEKLY = "weekly"
    DAILY = "daily"
    HOURLY = "hourly"
    NEAR_REALTIME = "near_realtime"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class RetentionPeriod(str, Enum):
    LONG_TERM = "long_term"
    ONE_TO_THREE_YEARS = "one_to_three_years"
    THREE_TO_TEN_YEARS = "three_to_ten_years"
    CUSTOM = "custom"
    UNKNOWN = "unknown"


class WorkingDays(str, Enum):
    WORKDAYS = "workdays"
    EVERY_DAY = "every_day"
    CUSTOM_CALENDAR = "custom_calendar"


class UsagePeriodPattern(str, Enum):
    FIXED_WORK_HOURS = "fixed_work_hours"
    UNIFORM_ALL_DAY = "uniform_all_day"
    CLEAR_PEAK = "clear_peak"
    IRREGULAR_UNKNOWN = "irregular_unknown"


class RequestConcentration(str, Enum):
    UNIFORM = "uniform"
    MODERATE = "moderate"
    HIGH = "high"
    UNKNOWN = "unknown"


class LatencyMetric(str, Enum):
    FIRST_TOKEN = "first_token"
    FULL_RESPONSE = "full_response"
    UNKNOWN = "unknown"


class AnswerLength(str, Enum):
    SHORT = "short"
    STANDARD = "standard"
    DETAILED = "detailed"
    CUSTOM = "custom"
    UNKNOWN = "unknown"


class DataSensitivity(str, Enum):
    PUBLIC = "public"
    INTERNAL = "internal"
    SENSITIVE = "sensitive"
    HIGHLY_SENSITIVE = "highly_sensitive"
    UNKNOWN = "unknown"


class ExternalServicePermission(str, Enum):
    ALLOWED_SPECIFIC = "allowed_specific"
    NOT_ALLOWED = "not_allowed"
    UNKNOWN = "unknown"


class ExternalServiceRegion(str, Enum):
    DOMESTIC_ONLY = "domestic_only"
    SPECIFIED_COUNTRIES = "specified_countries"
    ENTERPRISE_APPROVED_REGIONS = "enterprise_approved_regions"
    UNRESTRICTED = "unrestricted"
    UNKNOWN = "unknown"


class ExplicitRequirement(str, Enum):
    MLPS_INTERNAL_POLICY = "mlps_internal_policy"
    FINANCIAL = "financial_requirements"
    MEDICAL = "medical_data_requirements"
    PERSONAL_INFO = "personal_information_protection"
    TRADE_SECRET = "trade_secret"
    OTHER = "other"
    UNKNOWN = "unknown"


class PersonalDataInvolvement(str, Enum):
    NOT_INVOLVED = "not_involved"
    MAYBE_INVOLVED = "maybe_involved"
    DEFINITELY_INVOLVED = "definitely_involved"
    UNKNOWN = "unknown"


class AclGranularity(str, Enum):
    NONE = "none"
    DEPARTMENT = "department"
    ROLE = "role"
    DOCUMENT_OR_INDIVIDUAL = "document_or_individual"
    UNKNOWN = "unknown"


class AcceptableErrorRisk(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


class BusinessSystemType(str, Enum):
    ERP = "erp"
    CRM = "crm"
    TICKETING = "ticketing"
    ORDER = "order"
    INVENTORY = "inventory"
    DATABASE = "database"
    OTHER = "other"


class DeploymentMode(str, Enum):
    ENTERPRISE_LOCAL = "enterprise_local"
    PRIVATE_CLOUD = "private_cloud"
    PUBLIC_CLOUD = "public_cloud"
    PUBLIC_MODEL_API = "public_model_api"
    HYBRID = "hybrid"
    UNKNOWN = "unknown"


class DevicePath(str, Enum):
    EXISTING = "existing"
    PURCHASE_BY_BUDGET = "purchase_by_budget"
    UNKNOWN = "unknown"


class ServerType(str, Enum):
    GENERAL_X86 = "general_x86"
    ARM = "arm"
    WORKSTATION = "workstation"
    CLOUD_HOST = "cloud_host"
    OTHER = "other"


class HardwareSelection(str, Enum):
    CATALOG = "catalog"
    CUSTOM = "custom"


class CpuCoreCountBasis(str, Enum):
    PER_SOCKET = "per_socket"
    TOTAL = "total"


class GpuMode(str, Enum):
    NONE = "none"
    CATALOG = "catalog"
    CUSTOM = "custom"


class StorageType(str, Enum):
    LOCAL_SSD = "local_ssd"
    NVME = "nvme"
    HDD = "hdd"
    NAS_SAN = "nas_san"
    OBJECT_STORAGE = "object_storage"
    CLOUD_DRIVE = "cloud_drive"
    OTHER = "other"


class NetworkCondition(str, Enum):
    INTRANET_ONLY = "intranet_only"
    ENTERPRISE_PROXY = "enterprise_proxy"
    INTERNET_ACCESS = "internet_access"
    UNKNOWN = "unknown"


class DeviceUtilization(str, Enum):
    DEDICATED = "dedicated"
    SHARED_AMPLE = "shared_ample"
    SHARED_TIGHT = "shared_tight"
    CUSTOM = "custom"
    UNKNOWN = "unknown"


class OpsStaff(str, Enum):
    NONE_DEDICATED = "none_dedicated"
    PART_TIME = "part_time"
    ONE_TO_TWO = "one_to_two"
    THREE_OR_MORE = "three_or_more"
    UNKNOWN = "unknown"


class OpsCapability(str, Enum):
    LINUX = "linux"
    DOCKER_KUBERNETES = "docker_kubernetes"
    GPU = "gpu"
    DATABASE = "database"
    CLOUD_PLATFORM = "cloud_platform"
    MODEL_INFERENCE = "model_inference"
    NONE_OR_UNKNOWN = "none_or_unknown"


class PreferenceDimension(str, Enum):
    QUALITY = "quality"
    COST = "cost"
    LATENCY = "latency"
    OPS_SIMPLICITY = "ops_simplicity"


class AcceptableComplexity(str, Enum):
    AS_SIMPLE_AS_POSSIBLE = "as_simple_as_possible"
    MODERATE = "moderate"
    DISTRIBUTED_ACCEPTABLE = "distributed_acceptable"
    UNKNOWN = "unknown"


class SampleProvided(str, Enum):
    IMPORT_NOW = "import_now"
    IMPORT_LATER = "import_later"
    CANNOT_PROVIDE = "cannot_provide"


class SampleRepresentativeness(str, Enum):
    COVERS_MAIN_TYPES = "covers_main_types"
    PARTIAL_TYPES = "partial_types"
    TEMPORARY_SAMPLE = "temporary_sample"
    UNKNOWN = "unknown"


class SampleSelectionMethod(str, Enum):
    ENTERPRISE_SELECTED = "enterprise_selected"
    STRATIFIED_SAMPLING = "stratified_sampling"
    FULL_SMALL_DIRECTORY = "full_small_directory"


class SampleSourceMode(str, Enum):
    FILES = "files"
    DIRECTORY = "directory"


# ===========================================================================
# Shared type helpers
# ===========================================================================
Text20 = non_blank_text(20)
Text60 = non_blank_text(60)
Text100 = non_blank_text(100)
Text120 = non_blank_text(120)
Text200 = non_blank_text(200)
Text300 = non_blank_text(300)
Text500 = non_blank_text(500)

HardwareId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
TimeOfDay = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


def _unique_enum_list(enum_cls: Any, *, min_length: int = 1, max_length: int = 32):
    return Annotated[
        list[enum_cls],
        Field(min_length=min_length, max_length=max_length),
        AfterValidator(ensure_unique),
    ]


def _unique_text_list(max_length: int, *, min_items: int = 1, max_items: int = 20):
    return Annotated[
        list[non_blank_text(max_length)],
        Field(min_length=min_items, max_length=max_items),
        AfterValidator(ensure_unique),
    ]


def _contains(values: list[Any] | None, member: Any) -> bool:
    return bool(values) and any(item == member for item in values)


_SECRET_LIKE_RE = re.compile(
    r"(?i)(api[_ -]?key|secret|passwd|password|token|sk-[A-Za-z0-9]{8,})"
)
_FQDN_RE = re.compile(
    r"^(?=.{1,253}$)([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$"
)
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _reject_secret_like(value: str, label: str) -> None:
    if _SECRET_LIKE_RE.search(value):
        raise ValueError(f"{label} must not contain credentials, tokens or secret-like text")


def _to_minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _format_minutes(total: int) -> str:
    total = total % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}"


# ===========================================================================
# Normalised range / quantity models used by CompanyProfile fields
# ===========================================================================
class DocumentSizeRange(NormalizedRange):
    """Document total size in GB (presets converted from TB: 1 TB = 1024 GB)."""

    unit: Literal["GB"]
    lower: FiniteNumber | None = None
    upper: FiniteNumber | None = None
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("document_total_size")
    MAX_VALUE: ClassVar[float | None] = float(MAX_GB)
    ALLOW_ZERO: ClassVar[bool] = False


class FileCountRange(NormalizedRange):
    """Document file count range with integer bounds."""

    unit: Literal["files"]
    lower: StrictInt | None = None
    upper: StrictInt | None = None
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("file_count")
    MAX_VALUE: ClassVar[float | None] = float(MAX_COUNT)
    ALLOW_ZERO: ClassVar[bool] = True


class PageCountRange(NormalizedRange):
    """Document page count range with integer bounds."""

    unit: Literal["pages"]
    lower: StrictInt | None = None
    upper: StrictInt | None = None
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("page_count")
    MAX_VALUE: ClassVar[float | None] = float(MAX_COUNT)
    ALLOW_ZERO: ClassVar[bool] = True


class ShareRatioRange(NormalizedRange):
    """Percentage share range (scanned pages / complex layout), 0-100 percent."""

    unit: Literal["percent"]
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("share_ratio")
    MAX_VALUE: ClassVar[float | None] = 100.0
    ALLOW_ZERO: ClassVar[bool] = True


class UpdateScaleRange(NormalizedRange):
    """Share of the whole corpus replaced per update, 0-100 percent."""

    unit: Literal["percent"]
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("update_scale")
    MAX_VALUE: ClassVar[float | None] = 100.0
    ALLOW_ZERO: ClassVar[bool] = True


class DailyActiveUsersRange(NormalizedRange):
    """Daily active user count range (integer)."""

    unit: Literal["people"]
    lower: StrictInt | None = None
    upper: StrictInt | None = None
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("daily_active_users")
    MAX_VALUE: ClassVar[float | None] = float(MAX_USERS)
    ALLOW_ZERO: ClassVar[bool] = True


class QuestionsPerDayRange(NormalizedRange):
    """Questions per user per day range (integer)."""

    unit: Literal["questions_per_person_per_day"]
    lower: StrictInt | None = None
    upper: StrictInt | None = None
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("questions_per_user_per_day")
    MAX_VALUE: ClassVar[float | None] = float(MAX_QUESTIONS_PER_DAY)
    ALLOW_ZERO: ClassVar[bool] = True


class AcceptableWaitTimeRange(NormalizedRange):
    """Acceptable P95 waiting time in seconds (positive)."""

    unit: Literal["seconds"]
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("acceptable_wait_time")
    MAX_VALUE: ClassVar[float | None] = float(MAX_SECONDS)
    ALLOW_ZERO: ClassVar[bool] = False


class AnswerLengthRange(NormalizedRange):
    """Custom expected answer length range in Chinese characters (positive integer)."""

    unit: Literal["characters"]
    lower: StrictInt | None = None
    upper: StrictInt | None = None
    MAX_VALUE: ClassVar[float | None] = float(MAX_ANSWER_CHARS)
    ALLOW_ZERO: ClassVar[bool] = False


class RetentionYearsRange(NormalizedRange):
    """Custom document retention period range in years (positive integer)."""

    unit: Literal["years"]
    lower: StrictInt | None = None
    upper: StrictInt | None = None
    MAX_VALUE: ClassVar[float | None] = float(MAX_YEARS)
    ALLOW_ZERO: ClassVar[bool] = False


class MemoryTotalRange(NormalizedRange):
    """Per-server total memory in GB (presets 1/2 TB = 1024/2048 GB)."""

    unit: Literal["GB"]
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("memory_total_gb")
    MAX_VALUE: ClassVar[float | None] = float(MAX_GB)
    ALLOW_ZERO: ClassVar[bool] = False


class StorageCapacityRange(NormalizedRange):
    """Per-server storage capacity in TB."""

    unit: Literal["TB"]
    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("storage_capacity_tb")
    MAX_VALUE: ClassVar[float | None] = float(MAX_TB)
    ALLOW_ZERO: ClassVar[bool] = False


class UtilizationRatioRange(NormalizedRange):
    """Custom "currently used share" ratio in percent (0-100, custom only)."""

    unit: Literal["percent"]
    MAX_VALUE: ClassVar[float | None] = 100.0
    ALLOW_ZERO: ClassVar[bool] = True


class OneTimeBudgetRange(MoneyRange):
    """One-time construction budget in major currency units (1 万 = 10 000)."""

    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("one_time_budget")


class MonthlyBudgetRange(MoneyRange):
    """Monthly operating budget in major currency units (1 万 = 10 000)."""

    PRESETS: ClassVar[dict[str, dict[str, Any]]] = preset_bounds("monthly_budget")


class GigabyteQuantity(Quantity):
    """Scalar GB quantity (available memory / available GPU memory)."""

    unit: Literal["GB"]
    MAX_VALUE: ClassVar[float | None] = float(MAX_GB * 10)
    ALLOW_ZERO: ClassVar[bool] = True


# ===========================================================================
# Project (step 1, A.2)
# ===========================================================================
class Project(StrictModel):
    project_name: stripped_text(100) = Field(
        json_schema_extra=ui(
            appendix_ref="A.2 项目名称",
            step=1,
            control="text",
            required=True,
            unknown_handling="not_allowed",
            notes="1-100 characters; leading/trailing whitespace is stripped.",
        )
    )
    organization_alias: Text100 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.2 企业/部门别名",
            step=1,
            control="text",
            required=False,
            unknown_handling="omit_null",
            notes="Optional alias; never written to public logs.",
        ),
    )
    industry: Industry = Field(
        json_schema_extra=ui(
            appendix_ref="A.2 所属行业",
            step=1,
            control="single_select",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
        )
    )
    industry_other: Text100 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.2 所属行业",
            step=1,
            control="text",
            required=False,
            required_when={"path": "project.industry", "equals": "other"},
            unknown_handling="not_allowed",
            notes="Required (non-blank) only when industry=other.",
        ),
    )
    main_scenarios: _unique_enum_list(UsageScenario, min_length=1, max_length=10) = Field(
        json_schema_extra={
            **ui(
                appendix_ref="A.2 主要使用场景",
                step=1,
                control="multi_select",
                required=True,
                supports_custom=True,
                unknown_handling="not_allowed",
            ),
            "uniqueItems": True,
        }
    )
    main_scenarios_other: Text200 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.2 主要使用场景",
            step=1,
            control="text",
            required=False,
            required_when={"path": "project.main_scenarios", "contains": "other"},
            unknown_handling="not_allowed",
            notes="Required only when main_scenarios contains other.",
        ),
    )
    query_types: _unique_enum_list(QueryType, min_length=1, max_length=5) = Field(
        json_schema_extra={
            **ui(
                appendix_ref="A.2 主要问题类型",
                step=1,
                control="multi_select",
                required=True,
                unknown_handling="not_allowed",
            ),
            "uniqueItems": True,
        }
    )
    user_groups: _unique_enum_list(UserGroup, min_length=1, max_length=6) | None = Field(
        default=None,
        json_schema_extra={
            **ui(
                appendix_ref="A.2 使用对象",
                step=1,
                control="multi_select",
                required=False,
                unknown_handling="omit_null",
            ),
            "uniqueItems": True,
        },
    )
    launch_goal: LaunchGoal | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.2 上线目标",
            step=1,
            control="single_select",
            required=False,
            unknown_handling="omit_null",
        ),
    )
    existing_rag_system: ExistingRagSystem | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.2 现有 RAG/搜索系统",
            step=1,
            control="single_select",
            required=False,
            required_when={
                "path": "project.launch_goal",
                "equals": "existing_system_modernization",
            },
            unknown_handling="explicit_unknown_option",
        ),
    )

    @model_validator(mode="after")
    def _check_other_and_conditions(self) -> "Project":
        if self.industry is Industry.OTHER:
            if self.industry_other is None:
                raise ValueError("industry_other is required when industry=other")
        elif self.industry_other is not None:
            raise ValueError("industry_other must be null unless industry=other")
        if _contains(self.main_scenarios, UsageScenario.OTHER):
            if self.main_scenarios_other is None:
                raise ValueError("main_scenarios_other is required when main_scenarios contains other")
        elif self.main_scenarios_other is not None:
            raise ValueError("main_scenarios_other must be null unless main_scenarios contains other")
        if self.launch_goal is LaunchGoal.EXISTING_SYSTEM_MODERNIZATION:
            if self.existing_rag_system is None:
                raise ValueError(
                    "existing_rag_system is required when launch_goal=existing_system_modernization"
                )
        elif self.existing_rag_system is not None:
            raise ValueError(
                "existing_rag_system must be null unless launch_goal=existing_system_modernization"
            )
        return self


# ===========================================================================
# Documents (step 2, A.3)
# ===========================================================================
class Documents(StrictModel):
    scale_basis: ScaleBasis = Field(
        json_schema_extra=ui(
            appendix_ref="A.3 文档总量表达方式",
            step=2,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    document_total_size: DocumentSizeRange | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.3 文档总容量",
            step=2,
            control="range",
            required=False,
            required_when={"path": "documents.scale_basis", "equals": "total_size"},
            unit="GB",
            range_spec=allowed_range(minimum=0, maximum=MAX_GB, integer=False, allow_zero=False),
            presets=preset_ui("document_total_size"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            notes="1 TB = 1024 GB; custom bounds must be > 0.",
        ),
    )
    file_count_range: FileCountRange | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.3 大致文件数量",
            step=2,
            control="range",
            required=False,
            required_when={"path": "documents.scale_basis", "equals": "file_count"},
            unit="files",
            range_spec=allowed_range(minimum=0, maximum=MAX_COUNT, integer=True, allow_zero=True),
            presets=preset_ui("file_count"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
        ),
    )
    page_count_range: PageCountRange | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.3 大致总页数",
            step=2,
            control="range",
            required=False,
            required_when={"path": "documents.scale_basis", "equals": "page_count"},
            unit="pages",
            range_spec=allowed_range(minimum=0, maximum=MAX_COUNT, integer=True, allow_zero=True),
            presets=preset_ui("page_count"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
        ),
    )
    file_formats: _unique_enum_list(FileFormat, min_length=1, max_length=10) = Field(
        json_schema_extra={
            **ui(
                appendix_ref="A.3 文件格式",
                step=2,
                control="multi_select",
                required=True,
                supports_custom=True,
                unknown_handling="explicit_unknown_option",
                notes="unknown must be the only item when selected.",
            ),
            "uniqueItems": True,
        }
    )
    file_formats_other: Text200 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.3 文件格式",
            step=2,
            control="text",
            required=False,
            required_when={"path": "documents.file_formats", "contains": "other"},
            unknown_handling="not_allowed",
            notes="Required only when file_formats contains other (e.g. extensions).",
        ),
    )
    languages: _unique_enum_list(Language, min_length=1, max_length=5) = Field(
        json_schema_extra={
            **ui(
                appendix_ref="A.3 主要语言",
                step=2,
                control="multi_select",
                required=True,
                supports_custom=True,
                unknown_handling="explicit_unknown_option",
                notes="unknown must be the only item when selected.",
            ),
            "uniqueItems": True,
        }
    )
    languages_other: Text200 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.3 主要语言",
            step=2,
            control="text",
            required=False,
            required_when={"path": "documents.languages", "contains": "other"},
            unknown_handling="not_allowed",
        ),
    )
    scan_ratio: ShareRatioRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.3 扫描件/图片占比",
            step=2,
            control="range",
            required=True,
            unit="percent",
            range_spec=allowed_range(minimum=0, maximum=100, integer=False, allow_zero=True),
            presets=preset_ui("share_ratio"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            notes="Use value_status=unknown when the company cannot estimate it.",
        )
    )
    table_ratio: ShareRatioRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.3 表格/复杂版面占比",
            step=2,
            control="range",
            required=True,
            unit="percent",
            range_spec=allowed_range(minimum=0, maximum=100, integer=False, allow_zero=True),
            presets=preset_ui("share_ratio"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
        )
    )
    update_frequency: UpdateFrequency = Field(
        json_schema_extra=ui(
            appendix_ref="A.3 更新频率",
            step=2,
            control="single_select",
            required=True,
            supports_custom=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    update_frequency_details: _unique_text_list(120, min_items=1, max_items=20) | None = Field(
        default=None,
        json_schema_extra={
            **ui(
                appendix_ref="A.3 更新频率",
                step=2,
                control="multi_select",
                required=False,
                show_when={"path": "documents.update_frequency", "equals": "mixed"},
                supports_custom=True,
                unknown_handling="omit_null",
                notes="Allowed only when update_frequency=mixed; per-directory update notes.",
            ),
            "uniqueItems": True,
        },
    )
    update_scale: UpdateScaleRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.3 每次更新规模",
            step=2,
            control="range",
            required=True,
            unit="percent",
            range_spec=allowed_range(minimum=0, maximum=100, integer=False, allow_zero=True),
            presets=preset_ui("update_scale"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            notes="Share of the whole corpus replaced per update.",
        )
    )
    retention_period: RetentionPeriod = Field(
        json_schema_extra=ui(
            appendix_ref="A.3 文档保留周期",
            step=2,
            control="single_select",
            required=True,
            supports_custom=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    retention_custom_years: RetentionYearsRange | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.3 文档保留周期",
            step=2,
            control="range",
            required=False,
            required_when={"path": "documents.retention_period", "equals": "custom"},
            unit="years",
            range_spec=allowed_range(minimum=1, maximum=MAX_YEARS, integer=True, allow_zero=False),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            notes="Required and known only when retention_period=custom.",
        ),
    )

    @model_validator(mode="after")
    def _check_conditions(self) -> "Documents":
        basis = self.scale_basis
        if basis is ScaleBasis.TOTAL_SIZE:
            if self.document_total_size is None or self.document_total_size.value_status is ValueStatus.UNKNOWN:
                raise ValueError(
                    "document_total_size must be present and known when scale_basis=total_size"
                )
        elif basis is ScaleBasis.FILE_COUNT:
            if self.file_count_range is None or self.file_count_range.value_status is ValueStatus.UNKNOWN:
                raise ValueError("file_count_range must be present and known when scale_basis=file_count")
        elif basis is ScaleBasis.PAGE_COUNT:
            if self.page_count_range is None or self.page_count_range.value_status is ValueStatus.UNKNOWN:
                raise ValueError("page_count_range must be present and known when scale_basis=page_count")
        elif basis is ScaleBasis.UNKNOWN:
            if any(
                item is not None
                for item in (self.document_total_size, self.file_count_range, self.page_count_range)
            ):
                raise ValueError(
                    "document size/count ranges must be null when scale_basis=unknown"
                )

        for values, other_text, label in (
            (self.file_formats, self.file_formats_other, "file_formats"),
            (self.languages, self.languages_other, "languages"),
        ):
            if _contains(values, "unknown") and len(values) > 1:
                raise ValueError(f"{label}: unknown must be the only selected item")
            if _contains(values, "other"):
                if other_text is None:
                    raise ValueError(f"{label}_other is required when {label} contains other")
            elif other_text is not None:
                raise ValueError(f"{label}_other must be null unless {label} contains other")

        if self.update_frequency is UpdateFrequency.MIXED:
            if self.update_frequency_details is not None and len(self.update_frequency_details) == 0:
                raise ValueError("update_frequency_details must not be an empty list when provided")
        elif self.update_frequency_details:
            raise ValueError("update_frequency_details is only allowed when update_frequency=mixed")

        if self.retention_period is RetentionPeriod.CUSTOM:
            if self.retention_custom_years is None or (
                self.retention_custom_years.value_status is ValueStatus.UNKNOWN
            ):
                raise ValueError(
                    "retention_custom_years must be present and known when retention_period=custom"
                )
        elif self.retention_custom_years is not None:
            raise ValueError(
                "retention_custom_years must be null unless retention_period=custom"
            )
        return self


# ===========================================================================
# Workload (step 3, A.4)
# ===========================================================================
class TimeWindow(StrictModel):
    start: TimeOfDay = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 主要使用时段",
            step=3,
            control="time_window",
            required=True,
            unknown_handling="not_allowed",
            notes="HH:MM (24h). end earlier than start means the window crosses midnight.",
        )
    )
    end: TimeOfDay = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 主要使用时段",
            step=3,
            control="time_window",
            required=True,
            unknown_handling="not_allowed",
        )
    )

    @model_validator(mode="after")
    def _check_non_empty(self) -> "TimeWindow":
        if self.start == self.end:
            raise ValueError("time window start and end must differ")
        return self


class PeakWindow(StrictModel):
    start: TimeOfDay = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 高峰时段",
            step=3,
            control="time_window",
            required=True,
            unknown_handling="not_allowed",
        )
    )
    end: TimeOfDay = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 高峰时段",
            step=3,
            control="time_window",
            required=True,
            unknown_handling="not_allowed",
            notes="Computed from start + duration_hours when duration_hours is supplied.",
        )
    )
    duration_hours: Literal[1, 2, 4, 8] | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.4 高峰时段",
            step=3,
            control="single_select",
            required=False,
            unknown_handling="omit_null",
            notes="Optional 1/2/4/8-hour peak window; must agree with start/end when both given.",
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_window(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        start = raw.get("start")
        end = raw.get("end")
        duration = raw.get("duration_hours")
        if isinstance(start, str) and _TIME_RE.fullmatch(start):
            start_min = _to_minutes(start)
            if end is not None:
                if not isinstance(end, str) or not _TIME_RE.fullmatch(end):
                    return raw
                end_min = _to_minutes(end)
                diff = (end_min - start_min) % (24 * 60)
                if diff == 0:
                    raise ValueError("peak window must have a positive duration")
                if duration is not None:
                    if isinstance(duration, bool) or not isinstance(duration, int):
                        return raw
                    if diff != duration * 60:
                        raise ValueError("duration_hours does not match start/end")
                else:
                    raw["duration_hours"] = diff // 60 if diff in (60, 120, 240, 480) else None
                return raw
            if duration is None:
                raise ValueError("peak_hours requires end or duration_hours")
            if isinstance(duration, bool) or not isinstance(duration, int) or duration not in (1, 2, 4, 8):
                return raw
            raw["end"] = _format_minutes(start_min + duration * 60)
            return raw
        return raw


class Workload(StrictModel):
    daily_active_users: DailyActiveUsersRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 每日活跃使用人数",
            step=3,
            control="range",
            required=True,
            unit="people",
            range_spec=allowed_range(minimum=0, maximum=MAX_USERS, integer=True, allow_zero=True),
            presets=preset_ui("daily_active_users"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
        )
    )
    questions_per_user_per_day: QuestionsPerDayRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 每人每天提问次数",
            step=3,
            control="range",
            required=True,
            unit="questions_per_person_per_day",
            range_spec=allowed_range(
                minimum=0, maximum=MAX_QUESTIONS_PER_DAY, integer=True, allow_zero=True
            ),
            presets=preset_ui("questions_per_user_per_day"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
        )
    )
    working_days: WorkingDays | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.4 工作日/自然日",
            step=3,
            control="single_select",
            required=False,
            supports_custom=True,
            unknown_handling="omit_null",
        ),
    )
    working_days_custom: Text200 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.4 工作日/自然日",
            step=3,
            control="text",
            required=False,
            required_when={"path": "workload.working_days", "equals": "custom_calendar"},
            show_when={"path": "workload.working_days", "equals": "custom_calendar"},
            unknown_handling="not_allowed",
        ),
    )
    main_usage_periods: UsagePeriodPattern = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 主要使用时段",
            step=3,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    fixed_periods: Annotated[list[TimeWindow], Field(min_length=1, max_length=24)] | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.4 主要使用时段",
            step=3,
            control="time_interval_list",
            required=False,
            required_when={"path": "workload.main_usage_periods", "equals": "fixed_work_hours"},
            unknown_handling="omit_null",
            notes="Multiple windows allowed; a window may cross midnight.",
        ),
    )
    peak_hours: PeakWindow | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.4 高峰时段",
            step=3,
            control="time_window",
            required=False,
            required_when={"path": "workload.main_usage_periods", "equals": "clear_peak"},
            unknown_handling="not_allowed",
        ),
    )
    request_concentration: RequestConcentration = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 请求集中程度",
            step=3,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    acceptable_wait_time: AcceptableWaitTimeRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 可接受等待时间",
            step=3,
            control="range",
            required=True,
            unit="seconds",
            range_spec=allowed_range(minimum=0, maximum=MAX_SECONDS, integer=False, allow_zero=False),
            presets=preset_ui("acceptable_wait_time"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            notes="Design target P95; pair with latency_metric.",
        )
    )
    latency_metric: LatencyMetric = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 时延口径",
            step=3,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    answer_length: AnswerLength = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 单次期望回答长度",
            step=3,
            control="single_select",
            required=True,
            supports_custom=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    custom_answer_length_chars: AnswerLengthRange | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.4 单次期望回答长度",
            step=3,
            control="range",
            required=False,
            required_when={"path": "workload.answer_length", "equals": "custom"},
            unit="characters",
            range_spec=allowed_range(
                minimum=1, maximum=MAX_ANSWER_CHARS, integer=True, allow_zero=False
            ),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            notes="Required and known only when answer_length=custom.",
        ),
    )
    has_access_logs: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.4 是否已有访问日志",
            step=3,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
            notes="true / false / \"unknown\"; \"unknown\" is never treated as false or true.",
        )
    )

    @model_validator(mode="after")
    def _check_conditions(self) -> "Workload":
        if self.working_days is WorkingDays.CUSTOM_CALENDAR:
            if self.working_days_custom is None:
                raise ValueError("working_days_custom is required when working_days=custom_calendar")
        elif self.working_days_custom is not None:
            raise ValueError("working_days_custom must be null unless working_days=custom_calendar")
        if self.main_usage_periods is UsagePeriodPattern.FIXED_WORK_HOURS:
            if not self.fixed_periods:
                raise ValueError(
                    "fixed_periods must contain at least one window when main_usage_periods=fixed_work_hours"
                )
        elif self.fixed_periods:
            raise ValueError(
                "fixed_periods is only allowed when main_usage_periods=fixed_work_hours"
            )
        if self.main_usage_periods is UsagePeriodPattern.CLEAR_PEAK:
            if self.peak_hours is None:
                raise ValueError("peak_hours is required when main_usage_periods=clear_peak")
        elif self.peak_hours is not None:
            raise ValueError("peak_hours is only allowed when main_usage_periods=clear_peak")
        if self.answer_length is AnswerLength.CUSTOM:
            if self.custom_answer_length_chars is None or (
                self.custom_answer_length_chars.value_status is ValueStatus.UNKNOWN
            ):
                raise ValueError(
                    "custom_answer_length_chars must be present and known when answer_length=custom"
                )
        elif self.custom_answer_length_chars is not None:
            raise ValueError(
                "custom_answer_length_chars must be null unless answer_length=custom"
            )
        return self


# ===========================================================================
# Security (step 4, A.5)
# ===========================================================================
class Security(StrictModel):
    data_sensitivity: DataSensitivity = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 数据敏感等级",
            step=4,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    raw_documents_egress_allowed: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 原始文档允许离开内网",
            step=4,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
        )
    )
    retrieval_chunks_egress_allowed: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 检索片段允许离开内网",
            step=4,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
        )
    )
    user_query_egress_allowed: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 用户问题/提示词允许离开内网",
            step=4,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
        )
    )
    model_output_egress_allowed: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 模型输出允许离开内网",
            step=4,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
        )
    )
    external_service_permission: ExternalServicePermission = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 是否允许外部服务",
            step=4,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    external_service_regions: _unique_enum_list(ExternalServiceRegion, min_length=1, max_length=5) | None = Field(
        default=None,
        json_schema_extra={
            **ui(
                appendix_ref="A.5 允许的外部服务区域",
                step=4,
                control="multi_select",
                required=False,
                required_when={
                    "path": "security.external_service_permission",
                    "equals": "allowed_specific",
                },
                supports_custom=True,
                unknown_handling="explicit_unknown_option",
                notes="Required only when external_service_permission=allowed_specific; "
                "unrestricted/unknown must each be the only selected item.",
            ),
            "uniqueItems": True,
        },
    )
    external_service_regions_details: Text300 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.5 允许的外部服务区域",
            step=4,
            control="text",
            required=False,
            required_when={
                "path": "security.external_service_regions",
                "contains_any": ["specified_countries", "enterprise_approved_regions"],
            },
            unknown_handling="not_allowed",
        ),
    )
    explicit_requirements: _unique_enum_list(ExplicitRequirement, min_length=1, max_length=7) = Field(
        json_schema_extra={
            **ui(
                appendix_ref="A.5 明确行业/内部要求",
                step=4,
                control="multi_select",
                required=True,
                supports_custom=True,
                unknown_handling="explicit_unknown_option",
                notes="unknown must be the only item; other requires explicit_requirements_other.",
            ),
            "uniqueItems": True,
        }
    )
    explicit_requirements_other: Text200 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.5 明确行业/内部要求",
            step=4,
            control="text",
            required=False,
            required_when={"path": "security.explicit_requirements", "contains": "other"},
            unknown_handling="not_allowed",
        ),
    )
    personal_data_involved: PersonalDataInvolvement = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 个人信息处理情况",
            step=4,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    acl_granularity: AclGranularity = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 权限粒度",
            step=4,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    must_acl_prefilter: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 必须检索前权限过滤",
            step=4,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
        )
    )
    must_provide_citation: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 必须提供来源引用",
            step=4,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
        )
    )
    must_retain_audit: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 必须保留审计记录",
            step=4,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
        )
    )
    must_human_review: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 必须人工复核后使用",
            step=4,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
        )
    )
    acceptable_error_risk: AcceptableErrorRisk = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 可接受错误回答风险",
            step=4,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    needs_realtime_business_systems: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.5 需要连接实时业务系统",
            step=4,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
        )
    )
    business_system_types: _unique_enum_list(BusinessSystemType, min_length=1, max_length=7) | None = Field(
        default=None,
        json_schema_extra={
            **ui(
                appendix_ref="A.5 业务系统类型",
                step=4,
                control="multi_select",
                required=False,
                required_when={
                    "path": "security.needs_realtime_business_systems",
                    "equals": True,
                },
                supports_custom=True,
                unknown_handling="omit_null",
                notes="Required only when needs_realtime_business_systems=true; other requires other text.",
            ),
            "uniqueItems": True,
        },
    )
    business_system_types_other: Text200 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.5 业务系统类型",
            step=4,
            control="text",
            required=False,
            required_when={"path": "security.business_system_types", "contains": "other"},
            unknown_handling="not_allowed",
        ),
    )

    @model_validator(mode="after")
    def _check_conditions(self) -> "Security":
        if self.external_service_permission is ExternalServicePermission.ALLOWED_SPECIFIC:
            if not self.external_service_regions:
                raise ValueError(
                    "external_service_regions is required when external_service_permission=allowed_specific"
                )
            regions = self.external_service_regions
            if _contains(regions, ExternalServiceRegion.UNKNOWN) and len(regions) > 1:
                raise ValueError("external_service_regions: unknown must be the only selected item")
            if _contains(regions, ExternalServiceRegion.UNRESTRICTED) and len(regions) > 1:
                raise ValueError(
                    "external_service_regions: unrestricted must be the only selected item"
                )
            needs_details = _contains(regions, ExternalServiceRegion.SPECIFIED_COUNTRIES) or _contains(
                regions, ExternalServiceRegion.ENTERPRISE_APPROVED_REGIONS
            )
            if needs_details:
                if self.external_service_regions_details is None:
                    raise ValueError(
                        "external_service_regions_details is required when specified_countries or "
                        "enterprise_approved_regions is selected"
                    )
            elif self.external_service_regions_details is not None:
                raise ValueError(
                    "external_service_regions_details is only allowed with specified_countries or "
                    "enterprise_approved_regions"
                )
        else:
            if self.external_service_regions is not None:
                raise ValueError(
                    "external_service_regions must be null unless external_service_permission=allowed_specific"
                )
            if self.external_service_regions_details is not None:
                raise ValueError(
                    "external_service_regions_details must be null unless external_service_permission=allowed_specific"
                )

        if _contains(self.explicit_requirements, ExplicitRequirement.UNKNOWN) and len(
            self.explicit_requirements
        ) > 1:
            raise ValueError("explicit_requirements: unknown must be the only selected item")
        if _contains(self.explicit_requirements, ExplicitRequirement.OTHER):
            if self.explicit_requirements_other is None:
                raise ValueError(
                    "explicit_requirements_other is required when explicit_requirements contains other"
                )
        elif self.explicit_requirements_other is not None:
            raise ValueError(
                "explicit_requirements_other must be null unless explicit_requirements contains other"
            )

        if self.needs_realtime_business_systems is True:
            if not self.business_system_types:
                raise ValueError(
                    "business_system_types is required when needs_realtime_business_systems=true"
                )
            if _contains(self.business_system_types, BusinessSystemType.OTHER):
                if self.business_system_types_other is None:
                    raise ValueError(
                        "business_system_types_other is required when business_system_types contains other"
                    )
            elif self.business_system_types_other is not None:
                raise ValueError(
                    "business_system_types_other must be null unless business_system_types contains other"
                )
        else:
            if self.business_system_types is not None:
                raise ValueError(
                    "business_system_types must be null unless needs_realtime_business_systems=true"
                )
            if self.business_system_types_other is not None:
                raise ValueError(
                    "business_system_types_other must be null unless business_system_types contains other"
                )
        return self


# ===========================================================================
# Deployment and devices (step 5, A.6)
# ===========================================================================
class CpuSpec(StrictModel):
    source: HardwareSelection = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 CPU 型号",
            step=5,
            control="single_select",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
            notes="catalog = pick a hardware catalog model; custom = brand/model/sockets.",
        )
    )
    catalog_id: HardwareId | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 CPU 型号",
            step=5,
            control="catalog_picker",
            required=False,
            required_when={"path": "deployment.servers[].cpu.source", "equals": "catalog"},
            unknown_handling="not_allowed",
        ),
    )
    brand: Text60 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 CPU 型号",
            step=5,
            control="text",
            required=False,
            required_when={"path": "deployment.servers[].cpu.source", "equals": "custom"},
            supports_custom=True,
            unknown_handling="not_allowed",
        ),
    )
    model: Text100 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 CPU 型号",
            step=5,
            control="text",
            required=False,
            required_when={"path": "deployment.servers[].cpu.source", "equals": "custom"},
            supports_custom=True,
            unknown_handling="not_allowed",
        ),
    )
    sockets: Annotated[StrictInt, Field(ge=1, le=MAX_SOCKETS)] | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 CPU 型号",
            step=5,
            control="numeric",
            required=False,
            required_when={"path": "deployment.servers[].cpu.source", "equals": "custom"},
            unit="sockets",
            range_spec=allowed_range(minimum=1, maximum=MAX_SOCKETS, integer=True, allow_zero=False),
            unknown_handling="not_allowed",
            notes="Required for custom CPU; optional override for catalog models.",
        ),
    )
    core_count: Annotated[StrictInt, Field(ge=1, le=MAX_CPU_CORES)] | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 CPU 核心数",
            step=5,
            control="numeric",
            required=False,
            required_when={"path": "deployment.servers[].cpu.source", "equals": "custom"},
            unit="cores",
            range_spec=allowed_range(
                minimum=1, maximum=MAX_CPU_CORES, integer=True, allow_zero=False
            ),
            unknown_handling="not_allowed",
            notes="Required for custom CPU; catalog models supply it automatically, an override must pair with core_count_basis.",
        ),
    )
    core_count_basis: CpuCoreCountBasis | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 CPU 核心数",
            step=5,
            control="single_select",
            required=False,
            required_when={"path": "deployment.servers[].cpu.source", "equals": "custom"},
            unknown_handling="not_allowed",
            notes="per_socket = core_count is per CPU socket; total = whole machine.",
        ),
    )

    @model_validator(mode="after")
    def _check_selection(self) -> "CpuSpec":
        if self.source is HardwareSelection.CATALOG:
            if self.catalog_id is None:
                raise ValueError("cpu.catalog_id is required when cpu.source=catalog")
            if self.brand is not None or self.model is not None:
                raise ValueError("cpu.brand/model must be null when cpu.source=catalog")
        else:
            if self.catalog_id is not None:
                raise ValueError("cpu.catalog_id must be null when cpu.source=custom")
            for field_name in ("brand", "model", "sockets", "core_count", "core_count_basis"):
                if getattr(self, field_name) is None:
                    raise ValueError(f"cpu.{field_name} is required when cpu.source=custom")
        if (self.core_count is None) != (self.core_count_basis is None):
            raise ValueError("cpu.core_count and cpu.core_count_basis must be provided together")
        return self


class GpuCardGroup(StrictModel):
    catalog_id: HardwareId | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 GPU 配置",
            step=5,
            control="catalog_picker",
            required=False,
            required_when={"path": "deployment.servers[].gpu.mode", "equals": "catalog"},
            unknown_handling="not_allowed",
        ),
    )
    vendor: Text60 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 GPU 配置",
            step=5,
            control="text",
            required=False,
            required_when={"path": "deployment.servers[].gpu.mode", "equals": "custom"},
            supports_custom=True,
            unknown_handling="not_allowed",
        ),
    )
    model: Text100 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 GPU 配置",
            step=5,
            control="text",
            required=False,
            required_when={"path": "deployment.servers[].gpu.mode", "equals": "custom"},
            supports_custom=True,
            unknown_handling="not_allowed",
        ),
    )
    count: Annotated[StrictInt, Field(ge=1, le=MAX_GPU_COUNT)] = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 GPU 数量",
            step=5,
            control="numeric",
            required=True,
            unit="cards",
            range_spec=allowed_range(
                minimum=1, maximum=MAX_GPU_COUNT, integer=True, allow_zero=False
            ),
            unknown_handling="not_allowed",
            notes="Cards per machine for this model group; different models use separate groups.",
        )
    )
    memory_per_card_gb: Annotated[FiniteNumber, Field(gt=0, le=MAX_GPU_MEMORY_GB)] = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 单卡显存",
            step=5,
            control="numeric",
            required=True,
            unit="GB",
            range_spec=allowed_range(
                minimum=0, maximum=MAX_GPU_MEMORY_GB, integer=False, allow_zero=False
            ),
            unknown_handling="not_allowed",
            notes="Single-card memory in GB; for catalog picks it is the catalog-resolved value.",
        )
    )
    available_memory_gb: GigabyteQuantity = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 当前可用显存",
            step=5,
            control="numeric",
            required=True,
            unit="GB",
            range_spec=allowed_range(minimum=0, maximum=MAX_GB * 10, integer=False, allow_zero=True),
            unknown_handling="value_status",
            normalization="quantity",
            notes="Total available memory for this card group; must not exceed count * memory_per_card_gb; "
            "value_status=unknown must not be treated as fully free.",
        )
    )


class GpuConfig(StrictModel):
    mode: GpuMode = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 GPU 配置",
            step=5,
            control="single_select",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
            notes="none = explicitly no GPU; catalog = pick models from the hardware catalog; custom = vendor/model.",
        )
    )
    cards: Annotated[list[GpuCardGroup], Field(max_length=16)] | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 GPU 配置",
            step=5,
            control="device_group_list",
            required=False,
            required_when={"path": "deployment.servers[].gpu.mode", "in": ["catalog", "custom"]},
            unknown_handling="omit_null",
            notes="Required (non-empty) when mode is catalog/custom; must be empty/null when mode=none.",
        ),
    )

    @model_validator(mode="after")
    def _check_cards(self) -> "GpuConfig":
        cards = self.cards or []
        if self.mode is GpuMode.NONE:
            if cards:
                raise ValueError("gpu.cards must be empty or null when gpu.mode=none")
            return self
        if not cards:
            raise ValueError("gpu.cards must contain at least one card group when a GPU mode is selected")
        for index, card in enumerate(cards):
            if self.mode is GpuMode.CATALOG:
                if card.catalog_id is None:
                    raise ValueError(f"gpu.cards[{index}].catalog_id is required when gpu.mode=catalog")
                if card.vendor is not None or card.model is not None:
                    raise ValueError(
                        f"gpu.cards[{index}].vendor/model must be null when gpu.mode=catalog"
                    )
            else:
                if card.catalog_id is not None:
                    raise ValueError(
                        f"gpu.cards[{index}].catalog_id must be null when gpu.mode=custom"
                    )
                if card.vendor is None or card.model is None:
                    raise ValueError(
                        f"gpu.cards[{index}].vendor and model are required when gpu.mode=custom"
                    )
            if card.available_memory_gb.value_status is ValueStatus.KNOWN:
                total = float(card.count) * float(card.memory_per_card_gb)
                if card.available_memory_gb.value is not None and card.available_memory_gb.value > total:
                    raise ValueError(
                        f"gpu.cards[{index}].available_memory_gb must not exceed total GPU memory "
                        f"({card.count} x {card.memory_per_card_gb} GB)"
                    )
        return self


class StorageGroup(StrictModel):
    types: _unique_enum_list(StorageType, min_length=1, max_length=7) = Field(
        json_schema_extra={
            **ui(
                appendix_ref="A.6 存储类型",
                step=5,
                control="multi_select",
                required=True,
                supports_custom=True,
                unknown_handling="not_allowed",
            ),
            "uniqueItems": True,
        }
    )
    types_other: Text100 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 存储类型",
            step=5,
            control="text",
            required=False,
            required_when={"path": "deployment.servers[].storage_groups[].types", "contains": "other"},
            unknown_handling="not_allowed",
        ),
    )
    total_capacity_tb: StorageCapacityRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 可用存储容量",
            step=5,
            control="range",
            required=True,
            unit="TB",
            range_spec=allowed_range(minimum=0, maximum=MAX_TB, integer=False, allow_zero=False),
            presets=preset_ui("storage_capacity_tb"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            label="存储总量（TB）",
        )
    )
    available_capacity_tb: StorageCapacityRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 可用存储容量",
            step=5,
            control="range",
            required=True,
            unit="TB",
            range_spec=allowed_range(minimum=0, maximum=MAX_TB, integer=False, allow_zero=False),
            presets=preset_ui("storage_capacity_tb"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            label="可用存储容量（TB）",
            notes="Must not exceed total_capacity_tb.",
        )
    )

    @model_validator(mode="after")
    def _check_storage(self) -> "StorageGroup":
        if _contains(self.types, StorageType.OTHER):
            if self.types_other is None:
                raise ValueError("storage types_other is required when types contains other")
        elif self.types_other is not None:
            raise ValueError("storage types_other must be null unless types contains other")
        total = self.total_capacity_tb
        available = self.available_capacity_tb
        if total.value_status is ValueStatus.KNOWN and available.value_status is ValueStatus.KNOWN:
            if total.upper is not None and available.upper is not None and available.upper > total.upper:
                raise ValueError("available_capacity_tb must not exceed total_capacity_tb")
            if total.upper is not None and available.lower is not None and available.lower > total.upper:
                raise ValueError("available_capacity_tb must not exceed total_capacity_tb")
        return self


class ServerGroup(StrictModel):
    server_type: ServerType = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 服务器类型",
            step=5,
            control="single_select",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
        )
    )
    server_type_other: Text60 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 服务器类型",
            step=5,
            control="text",
            required=False,
            required_when={"path": "deployment.servers[].server_type", "equals": "other"},
            unknown_handling="not_allowed",
        ),
    )
    server_alias: Text100 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 服务器/实例名称",
            step=5,
            control="text",
            required=False,
            unknown_handling="omit_null",
            notes="Company-chosen alias only; real hostnames and IP addresses are rejected.",
        ),
    )
    count: Annotated[StrictInt, Field(ge=1, le=MAX_SERVER_COUNT)] = Field(
        json_schema_extra=ui(
            appendix_ref=DEVICE_GROUP_STRUCT_REF,
            step=5,
            control="numeric",
            required=True,
            unit="servers",
            range_spec=allowed_range(
                minimum=1, maximum=MAX_SERVER_COUNT, integer=True, allow_zero=False
            ),
            unknown_handling="not_allowed",
            label="设备组数量",
            notes="One server group = count machines with identical model/configuration.",
        )
    )
    cpu: CpuSpec = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 CPU 型号",
            step=5,
            control="catalog_picker",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
            notes="Per-machine CPU specification.",
        )
    )
    memory_total_gb: MemoryTotalRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 内存规格",
            step=5,
            control="range",
            required=True,
            unit="GB",
            range_spec=allowed_range(minimum=0, maximum=MAX_GB, integer=False, allow_zero=False),
            presets=preset_ui("memory_total_gb"),
            supports_custom=True,
            unknown_handling="not_allowed",
            normalization="range",
            notes="Per-machine total memory in GB (presets 1/2 TB = 1024/2048 GB); must be known for existing devices.",
        )
    )
    memory_available_gb: GigabyteQuantity = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 当前可用内存",
            step=5,
            control="numeric",
            required=True,
            unit="GB",
            range_spec=allowed_range(minimum=0, maximum=MAX_GB, integer=False, allow_zero=True),
            unknown_handling="value_status",
            normalization="quantity",
            notes="Per-machine currently available memory in GB; must not exceed total memory; "
            "value_status=unknown must not be treated as fully free.",
        )
    )
    gpu: GpuConfig = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 GPU 配置",
            step=5,
            control="catalog_picker",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
            notes="Per-machine GPU configuration.",
        )
    )
    storage_groups: Annotated[list[StorageGroup], Field(min_length=1, max_length=16)] = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 存储类型",
            step=5,
            control="device_group_list",
            required=True,
            unknown_handling="not_allowed",
            notes="One entry per storage type group; available and total capacity are stored separately.",
        )
    )
    network_conditions: NetworkCondition = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 网络条件",
            step=5,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
            notes="Independent from external service authorisation.",
        )
    )
    utilization: DeviceUtilization = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 设备当前用途/余量",
            step=5,
            control="single_select",
            required=True,
            supports_custom=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    custom_utilization_ratio: UtilizationRatioRange | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 设备当前用途/余量",
            step=5,
            control="range",
            required=False,
            required_when={"path": "deployment.servers[].utilization", "equals": "custom"},
            unit="percent",
            range_spec=allowed_range(minimum=0, maximum=100, integer=False, allow_zero=True),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            notes="Custom used-resource ratio in percent; required and known only when utilization=custom.",
        ),
    )

    @field_validator("server_alias")
    @classmethod
    def _validate_alias(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            ipaddress.ip_address(value)
        except ValueError:
            pass
        else:
            raise ValueError("server_alias must be a custom alias, not an IP address")
        if (
            _FQDN_RE.fullmatch(value)
            or value.lower() in {"localhost"}
            or any(char in value for char in "/\\:@")
        ):
            raise ValueError("server_alias must be a custom alias, not a real hostname/IP")
        return value

    @model_validator(mode="after")
    def _check_group(self) -> "ServerGroup":
        if self.server_type is ServerType.OTHER:
            if self.server_type_other is None:
                raise ValueError("server_type_other is required when server_type=other")
        elif self.server_type_other is not None:
            raise ValueError("server_type_other must be null unless server_type=other")
        if self.memory_total_gb.value_status is ValueStatus.UNKNOWN:
            raise ValueError("memory_total_gb must be known for an existing server group")
        if self.memory_available_gb.value_status is ValueStatus.KNOWN:
            if self.memory_available_gb.value is None:  # pragma: no cover - guarded by Quantity
                raise ValueError("memory_available_gb value is required when status=known")
            if (
                self.memory_total_gb.upper is not None
                and self.memory_available_gb.value > self.memory_total_gb.upper
            ):
                raise ValueError("memory_available_gb must not exceed memory_total_gb")
        if self.utilization is DeviceUtilization.CUSTOM:
            if self.custom_utilization_ratio is None or (
                self.custom_utilization_ratio.value_status is ValueStatus.UNKNOWN
            ):
                raise ValueError(
                    "custom_utilization_ratio must be present and known when utilization=custom"
                )
        elif self.custom_utilization_ratio is not None:
            raise ValueError(
                "custom_utilization_ratio must be null unless utilization=custom"
            )
        return self


class CloudPlatformInfo(StrictModel):
    provider: Text100 = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 云平台/区域",
            step=5,
            control="catalog_picker",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
            notes="Cloud vendor; never store credentials or keys here.",
        )
    )
    region: Text100 = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 云平台/区域",
            step=5,
            control="catalog_picker",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
        )
    )
    instance_family: Text100 = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 云平台/区域",
            step=5,
            control="catalog_picker",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
        )
    )

    @model_validator(mode="after")
    def _reject_secrets(self) -> "CloudPlatformInfo":
        _reject_secret_like(self.provider, "cloud provider")
        _reject_secret_like(self.region, "cloud region")
        _reject_secret_like(self.instance_family, "cloud instance_family")
        return self


_CLOUD_DEPLOYMENT_MODES = frozenset(
    {
        DeploymentMode.PRIVATE_CLOUD,
        DeploymentMode.PUBLIC_CLOUD,
        DeploymentMode.PUBLIC_MODEL_API,
        DeploymentMode.HYBRID,
    }
)


class Deployment(StrictModel):
    deployment_mode: DeploymentMode = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 部署方式",
            step=5,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
            notes="Validated together with data-egress rules by assess_company_profile.",
        )
    )
    device_path: DevicePath = Field(
        json_schema_extra=ui(
            appendix_ref="A.6 设备路径",
            step=5,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    servers: Annotated[list[ServerGroup], Field(max_length=64)] | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 服务器类型",
            step=5,
            control="device_group_list",
            required=False,
            required_when={"path": "deployment.device_path", "equals": "existing"},
            unknown_handling="omit_null",
            notes="Required (non-empty) for device_path=existing; must be empty/null for other paths.",
        ),
    )
    cloud_platform_region: CloudPlatformInfo | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.6 云平台/区域",
            step=5,
            control="catalog_picker",
            required=False,
            show_when={
                "path": "deployment.deployment_mode",
                "in": ["private_cloud", "public_cloud", "public_model_api", "hybrid"],
            },
            unknown_handling="omit_null",
            notes="Only allowed for cloud/API/hybrid deployment modes.",
        ),
    )

    @model_validator(mode="after")
    def _check_devices(self) -> "Deployment":
        servers = self.servers or []
        if self.device_path is DevicePath.EXISTING:
            if not servers:
                raise ValueError("servers must contain at least one server group when device_path=existing")
        elif servers:
            raise ValueError("servers must be empty or null unless device_path=existing")
        if self.deployment_mode in _CLOUD_DEPLOYMENT_MODES:
            pass
        elif self.cloud_platform_region is not None:
            raise ValueError(
                "cloud_platform_region is only allowed for private_cloud/public_cloud/public_model_api/hybrid"
            )
        return self


# ===========================================================================
# Budget and preferences (step 6, A.7)
# ===========================================================================
class PreferenceRanking(StrictModel):
    """Explicit preference ranking over the four dimensions.

    ``value_status=known`` requires ``order`` to be a complete, duplicate-free
    permutation of quality/cost/latency/ops_simplicity.  ``value_status=unknown``
    requires ``order=null``.
    """

    value_status: ValueStatus
    order: Annotated[
        list[PreferenceDimension],
        Field(min_length=4, max_length=4, json_schema_extra={"uniqueItems": True}),
    ] | None = None

    @model_validator(mode="after")
    def _check_ranking(self) -> "PreferenceRanking":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.order is not None:
                raise ValueError("an unknown preference ranking must have order=null")
            return self
        if self.order is None:
            raise ValueError(
                "a known preference ranking requires all four dimensions in order"
            )
        if set(self.order) != set(PreferenceDimension) or len(set(self.order)) != 4:
            raise ValueError(
                "order must be a complete, duplicate-free permutation of "
                "quality/cost/latency/ops_simplicity"
            )
        return self


class BudgetPreferences(StrictModel):
    currency: CurrencyCode = Field(
        json_schema_extra=ui(
            appendix_ref="A.7 币种",
            step=6,
            control="single_select",
            required=True,
            supports_custom=True,
            unknown_handling="not_allowed",
            notes="Display currency; all budget amounts use the same currency in major units.",
        )
    )
    currency_other: Text20 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.7 币种",
            step=6,
            control="text",
            required=False,
            required_when={"path": "budget_preferences.currency", "equals": "OTHER"},
            unknown_handling="not_allowed",
        ),
    )
    one_time_budget: OneTimeBudgetRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.7 一次性建设预算",
            step=6,
            control="range",
            required=True,
            unit="major",
            range_spec=allowed_range(
                minimum=0, maximum=MAX_MONEY, integer=False, allow_zero=True
            ),
            presets=preset_ui("one_time_budget"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            notes="Major currency units (CNY=元, USD=美元); 1 万 = 10000 major units; "
            "currency must equal budget_preferences.currency; independent from monthly budget.",
        )
    )
    monthly_budget: MonthlyBudgetRange = Field(
        json_schema_extra=ui(
            appendix_ref="A.7 月度运行预算",
            step=6,
            control="range",
            required=True,
            unit="major",
            range_spec=allowed_range(
                minimum=0, maximum=MAX_MONEY, integer=False, allow_zero=True
            ),
            presets=preset_ui("monthly_budget"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            notes="Major currency units; 1 万 = 10000 major units; independent from one-time budget.",
        )
    )
    budget_is_hard_cap: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.7 预算是否为硬上限",
            step=6,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
            notes="unknown is neither true nor false: conditional plans only, lower confidence.",
        )
    )
    ops_staff: OpsStaff = Field(
        json_schema_extra=ui(
            appendix_ref="A.7 运维人员",
            step=6,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )
    ops_capabilities: _unique_enum_list(OpsCapability, min_length=1, max_length=7) = Field(
        json_schema_extra={
            **ui(
                appendix_ref="A.7 运维能力",
                step=6,
                control="multi_select",
                required=True,
                unknown_handling="explicit_unknown_option",
                notes="none_or_unknown must be the only selected item.",
            ),
            "uniqueItems": True,
        }
    )
    preference_ranking: PreferenceRanking = Field(
        json_schema_extra=ui(
            appendix_ref="A.7 质量/成本/延迟/运维偏好",
            step=6,
            control="priority_rank",
            required=True,
            unknown_handling="value_status",
            normalization="preference",
            notes="If provided the order must be a complete permutation of all four dimensions; "
            "use value_status=unknown with order=null when unknown.",
        )
    )
    acceptable_complexity: AcceptableComplexity = Field(
        json_schema_extra=ui(
            appendix_ref="A.7 可接受方案复杂度",
            step=6,
            control="single_select",
            required=True,
            unknown_handling="explicit_unknown_option",
        )
    )

    @model_validator(mode="after")
    def _check_preferences(self) -> "BudgetPreferences":
        if self.currency is CurrencyCode.OTHER:
            if self.currency_other is None:
                raise ValueError("currency_other is required when currency=OTHER")
        elif self.currency_other is not None:
            raise ValueError("currency_other must be null unless currency=OTHER")
        for name, budget in (
            ("one_time_budget", self.one_time_budget),
            ("monthly_budget", self.monthly_budget),
        ):
            if budget.currency.code is not self.currency or (
                budget.currency.other_text != self.currency_other
            ):
                raise ValueError(f"{name}.currency must match budget_preferences.currency")
        if _contains(self.ops_capabilities, OpsCapability.NONE_OR_UNKNOWN) and len(
            self.ops_capabilities
        ) > 1:
            raise ValueError("ops_capabilities: none_or_unknown must be the only selected item")
        return self


# ===========================================================================
# Sample import and local analysis (step 7, A.8)
# ===========================================================================
class SampleSource(StrictModel):
    selection_mode: SampleSourceMode = Field(
        json_schema_extra=ui(
            appendix_ref="A.8 样本来源",
            step=7,
            control="single_select",
            required=True,
            unknown_handling="not_allowed",
        )
    )
    path: Text500 = Field(
        json_schema_extra=ui(
            appendix_ref="A.8 样本来源",
            step=7,
            control="file_directory_authorization",
            required=True,
            unknown_handling="not_allowed",
            notes="Read-only local selection (multiple files or one directory); document bodies are never uploaded.",
        )
    )


class AnalysisLimits(StrictModel):
    max_file_size_mb: Annotated[StrictInt, Field(ge=1, le=MAX_GB)] = Field(
        json_schema_extra=ui(
            appendix_ref="A.8 文件大小/数量上限",
            step=7,
            control="numeric",
            required=True,
            unit="MB",
            range_spec=allowed_range(minimum=1, maximum=MAX_GB, integer=True, allow_zero=False),
            unknown_handling="not_allowed",
            system_managed=True,
            notes="System/deployment configuration; companies cannot raise this limit through the profile.",
        )
    )
    max_file_count: Annotated[StrictInt, Field(ge=1, le=MAX_COUNT)] = Field(
        json_schema_extra=ui(
            appendix_ref="A.8 文件大小/数量上限",
            step=7,
            control="numeric",
            required=True,
            unit="files",
            range_spec=allowed_range(minimum=1, maximum=MAX_COUNT, integer=True, allow_zero=False),
            unknown_handling="not_allowed",
            system_managed=True,
        )
    )


class AnalysisResultSummary(StrictModel):
    """Read-only analysis summary fields (measured and manual kept separately)."""

    file_formats: _unique_enum_list(FileFormat, min_length=1, max_length=10) | None = Field(
        default=None,
        json_schema_extra={
            **ui(
                appendix_ref="A.8 分析结果确认",
                step=7,
                control="multi_select",
                required=False,
                unknown_handling="omit_null",
                label="分析结果-文件格式",
            ),
            "uniqueItems": True,
        },
    )
    languages: _unique_enum_list(Language, min_length=1, max_length=5) | None = Field(
        default=None,
        json_schema_extra={
            **ui(
                appendix_ref="A.8 分析结果确认",
                step=7,
                control="multi_select",
                required=False,
                unknown_handling="omit_null",
                label="分析结果-语言",
            ),
            "uniqueItems": True,
        },
    )
    scan_ratio: ShareRatioRange | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 分析结果确认",
            step=7,
            control="range",
            required=False,
            unit="percent",
            range_spec=allowed_range(minimum=0, maximum=100, integer=False, allow_zero=True),
            presets=preset_ui("share_ratio"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            label="分析结果-扫描件占比",
        ),
    )
    table_ratio: ShareRatioRange | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 分析结果确认",
            step=7,
            control="range",
            required=False,
            unit="percent",
            range_spec=allowed_range(minimum=0, maximum=100, integer=False, allow_zero=True),
            presets=preset_ui("share_ratio"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            label="分析结果-复杂版面占比",
        ),
    )
    page_count: PageCountRange | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 分析结果确认",
            step=7,
            control="range",
            required=False,
            unit="pages",
            range_spec=allowed_range(minimum=0, maximum=MAX_COUNT, integer=True, allow_zero=True),
            presets=preset_ui("page_count"),
            supports_custom=True,
            unknown_handling="value_status",
            normalization="range",
            label="分析结果-页数",
        ),
    )
    text_density_chars_per_page: Annotated[FiniteNumber, Field(ge=0, le=MAX_COUNT)] | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 分析结果确认",
            step=7,
            control="numeric",
            required=False,
            unit="chars_per_page",
            range_spec=allowed_range(
                minimum=0, maximum=MAX_COUNT, integer=False, allow_zero=True
            ),
            unknown_handling="omit_null",
            label="分析结果-文字密度",
        ),
    )
    failed_file_count: Annotated[StrictInt, Field(ge=0, le=MAX_COUNT)] | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 分析结果确认",
            step=7,
            control="numeric",
            required=False,
            unit="files",
            range_spec=allowed_range(minimum=0, maximum=MAX_COUNT, integer=True, allow_zero=True),
            unknown_handling="omit_null",
            label="分析结果-失败数",
            notes="Absent/null means unknown; never treated as 0.",
        ),
    )


class AnalysisResultConfirmation(StrictModel):
    confirmed: StrictBool = Field(
        json_schema_extra=ui(
            appendix_ref="A.8 分析结果确认",
            step=7,
            control="confirmation_checkbox",
            required=True,
            unknown_handling="not_allowed",
        )
    )
    measured: AnalysisResultSummary | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 分析结果确认",
            step=7,
            control="readonly_summary",
            required=False,
            unknown_handling="omit_null",
            label="实测结果",
        ),
    )
    manual_estimate: AnalysisResultSummary | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 分析结果确认",
            step=7,
            control="readonly_summary",
            required=False,
            unknown_handling="omit_null",
            label="手工估算结果",
        ),
    )

    @model_validator(mode="after")
    def _check_presence(self) -> "AnalysisResultConfirmation":
        if self.measured is None and self.manual_estimate is None:
            raise ValueError("analysis_result_confirmation requires measured and/or manual_estimate")
        return self


class Sample(StrictModel):
    sample_provided: SampleProvided | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 是否提供样本",
            step=7,
            control="single_select",
            required=False,
            unknown_handling="omit_null",
            notes="Optional; cannot_provide falls back to low-confidence manual ranges.",
        ),
    )
    sample_representativeness: SampleRepresentativeness | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 样本代表性",
            step=7,
            control="single_select",
            required=False,
            required_when={"path": "sample.sample_provided", "equals": "import_now"},
            show_when={"path": "sample.sample_provided", "in": ["import_now", "import_later"]},
            unknown_handling="explicit_unknown_option",
        ),
    )
    sample_source: SampleSource | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 样本来源",
            step=7,
            control="file_directory_authorization",
            required=False,
            required_when={"path": "sample.sample_provided", "equals": "import_now"},
            show_when={"path": "sample.sample_provided", "equals": "import_now"},
            unknown_handling="not_allowed",
        ),
    )
    sample_selection_method: SampleSelectionMethod | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 样本选择方式",
            step=7,
            control="single_select",
            required=False,
            required_when={"path": "sample.sample_provided", "equals": "import_now"},
            show_when={"path": "sample.sample_provided", "in": ["import_now", "import_later"]},
            unknown_handling="omit_null",
        ),
    )
    analysis_limits: AnalysisLimits | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 文件大小/数量上限",
            step=7,
            control="readonly_summary",
            required=False,
            unknown_handling="not_allowed",
            system_managed=True,
            notes="Read-only deployment limit information; not editable by the company.",
        ),
    )
    local_processing_acknowledged: StrictBool | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 本地处理确认",
            step=7,
            control="confirmation_checkbox",
            required=False,
            required_when={"path": "sample.sample_provided", "equals": "import_now"},
            show_when={"path": "sample.sample_provided", "equals": "import_now"},
            unknown_handling="not_allowed",
            notes="Must be true when sample_provided=import_now: statistics only, zero external calls by default.",
        ),
    )
    external_analysis_authorized: TriState = Field(
        json_schema_extra=ui(
            appendix_ref="A.8 外部分析服务授权",
            step=7,
            control="tri_state",
            required=True,
            unknown_handling="tri_state",
            notes="Independent authorisation, default closed; local_processing_acknowledged cannot replace it.",
        )
    )
    external_analysis_authorization_details: Text500 | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 外部分析服务授权",
            step=7,
            control="text",
            required=False,
            required_when={"path": "sample.external_analysis_authorized", "equals": True},
            unknown_handling="not_allowed",
            notes="Required when authorised: provider, processing items, data types, destination and scope.",
        ),
    )
    analysis_result_confirmation: AnalysisResultConfirmation | None = Field(
        default=None,
        json_schema_extra=ui(
            appendix_ref="A.8 分析结果确认",
            step=7,
            control="readonly_summary",
            required=False,
            unknown_handling="omit_null",
            notes="Read-only summary plus manual corrections; measured and manual estimates kept separately.",
        ),
    )

    @model_validator(mode="after")
    def _check_sample(self) -> "Sample":
        if self.external_analysis_authorized is True:
            if self.external_analysis_authorization_details is None:
                raise ValueError(
                    "external_analysis_authorization_details is required when "
                    "external_analysis_authorized=true"
                )
            _reject_secret_like(
                self.external_analysis_authorization_details,
                "external_analysis_authorization_details",
            )
        elif self.external_analysis_authorization_details is not None:
            raise ValueError(
                "external_analysis_authorization_details must be null unless "
                "external_analysis_authorized=true"
            )

        if self.sample_provided in (None, SampleProvided.CANNOT_PROVIDE):
            for name in (
                "sample_representativeness",
                "sample_source",
                "sample_selection_method",
                "local_processing_acknowledged",
            ):
                if getattr(self, name) is not None:
                    raise ValueError(
                        f"sample.{name} must be null unless sample_provided is import_now/import_later"
                    )
        elif self.sample_provided is SampleProvided.IMPORT_LATER:
            if self.sample_source is not None:
                raise ValueError("sample.sample_source must be null when sample_provided=import_later")
            if self.local_processing_acknowledged is not None:
                raise ValueError(
                    "sample.local_processing_acknowledged must be null when sample_provided=import_later"
                )
        else:  # IMPORT_NOW
            if self.sample_source is None:
                raise ValueError("sample.sample_source is required when sample_provided=import_now")
            if self.sample_representativeness is None:
                raise ValueError(
                    "sample.sample_representativeness is required when sample_provided=import_now"
                )
            if self.sample_selection_method is None:
                raise ValueError(
                    "sample.sample_selection_method is required when sample_provided=import_now"
                )
            if self.local_processing_acknowledged is not True:
                raise ValueError(
                    "sample.local_processing_acknowledged must be true when sample_provided=import_now"
                )
        return self


# ===========================================================================
# CompanyProfile (envelope + seven groups)
# ===========================================================================
class CompanyProfile(StrictModel):
    """Enterprise business input (appendix A.2-A.8) with trace envelope."""

    schema_version: Literal["1.0.0"] = Field(
        json_schema_extra=ui(
            appendix_ref=ENVELOPE_REF,
            step=0,
            control="text",
            required=True,
            unknown_handling="not_allowed",
            label="契约版本",
            notes="Fixed to 1.0.0 for this contract revision.",
        )
    )
    created_at: UtcDatetime = Field(
        json_schema_extra=ui(
            appendix_ref=ENVELOPE_REF,
            step=0,
            control="text",
            required=True,
            unknown_handling="not_allowed",
            label="创建时间",
            notes="Timezone-aware ISO8601; normalised to UTC (Z).",
        )
    )
    source_versions: SourceVersions = Field(
        json_schema_extra=ui(
            appendix_ref=ENVELOPE_REF,
            step=0,
            control="text",
            required=True,
            unknown_handling="not_allowed",
            label="来源版本",
            notes="Map of source name -> non-empty version; at least one entry.",
        )
    )
    assumptions: _unique_text_list(500, min_items=0, max_items=50) = Field(
        json_schema_extra={
            **ui(
                appendix_ref=ENVELOPE_REF,
                step=0,
                control="multi_select",
                required=True,
                unknown_handling="not_allowed",
                label="输入假设",
                notes="May be an empty list; never null.",
            ),
            "uniqueItems": True,
        }
    )
    confidence: Confidence = Field(
        json_schema_extra=ui(
            appendix_ref=ENVELOPE_REF,
            step=0,
            control="single_select",
            required=True,
            unknown_handling="not_allowed",
            label="输入置信度",
        )
    )
    trace_id: TraceId = Field(
        json_schema_extra=ui(
            appendix_ref=ENVELOPE_REF,
            step=0,
            control="text",
            required=True,
            unknown_handling="not_allowed",
            label="追溯标识",
            notes="Non-empty URL-safe identifier: ^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$.",
        )
    )
    project: Project = Field(
        json_schema_extra=ui(
            appendix_ref=GROUP_REF_PREFIX + "project",
            step=1,
            control="group",
            required=True,
            unknown_handling="not_allowed",
            label="项目与业务场景",
        )
    )
    documents: Documents = Field(
        json_schema_extra=ui(
            appendix_ref=GROUP_REF_PREFIX + "documents",
            step=2,
            control="group",
            required=True,
            unknown_handling="not_allowed",
            label="文档规模、格式与更新",
        )
    )
    workload: Workload = Field(
        json_schema_extra=ui(
            appendix_ref=GROUP_REF_PREFIX + "workload",
            step=3,
            control="group",
            required=True,
            unknown_handling="not_allowed",
            label="使用规模与时延",
        )
    )
    security: Security = Field(
        json_schema_extra=ui(
            appendix_ref=GROUP_REF_PREFIX + "security",
            step=4,
            control="group",
            required=True,
            unknown_handling="not_allowed",
            label="数据、安全、权限与风险",
        )
    )
    deployment: Deployment = Field(
        json_schema_extra=ui(
            appendix_ref=GROUP_REF_PREFIX + "deployment",
            step=5,
            control="group",
            required=True,
            unknown_handling="not_allowed",
            label="部署方式与已有设备",
        )
    )
    budget_preferences: BudgetPreferences = Field(
        json_schema_extra=ui(
            appendix_ref=GROUP_REF_PREFIX + "budget_preferences",
            step=6,
            control="group",
            required=True,
            unknown_handling="not_allowed",
            label="预算、运维与偏好",
        )
    )
    sample: Sample = Field(
        json_schema_extra=ui(
            appendix_ref=GROUP_REF_PREFIX + "sample",
            step=7,
            control="group",
            required=True,
            unknown_handling="not_allowed",
            label="示例文件导入与本地分析",
        )
    )


# ===========================================================================
# Assessment entry point (delegates to the independent semantic checker)
# ===========================================================================
def assess_company_profile(profile: CompanyProfile) -> InputAssessment:
    """Assess a structurally valid CompanyProfile for conflicts/confirmations.

    Structural validation must have succeeded already; pass a validated
    :class:`CompanyProfile` instance.  The semantic rules live in
    :mod:`app.schemas.input_validation` and are imported lazily to keep this
    module free of import cycles.
    """
    from app.schemas.input_validation import assess_company_profile as _assess

    return _assess(profile)


# ===========================================================================
# Schema export and appendix-A coverage (single source: Pydantic + x-ui)
# ===========================================================================
COMPANY_PROFILE_SCHEMA_ID = (
    "https://rag-planner.local/contracts/company_profile.schema.json"
)


def _resolve_schema_node(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    """Resolve $ref / nullable anyOf wrappers for coverage traversal."""
    resolved = dict(node)
    if "$ref" in resolved:
        ref_name = resolved["$ref"].split("/")[-1]
        target = dict(defs.get(ref_name, {}))
        target.update({k: v for k, v in resolved.items() if k != "$ref"})
        resolved = target
    any_of = resolved.get("anyOf")
    if isinstance(any_of, list):
        branches = [branch for branch in any_of if branch.get("type") != "null"]
        if len(branches) == 1:
            merged = _resolve_schema_node(branches[0], defs)
            merged.update({k: v for k, v in resolved.items() if k != "anyOf"})
            resolved = merged
    return resolved


def _collect_schema_fields(schema: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return ``(schema_path, x-ui)`` for every input field in the schema."""
    defs = schema.get("$defs", {})
    collected: list[tuple[str, dict[str, Any]]] = []

    def walk(properties: dict[str, Any], prefix: str) -> None:
        for name, prop in properties.items():
            path = f"{prefix}.{name}" if prefix else name
            meta = prop.get("x-ui") if isinstance(prop, dict) else None
            collected.append((path, meta))
            if not isinstance(meta, dict):
                continue
            if meta.get("normalization") in {"range", "quantity", "preference"}:
                continue
            resolved = _resolve_schema_node(prop, defs)
            if resolved.get("type") == "object" and isinstance(resolved.get("properties"), dict):
                walk(resolved["properties"], path)
            elif resolved.get("type") == "array":
                items = _resolve_schema_node(resolved.get("items", {}), defs)
                if items.get("type") == "object" and isinstance(items.get("properties"), dict):
                    walk(items["properties"], path + "[]")

    properties = schema.get("properties")
    if isinstance(properties, dict):
        walk(properties, "")
    return collected


def build_field_coverage(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Derive the appendix-A field -> schema path coverage from ``x-ui``."""
    grouped: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
    for path, meta in _collect_schema_fields(schema):
        if not isinstance(meta, dict):
            continue
        ref = meta.get("appendix_ref")
        if not isinstance(ref, str) or not ref:
            continue
        if ref.startswith("A."):
            section, field_name = ref.split(" ", 1)
        elif ref.startswith(ENVELOPE_REF):
            section, field_name = "E", ref[len("E ") :]
        elif ref.startswith(GROUP_REF_PREFIX):
            section, field_name = "G", "分组: " + ref[len(GROUP_REF_PREFIX) :]
        elif ref == DEVICE_GROUP_STRUCT_REF:
            section, field_name = "G", "设备分组结构"
        else:
            section, field_name = "X", ref
        entry = grouped.setdefault(
            ref,
            {
                "appendix_ref": ref,
                "appendix_section": section,
                "appendix_field": field_name,
                "schema_paths": [],
                "steps": [],
                "controls": [],
            },
        )
        entry["schema_paths"].append(path)
        step = meta.get("step")
        if step is not None and step not in entry["steps"]:
            entry["steps"].append(step)
        control = meta.get("control")
        if control is not None and control not in entry["controls"]:
            entry["controls"].append(control)
    return list(grouped.values())


def export_company_profile_schema() -> dict[str, Any]:
    """Build the CompanyProfile JSON Schema (Draft 2020-12) from runtime models."""
    from app.schemas.field_specs import CONFIRMATION_CODES, HARD_CONFLICT_CODES, WARNING_CODES

    schema = CompanyProfile.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = COMPANY_PROFILE_SCHEMA_ID
    schema["title"] = "CompanyProfile"
    schema["description"] = (
        "RAG Planner enterprise input contract (appendix A.2-A.8). "
        "Generated from the runtime Pydantic models in app/schemas/company_profile.py; "
        "do not edit by hand."
    )
    schema["x-schema-version"] = CONTRACT_SCHEMA_VERSION
    schema["x-field-coverage"] = build_field_coverage(schema)
    schema["x-hard-conflict-codes"] = [dict(item) for item in HARD_CONFLICT_CODES]
    schema["x-confirmation-codes"] = [dict(item) for item in CONFIRMATION_CODES]
    schema["x-warning-codes"] = [dict(item) for item in WARNING_CODES]
    schema["x-semantics"] = {
        "range": (
            "Normalised bounds in the field unit with explicit lower/upper inclusive flags. "
            "A null bound means unbounded on that side and the matching inclusive flag is false. "
            "value_status=unknown requires preset/lower/upper null and both inclusive flags false. "
            "value_status=known requires a preset (canonical bounds filled in) or custom bounds "
            "with at least one non-null bound."
        ),
        "units": {
            "GB": "1 TB = 1024 GB (document size, memory, GPU memory)",
            "TB": "storage capacity in TB",
            "major": "budget in major currency units: CNY=元, USD=美元; 1 万 = 10000 major units",
            "percent": "0-100 percentage points",
            "seconds": "acceptable P95 wait time in seconds",
            "years": "custom retention period in whole years",
            "files": "file count (integer)",
            "pages": "page count (integer)",
            "people": "daily active users (integer)",
            "questions_per_person_per_day": "integer",
            "characters": "Chinese characters (integer)",
        },
        "tristate": "Only JSON boolean true/false or the exact string 'unknown'. Unknown is never equal to true or false.",
        "device_group": (
            "deployment.servers[] represents count identical machines. CPU, memory_total_gb, "
            "memory_available_gb, gpu and storage_groups are per machine; GPU card groups list "
            "count cards per machine. Missing/unknown available memory or GPU memory is never "
            "treated as fully free."
        ),
        "other_option": (
            "Selecting an 'other' enum value requires its sibling non-blank text; the sibling "
            "text must be null otherwise. User text is stored verbatim as data and never HTML-escaped or rendered."
        ),
        "conditional_fields": (
            "Fields with required_when/show_when are required only while the condition holds and "
            "must be absent/null otherwise. Conditions are enforced by Pydantic validators; "
            "JSON Schema expresses only structural constraints (enums, types, bounds, required)."
        ),
        "assessment": (
            "Cross-field semantic checks run after structural validation via "
            "assess_company_profile(profile) -> InputAssessment. status=blocked iff hard_conflicts "
            "is non-empty. Unknown safety values never become hard conflicts unless paired with "
            "an explicit contradiction; they are listed in unknown_fields/required_confirmations."
        ),
    }
    return schema
