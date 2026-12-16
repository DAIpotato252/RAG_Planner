# 标准企业案例库（T6）

本目录保存 RAG_Planner 的 10 个标准企业案例（共 11 个变体），分为定义文件与期望文件两侧：

```text
cases/
├── definitions/<case_id>.json   # 输入：CaseDefinition（含 1 个或 2 个变体的 CompanyProfile）
└── expected/<case_id>.json      # 期望：CaseExpected（硬断言、软偏好、数值容差）
```

所有文件为固定版本 `1.0.0`，固定 `created_at = 2026-12-15T00:00:00Z`，全部为合成数据，不含密钥、真实企业数据或敏感信息。

- 契约模型：`app/schemas/cases.py`（`CaseDefinition` / `CaseExpected` / `CaseBundle` / `HardAssertions` / `SoftPreferences` / `NumericTolerance` 等）
- 加载器：`app/services/case_loader.py`

## 加载 API

| 函数 | 说明 |
| --- | --- |
| `load_case_bundles(root=None) -> list[CaseBundle]` | 按固定 10 个案例 id 的顺序加载并连接两侧文件；任何缺失、未知文件、schema 错误、id/version/变体不一致或引用不存在都抛出 `CaseLoadError` |
| `load_case_bundle(case_id, root=None) -> CaseBundle` | 加载单个案例；`case_id` 必须在固定目录中 |
| `load_case_definitions(root=None) -> list[CaseDefinition]` | 只加载定义侧并校验 |
| `load_case_definition(case_id, root=None) -> CaseDefinition` | 加载单个定义 |
| `load_case_expectations(root=None) -> list[CaseExpected]` | 只加载期望侧并校验 |
| `load_case_expected(case_id, root=None) -> CaseExpected` | 加载单个期望 |
| `case_ids() -> tuple[str, ...]` | 固定 10 个案例 id |
| `expected_variant_ids(case_id) -> tuple[str, ...]` | 该案例的固定变体 id 序列 |

`root` 默认是项目根目录；路径固定解析为 `<root>/cases/definitions` 与 `<root>/cases/expected`。JSON 解析拒绝重复键与非有限数字（`NaN` / `Infinity`）。

`CaseBundle.variant(variant_id="default")` 返回连接后的 `ResolvedCaseVariant`：
`variant_id`、`scenario`、`description`、`input`（运行时 `CompanyProfile` 实例）、`hard_assertions`、`soft_preferences`（可为 `null`）、`soft_preferences_absent_reason`、`numeric_tolerance`。

加载时进行以下交叉校验（均失败即 `CaseLoadError`）：

1. 目录中必须恰好是固定 10 个案例文件（定义与期望各 10 个），文件名必须等于 `id`。
2. 定义与期望的 `id`、`version`、`description` 必须一致；两侧变体 id 序列必须一致；每个变体的 `description` 必须一致；变体必须与固定变体表（第 10 个案例为两个变体）一致。
3. 每个 `input` 必须通过 `CompanyProfile.model_validate`（Pydantic，加载器执行）；测试同时用 `contracts/company_profile.schema.json` 的 JSON Schema Draft 2020-12 校验全部案例输入（双向校验）；`CompanyProfile` 内拒绝未知字段。
4. `required_rule_triggers` 的 `rule_id` 必须存在于 `rules/constraints.yaml` 或 `rules/recommendations.yaml`，且声明的 `rule_version` 与目录版本完全一致；`forbidden_rule_ids` 必须存在于规则目录。
5. `required_confirmation_codes` 必须属于 T2 确认 code 目录（`app.schemas.field_specs.CONFIRMATION_CODES`）。
6. 架构、组件、能力、风险码、排除原因码均由枚举约束，非法值在 Pydantic 层即被拒绝。
7. `soft_preferences.preferred_architecture_order` 与 `hard_assertions.forbidden_architectures` 不得相交。

## 10 个案例与 11 个变体

| 案例 id | 变体 id | 场景 code | 期望结论 |
| --- | --- | --- | --- |
| `case_01_low_risk_low_load_low_budget` | `default` | `low_risk_low_load_low_budget` | 有可行方案（`recommended`/`partial`），倾向轻量 API |
| `case_02_no_egress_no_gpu` | `default` | `no_egress_no_gpu` | 无合适方案（`no_suitable_solution`/`blocked_by_hard_conflict`），排除全部架构 |
| `case_03_single_gpu_private` | `default` | `single_gpu_private` | 私有单机 GPU 可行方案，排除公共 API 与外发架构 |
| `case_04_scanned_documents` | `default` | `scanned_documents` | 必须出现 `ocr_quality` 风险与缺失信息，不伪造 OCR 能力 |
| `case_05_department_acl` | `default` | `department_acl` | 触发 `require_acl_prefilter`，要求检索前 ACL 能力/组件 |
| `case_06_high_concurrency_service` | `default` | `high_concurrency_service` | 必须为分布式架构并提供横向扩展能力，单机方案不得判为满足 |
| `case_07_realtime_business_tools` | `default` | `realtime_business_tools` | 触发 `require_business_tool_for_realtime_order`，要求业务工具组件 |
| `case_08_high_risk_audit_human_review` | `default` | `high_risk_audit_human_review` | 同时要求引用/审计/人工复核能力并触发高风险保障规则 |
| `case_09_unknown_boundary_public_api` | `default` | `unknown_boundary_public_api` | 非硬冲突：必须出现 `unknown_data_boundary_public_api_confirmation`，禁止公共 API 方案 |
| `case_10_hard_budget_or_missing_info` | `hard_budget_no_candidate` | `hard_budget_no_candidate` | 无合适方案，给出解除条件，不伪造金额，成本保持 unknown |
| `case_10_hard_budget_or_missing_info` | `severe_missing_information` | `severe_missing_information` | 只允许 `partial`/`no_suitable_solution`，置信度不超过 `low`，必须列出缺失信息 |

## 断言语义

`hard_assertions`（任一不满足即案例回归失败）：

| 字段 | 含义 |
| --- | --- |
| `allowed_statuses` | `Recommendation.status` 允许的集合；`recommended`/`partial` 都表示存在生成档 |
| `forbidden_architectures` / `forbidden_components` | 不得出现在任何生成档（`status == "generated"`）中 |
| `required_architecture_any_of` | 每个内层组至少有一个架构被某一生成档使用 |
| `required_capabilities` / `required_capability_any_of` | 每个生成档的架构 + 附加能力必须提供这些能力；`any_of` 组至少一个 |
| `required_components` | 每个生成档必须包含的组件 |
| `required_rule_triggers` | 规则必须对该输入触发；`evidence` 声明必须能看到规则引用的输出通道：`excluded_options`、`no_solution_reasons`、`risk_rule_refs` |
| `forbidden_rule_ids` | 这些规则不得对该输入触发 |
| `required_confirmation_codes` | 必须出现在推荐结果的 `required_confirmations` 中 |
| `required_risk_codes` | 必须出现在推荐结果的 `risks` 中 |
| `required_exclusion_reason_codes` | 必须出现在 `excluded_options` 中 |
| `cost_unknown_required` | 至少一个生成档的成本估算 `status == "unknown"`（金额保持 unknown，不落 0） |
| `require_missing_information` | `missing_information` 必须非空 |
| `require_unlock_conditions` | `no_solution.unlock_conditions` 非空（或 `partial` 时生成档携带解除条件） |
| `max_confidence` | 推荐结果置信度不得高于该值（`low < medium < high`） |

`soft_preferences`（仅在 `numeric_tolerance` 内允许偏离）：

- `preferred_tier_order`：三档的偏好顺序；
- `preferred_architecture_order`：期望的架构优先顺序；
- `dimension_weights`：质量/成本/延迟/运维简单性四个维度的权重，所列维度权重之和必须为 1；
- `rationale`：中文理由。
- 确定无解或信息严重不足、没有有意义排序的案例中 `soft_preferences` 为 `null`，此时必须给出 `soft_preferences_absent_reason`，且 `numeric_tolerance` 仍然保留。

`numeric_tolerance`（所有案例必填、非空）：

- `semantics = "abs_diff_le_max_absolute_or_relative_times_expected"`：观测值 `x` 相对期望值 `e` 满足 `|x - e| <= max(absolute, relative * |e|)` 时视为在容差内；
- `relative` 为无量纲比例，取值 `[0, 1]`；`absolute` 使用该指标的 `unit`；两者均有限、非负、不得同时为 0；
- `metric` → `unit` 固定映射：`dimension_weight_ratio` → `ratio`、`weighted_score_points` → `score_points`、`rank_position` → `rank_positions`、`cost_one_time_major_units` / `cost_monthly_major_units` → `major_currency_units`（主币种单位）。
- 不得出现负数、`NaN`/`Inf`、重复指标或空规则集。

## 元数据约束

- `id` 匹配 `case_XX_name`，`version` 为语义化版本且定义/期望一致，`schema_version` 固定 `"1.0.0"`，`created_at` 为 UTC 时间。
- `source_versions` 为固定来源版本映射；`assumptions` 为中文说明；`confidence` 属于 `low`/`medium`/`high`。
- 定义/期望模型均 `extra="forbid"`：未知字段、未知枚举被拒绝。
