"""Chinese display labels for the wizard pages.

Enum values are the stable API contract; the tables below only map them to
human readable labels. Options are resolved per enum class (the same raw
value can mean different things in different enums, e.g. ``none`` or
``custom``).
"""

from __future__ import annotations

from typing import Any

STEP_TITLES: dict[int, str] = {
    1: "项目与业务场景",
    2: "文档规模、格式与更新",
    3: "使用规模、并发来源与体验目标",
    4: "数据、安全、权限与风险",
    5: "部署方式与已有设备",
    6: "预算、运维与偏好",
    7: "示例文件导入与本地分析",
    8: "输入确认与生成方案",
}

STEP_ICONS: dict[int, str] = {
    1: "①",
    2: "②",
    3: "③",
    4: "④",
    5: "⑤",
    6: "⑥",
    7: "⑦",
    8: "⑧",
}

GROUP_TO_STEP: dict[str, int] = {
    "project": 1,
    "documents": 2,
    "workload": 3,
    "security": 4,
    "deployment": 5,
    "budget_preferences": 6,
    "sample": 7,
}

ENUM_LABELS: dict[str, dict[str, str]] = {
    "Industry": {
        "manufacturing": "制造业",
        "energy": "能源",
        "finance": "金融",
        "retail": "零售",
        "healthcare": "医疗健康",
        "government": "政府/公共机构",
        "education": "教育",
        "internet_software": "互联网/软件",
        "professional_services": "专业服务",
        "other": "其他（请补充）",
    },
    "UsageScenario": {
        "internal_knowledge_qa": "内部知识库问答",
        "policy_process_lookup": "制度/流程查询",
        "customer_service_assist": "客服辅助",
        "r_and_d_knowledge_base": "研发知识库",
        "contract_tender_search": "合同/招投标检索",
        "report_generation": "报告生成",
        "other": "其他（请补充）",
    },
    "QueryType": {
        "static_doc_qa": "静态文档问答",
        "realtime_business_query": "实时业务系统查询",
        "high_risk_decision_support": "高风险决策支持",
        "cross_system_operation": "跨系统操作",
        "content_summary_generation": "内容摘要生成",
    },
    "UserGroup": {
        "employees": "员工",
        "customer_service": "客服人员",
        "r_and_d": "研发人员",
        "management": "管理层",
        "external_customers": "外部客户",
        "partners": "合作伙伴",
    },
    "LaunchGoal": {
        "evaluation_only": "仅评估/验证可行性",
        "poc_2_4_weeks": "2~4 周概念验证（PoC）",
        "pilot_1_3_months": "1~3 个月试点",
        "existing_system_modernization": "现有系统升级改造",
    },
    "ExistingRagSystem": {
        "none": "没有",
        "keyword_search": "关键词检索",
        "vector_search": "向量检索",
        "full_rag": "完整 RAG 系统",
        "unknown": "不确定",
    },
    "ScaleBasis": {
        "total_size": "按文档总容量",
        "file_count": "按文件数量",
        "page_count": "按页数",
        "unknown": "不确定",
    },
    "FileFormat": {
        "pdf": "PDF",
        "word": "Word",
        "ppt": "PPT",
        "excel": "Excel",
        "txt_markdown": "纯文本/Markdown",
        "html": "HTML",
        "image_scan": "图片/扫描件",
        "email": "邮件",
        "other": "其他（请补充）",
        "unknown": "不确定",
    },
    "Language": {
        "chinese": "中文",
        "english": "英文",
        "chinese_english_mixed": "中英混合",
        "other": "其他（请补充）",
        "unknown": "不确定",
    },
    "UpdateFrequency": {
        "static": "基本不更新",
        "monthly": "每月更新",
        "weekly": "每周更新",
        "daily": "每日更新",
        "hourly": "每小时更新",
        "near_realtime": "近实时更新",
        "mixed": "多种频率混合",
        "unknown": "不确定",
    },
    "RetentionPeriod": {
        "long_term": "长期保留",
        "one_to_three_years": "1~3 年",
        "three_to_ten_years": "3~10 年",
        "custom": "自定义年限",
        "unknown": "不确定",
    },
    "WorkingDays": {
        "workdays": "工作日（周一至周五）",
        "every_day": "每天",
        "custom_calendar": "自定义日历",
    },
    "UsagePeriodPattern": {
        "fixed_work_hours": "固定工作时段",
        "uniform_all_day": "全天均匀使用",
        "clear_peak": "有明显高峰时段",
        "irregular_unknown": "不规律/不确定",
    },
    "RequestConcentration": {
        "uniform": "较均匀",
        "moderate": "中等集中",
        "high": "高度集中",
        "unknown": "不确定",
    },
    "LatencyMetric": {
        "first_token": "首字返回时间",
        "full_response": "完整回答时间",
        "unknown": "不确定",
    },
    "AnswerLength": {
        "short": "简短（要点式）",
        "standard": "标准段落",
        "detailed": "详细长篇",
        "custom": "自定义长度",
        "unknown": "不确定",
    },
    "DataSensitivity": {
        "public": "公开",
        "internal": "内部",
        "sensitive": "敏感",
        "highly_sensitive": "高度敏感",
        "unknown": "不确定",
    },
    "ExternalServicePermission": {
        "allowed_specific": "允许在限定范围内使用外部服务",
        "not_allowed": "不允许使用外部服务",
        "unknown": "不确定",
    },
    "ExternalServiceRegion": {
        "domestic_only": "仅境内",
        "specified_countries": "指定国家/地区",
        "enterprise_approved_regions": "企业批准的区域",
        "unrestricted": "不限制区域",
        "unknown": "不确定",
    },
    "ExplicitRequirement": {
        "mlps_internal_policy": "等保/内部制度",
        "financial_requirements": "金融行业要求",
        "medical_data_requirements": "医疗数据要求",
        "personal_information_protection": "个人信息保护",
        "trade_secret": "商业秘密",
        "other": "其他（请补充）",
        "unknown": "不确定",
    },
    "PersonalDataInvolvement": {
        "not_involved": "不涉及",
        "maybe_involved": "可能涉及",
        "definitely_involved": "明确涉及",
        "unknown": "不确定",
    },
    "AclGranularity": {
        "none": "不需要权限控制",
        "department": "按部门",
        "role": "按角色",
        "document_or_individual": "按文档/个人",
        "unknown": "不确定",
    },
    "AcceptableErrorRisk": {
        "low": "低（几乎不容忍错误）",
        "medium": "中",
        "high": "高（可容忍较多错误）",
        "unknown": "不确定",
    },
    "BusinessSystemType": {
        "erp": "ERP",
        "crm": "CRM",
        "ticketing": "工单系统",
        "order": "订单系统",
        "inventory": "库存系统",
        "database": "数据库",
        "other": "其他（请补充）",
    },
    "DeploymentMode": {
        "enterprise_local": "企业本地部署",
        "private_cloud": "私有云",
        "public_cloud": "公有云",
        "public_model_api": "公有模型 API",
        "hybrid": "混合部署",
        "unknown": "不确定",
    },
    "DevicePath": {
        "existing": "使用已有设备",
        "purchase_by_budget": "按预算采购",
        "unknown": "暂不确定",
    },
    "ServerType": {
        "general_x86": "通用 x86 服务器",
        "arm": "ARM 服务器",
        "workstation": "工作站",
        "cloud_host": "云主机",
        "other": "其他（请补充）",
    },
    "CpuCoreCountBasis": {
        "per_socket": "每路（每颗 CPU）",
        "total": "整机合计",
    },
    "HardwareSelection": {
        "catalog": "从目录选择",
        "custom": "自定义填写",
    },
    "GpuMode": {
        "none": "无 GPU",
        "catalog": "从目录选择",
        "custom": "自定义填写",
    },
    "StorageType": {
        "local_ssd": "本地 SSD",
        "nvme": "NVMe",
        "hdd": "HDD",
        "nas_san": "NAS/SAN",
        "object_storage": "对象存储",
        "cloud_drive": "云盘",
        "other": "其他（请补充）",
    },
    "NetworkCondition": {
        "intranet_only": "仅内网",
        "enterprise_proxy": "经企业代理",
        "internet_access": "可访问互联网",
        "unknown": "不确定",
    },
    "DeviceUtilization": {
        "dedicated": "专用（独占）",
        "shared_ample": "共享且余量充足",
        "shared_tight": "共享且余量紧张",
        "custom": "自定义比例",
        "unknown": "不确定",
    },
    "OpsStaff": {
        "none_dedicated": "无专职运维",
        "part_time": "兼职运维",
        "one_to_two": "1~2 人",
        "three_or_more": "3 人及以上",
        "unknown": "不确定",
    },
    "OpsCapability": {
        "linux": "Linux 运维",
        "docker_kubernetes": "Docker/Kubernetes",
        "gpu": "GPU 运维",
        "database": "数据库运维",
        "cloud_platform": "云平台运维",
        "model_inference": "模型推理部署",
        "none_or_unknown": "无或不确定",
    },
    "PreferenceDimension": {
        "quality": "质量",
        "cost": "成本",
        "latency": "时延",
        "ops_simplicity": "运维简单",
    },
    "AcceptableComplexity": {
        "as_simple_as_possible": "尽量简单",
        "moderate": "适中",
        "distributed_acceptable": "可接受分布式复杂度",
        "unknown": "不确定",
    },
    "SampleProvided": {
        "import_now": "现在导入样本",
        "import_later": "稍后导入",
        "cannot_provide": "暂时无法提供",
    },
    "SampleRepresentativeness": {
        "covers_main_types": "覆盖主要文档类型",
        "partial_types": "覆盖部分类型",
        "temporary_sample": "临时样本",
        "unknown": "不确定",
    },
    "SampleSelectionMethod": {
        "enterprise_selected": "企业人工挑选",
        "stratified_sampling": "分层抽样",
        "full_small_directory": "小目录全量",
    },
    "SampleSourceMode": {
        "files": "多个文件",
        "directory": "单个目录",
    },
    "CurrencyCode": {
        "CNY": "人民币（元）",
        "USD": "美元",
        "OTHER": "其他币种",
    },
    "Confidence": {
        "high": "高",
        "medium": "中",
        "low": "低",
    },
}

UNIT_LABELS: dict[str, str] = {
    "GB": "GB",
    "TB": "TB",
    "MB": "MB",
    "percent": "%",
    "years": "年",
    "seconds": "秒",
    "people": "人",
    "files": "个文件",
    "pages": "页",
    "questions_per_person_per_day": "题/人/天",
    "characters": "字",
    "servers": "台",
    "sockets": "路",
    "cores": "核",
    "cards": "张",
    "chars_per_page": "字/页",
    "hours": "小时",
    "major": "金额（按所选币种）",
}

PRIORITY_DEFAULT_ORDER: tuple[str, ...] = (
    "quality",
    "cost",
    "latency",
    "ops_simplicity",
)

# Values that may only be selected alone inside a multi-select.
EXCLUSIVE_VALUES: frozenset[str] = frozenset({"unknown", "unrestricted", "none_or_unknown"})

# More descriptive labels where the model metadata uses a shared group label
# for several related fields.
FIELD_LABEL_OVERRIDES: dict[str, str] = {
    "deployment.servers": "已有设备（按配置分组）",
    "deployment.servers[].server_type": "服务器类型",
    "deployment.servers[].server_type_other": "其他服务器类型",
    "deployment.servers[].server_alias": "设备组名称（别名，可选）",
    "deployment.servers[].count": "设备组数量",
    "deployment.servers[].cpu": "CPU 配置",
    "deployment.servers[].cpu.source": "CPU 型号来源",
    "deployment.servers[].cpu.catalog_id": "CPU 目录型号",
    "deployment.servers[].cpu.brand": "CPU 品牌",
    "deployment.servers[].cpu.model": "CPU 型号",
    "deployment.servers[].cpu.sockets": "CPU 路数",
    "deployment.servers[].cpu.core_count": "CPU 核心数",
    "deployment.servers[].cpu.core_count_basis": "CPU 核心数口径",
    "deployment.servers[].memory_total_gb": "内存总量",
    "deployment.servers[].memory_available_gb": "当前可用内存",
    "deployment.servers[].gpu": "GPU 配置",
    "deployment.servers[].gpu.mode": "GPU 配置方式",
    "deployment.servers[].gpu.cards": "GPU 卡分组",
    "deployment.servers[].gpu.cards[].catalog_id": "GPU 目录型号",
    "deployment.servers[].gpu.cards[].vendor": "GPU 厂商",
    "deployment.servers[].gpu.cards[].model": "GPU 型号",
    "deployment.servers[].gpu.cards[].count": "GPU 数量",
    "deployment.servers[].gpu.cards[].memory_per_card_gb": "单卡显存",
    "deployment.servers[].gpu.cards[].available_memory_gb": "当前可用显存",
    "deployment.servers[].storage_groups": "存储配置",
    "deployment.servers[].storage_groups[].types": "存储类型",
    "deployment.servers[].storage_groups[].types_other": "其他存储类型",
    "deployment.servers[].storage_groups[].total_capacity_tb": "存储总量",
    "deployment.servers[].storage_groups[].available_capacity_tb": "可用存储容量",
    "deployment.servers[].network_conditions": "网络条件",
    "deployment.servers[].utilization": "设备当前用途/余量",
    "deployment.servers[].custom_utilization_ratio": "可用余量比例",
    "deployment.cloud_platform_region": "云平台/区域（如适用）",
    "deployment.cloud_platform_region.provider": "云平台厂商",
    "deployment.cloud_platform_region.region": "区域",
    "deployment.cloud_platform_region.instance_family": "实例族",
    "documents.scale_basis": "规模估算口径",
    "documents.update_frequency_details": "混合更新频率说明",
    "workload.fixed_periods": "固定工作时段",
    "workload.peak_hours": "高峰时段",
    "workload.working_days_custom": "自定义工作日说明",
    "budget_preferences.preference_ranking": "质量/成本/延迟/运维偏好排序",
    "sample.analysis_limits": "示例分析文件大小与数量上限",
    "sample.analysis_result_confirmation": "已有分析结果（可选导入）",
    "sample.analysis_result_confirmation.manual_estimate": "已有分析结果手工估算",
    "sample.analysis_result_confirmation.manual_estimate.file_formats": "已有分析-文件格式",
    "sample.analysis_result_confirmation.manual_estimate.languages": "已有分析-语言",
    "sample.analysis_result_confirmation.manual_estimate.scan_ratio": "已有分析-扫描件占比",
    "sample.analysis_result_confirmation.manual_estimate.table_ratio": "已有分析-复杂版面占比",
    "sample.analysis_result_confirmation.manual_estimate.page_count": "已有分析-页数",
    "sample.analysis_result_confirmation.manual_estimate.text_density_chars_per_page": "已有分析-文字密度",
    "sample.analysis_result_confirmation.manual_estimate.failed_file_count": "已有分析-失败文件数",
    "sample.sample_source": "样本来源（本机路径）",
}

FIELD_HINTS: dict[str, str] = {
    "workload.fixed_periods": "时间格式 HH:MM（24 小时制）。结束时间早于开始时间表示跨天，例如 22:00–06:00。",
    "workload.peak_hours": "时间格式 HH:MM（24 小时制）。可直接选择高峰时长，系统会自动计算结束时间；跨天时段同样适用。",
    "workload.working_days_custom": "请用文字说明工作日口径（如大小周、排班制等）。",
    "deployment.servers": "按同型号同配置的服务器分组填写，一组可包含多台设备。不要填写真实主机名或 IP。",
    "deployment.servers[].server_alias": "仅用于区分设备组的别名，请勿填写真实主机名或 IP。",
    "deployment.servers[].count": "这一组中同配置设备的台数。",
    "deployment.servers[].cpu.source": "硬件目录当前为空；如目录中没有所需型号，请选择“自定义填写”。",
    "deployment.servers[].memory_available_gb": "不得大于内存总量；不确定时可选“不确定”，不会被视为全部可用。",
    "deployment.servers[].gpu.mode": "没有 GPU 时选择“无 GPU”；有 GPU 时可按型号分组填写。",
    "deployment.servers[].gpu.cards[].available_memory_gb": "不得大于该组 GPU 总显存；不确定时可选“不确定”。",
    "deployment.servers[].storage_groups[].available_capacity_tb": "不得大于存储总量。",
    "deployment.cloud_platform_region": "仅在选择私有云、公有云、公有模型 API 或混合部署时填写；请勿填写任何密钥或凭证。",
    "deployment.cloud_platform_region.provider": "硬件/云目录当前为空，可直接填写云平台名称。",
    "deployment.cloud_platform_region.region": "可直接填写区域名称。",
    "deployment.cloud_platform_region.instance_family": "可直接填写实例族名称。",
    "sample.sample_source": "仅记录本机文件/目录的只读选择结果，不会上传或读取文档正文。",
    "sample.local_processing_acknowledged": "勾选表示同意仅在本机统计样本，默认零外调。",
    "sample.external_analysis_authorized": "独立授权项，默认关闭；本地处理确认不能替代此项授权。",
    "sample.external_analysis_authorization_details": "请说明允许外发分析的数据类型、目的地与范围。",
    "sample.analysis_limits": "示例分析的文件大小与数量上限由系统配置，不在向导中修改，也不会在页面展示内部参数。",
    "sample.analysis_result_confirmation": "可选：如已有样本分析结果，可在此手工导入；未填写不影响输入保存，失败文件数未知时请留空。",
    "budget_preferences.one_time_budget": "金额按上方所选币种的主单位填写（如人民币为元）；1 万 = 10000。",
    "budget_preferences.monthly_budget": "金额按上方所选币种的主单位填写（如人民币为元）；1 万 = 10000。",
    "documents.update_frequency_details": "仅当更新频率选择“多种频率混合”时填写；每行填写一项说明。",
    "documents.scale_basis": "用于确定按哪种口径估算文档规模；选择“不确定”时无需填写规模范围。",
    "documents.retention_custom_years": "仅当保留期限选择“自定义年限”时填写，请填写确定的年数范围。",
    "workload.custom_answer_length_chars": "仅当回答长度选择“自定义长度”时填写确定的字数范围。",
}

ENVELOPE_LABELS: dict[str, Any] = {
    "assumptions": {
        "label": "补充假设（可选）",
        "hint": "每行一条，最多 50 条，每条不超过 500 字；留空表示没有额外假设。",
    },
    "confidence": {
        "label": "输入置信度",
        "hint": "对当前填写信息整体把握程度的主观评估；未选择时系统默认按“中”处理。",
        "options": [
            {"value": "high", "label": "高"},
            {"value": "medium", "label": "中"},
            {"value": "low", "label": "低"},
        ],
    },
}

DRAFT_STATUS_LABELS: dict[str, str] = {
    "editing": "编辑中",
    "submitting": "提交中",
    "submitted": "已提交",
}

STEP_STATUS_LABELS: dict[str, str] = {
    "complete": "已完成",
    "incomplete": "未完成",
    "invalid": "有错误",
    "pending": "未开始",
}

VALIDATION_STATUS_LABELS: dict[str, str] = {
    "ready": "信息完整，可生成方案",
    "blocked": "存在硬冲突，暂时无法生成方案",
    "incomplete": "信息不完整",
    "invalid": "存在无效填写",
}

TIER_LABELS: dict[str, str] = {
    "economic": "经济型",
    "economical": "经济型",
    "balanced": "均衡型",
    "high_quality": "高质量型",
    "economy": "经济型",
    "high": "高质量型",
}

TIER_STATUS_LABELS: dict[str, str] = {
    "generated": "已生成",
    "not_generated": "未生成",
    "blocked": "被阻塞",
}

SEVERITY_LABELS: dict[str, str] = {
    "low": "低",
    "medium": "中",
    "high": "高",
    "blocker": "阻断",
}

RECOMMENDATION_STATUS_LABELS: dict[str, str] = {
    "recommended": "已生成推荐",
    "partial": "部分方案已生成",
    "no_suitable_solution": "无合适方案",
    "blocked_by_hard_conflict": "存在硬冲突，已阻塞",
    "ok": "已生成推荐",
    "no_solution": "无合适方案",
    "partial": "部分方案已生成",
    "blocked": "被阻塞",
}

CONFIDENCE_LABELS: dict[str, str] = {"high": "高", "medium": "中", "low": "低"}
