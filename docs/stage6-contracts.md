# Stage 6 契约增量说明（t1）

本文件记录阶段 6 对既有契约的最小向后兼容增量、版本/公式标识、成本快照格式、
下游接口约定与兼容边界。阶段 6 只新增**可选**字段与新契约，不改动阶段 1–5 的
既有 API、规则引擎、负载估算与推荐闭环；本任务**不修改任何业务服务/推荐逻辑**。

## 1. 变更文件与契约产物

| 类型 | 路径 | 说明 |
| --- | --- | --- |
| 扩展 | `app/schemas/recommendation.py` | `CostEstimate` 新增 10 个可选字段（含 t9 的 `budget_assessments`、t14 的 `unit_request` / `unit_request_basis`）；新增 `CostItem` 等 5 个辅助模型；`Recommendation` 新增可选 `soft_scores` |
| 扩展 | `app/schemas/recommendation_trace.py` | `RecommendationTrace` 新增可选 `soft_scores` |
| 扩展 | `app/schemas/report.py` | `Report` 新增可选 `soft_scores` |
| 新增 | `app/schemas/scoring.py` | 软评分结构、版本化权重常量与解析函数 |
| 新增 | `app/schemas/costing.py` | 不可变成本快照、公式注册表与内置公式定义；预算判定契约 `BudgetStatus` / `BudgetAssessment`（t9 从成本引擎迁入并回填） |
| 新增 | `app/schemas/report_export.py` | 报告导出清单、复算比对结构 |
| 扩展 | `scripts/export_contracts.py` | 注册 `STAGE6_SCHEMA_REGISTRY` 并并入 `ALL_SCHEMA_REGISTRY`（旧 `SCHEMA_REGISTRY` 三名称不变） |
| 生成 | `contracts/*.schema.json` | 重新导出全部契约（见下） |
| 夹具 | `tests/fixtures/stage6/test_only_catalogs/` | 明确标记 TEST-ONLY 的合成价格/硬件目录 |
| 测试 | `tests/unit/test_stage6_contracts.py` | 新增契约/权重/快照/导出/复算测试 |

正式 `catalogs/pricing.yaml` 与 `catalogs/hardware.yaml` **保持 `items: []`**，未写入任何价格。

## 2. 契约 ID 与版本

| 契约名 | `$id` | 版本常量 |
| --- | --- | --- |
| `scoring` | `https://rag-planner.local/contracts/scoring.schema.json` | `SCORING_SCHEMA_VERSION = "1.0.0"` |
| `cost_snapshot` | `https://rag-planner.local/contracts/cost_snapshot.schema.json` | `COST_SNAPSHOT_SCHEMA_VERSION = "1.0.0"` |
| `formula_registry` | `https://rag-planner.local/contracts/formula_registry.schema.json` | `FORMULA_REGISTRY_SCHEMA_VERSION = "1.0.0"` |
| `report_export` | `https://rag-planner.local/contracts/report_export.schema.json` | `REPORT_EXPORT_SCHEMA_VERSION = "1.0.0"` |
| `recompute` | `https://rag-planner.local/contracts/recompute.schema.json` | `RECOMPUTE_SCHEMA_VERSION = "1.0.0"` |

既有 `company_profile` / `recommendation` / `report` / `document_profile` 的 `$id` 与
`SCHEMA_REGISTRY`、`CONTRACT_NAMES` 保持不变；`ALL_CONTRACT_NAMES` 现在为 9 个名称
（4 个既有 + 5 个阶段 6）。

## 3. `CostEstimate` 增量（`app/schemas/recommendation.py`）

### 3.1 既有 17 个字段不变

`status`、`currency`、`one_time`、`monthly`、`price_snapshot_id`、`formula_id`、
`formula_version`、`region`、`tax_basis`、`includes_operations`、`includes_monitoring`、
`includes_manual_review`、`included_categories`、`excluded_categories`、`confidence`、
`assumptions`、`notes` —— 字段名、类型、必填性与既有校验语义均未改变。
**仍然没有 `total` / `total_cost` 字段**（契约测试显式断言 schema 属性不存在）。

既有语义保持：
- `status=unknown` 要求 `one_time` 与 `monthly` 均为 `value_status=unknown` 且边界为 `null`；
- `estimated` / `measured` 要求至少一个周期为 known；
- 区间边界非负、有限、有序，金额以 major 货币单位表达；
- unknown 永不按 0 处理。

### 3.2 新增可选字段（默认均不出现 ⇒ 旧数据反序列化结果不变）

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `tax_inclusion` | `TaxInclusion \| None` | 含税口径：`included` / `excluded` / `unknown` |
| `cost_snapshot_id` | `ArtifactId \| None` | 引用的不可变成本快照 id |
| `exchange_rate` | `ExchangeRateReference \| None` | 汇率引用：`exchange_rate_id`、`base_currency`、`quote_currency`、`rate`（`value_status` + 正数 `rate`/null，`unit="quote_per_base"`）、`effective_date`、`source` |
| `cost_items` | `list[CostItem] \| None`（≤200） | 成本明细项 |
| `annual` | `MoneyRange \| None` | 年化成本区间（与 `currency` 同币种） |
| `unit_task` | `MoneyRange \| None` | 单位成功任务成本区间 |
| `unit_task_basis` | `CostUnitTaskBasis \| None` | 单位任务成本定义与分母：`definition`、`successful_tasks_per_month`（`Quantity`，单位必须为 `successful_tasks_per_month`，known 时必须 > 0）、`assumptions`、`sources` |
| `budget_assessments` | `list[BudgetAssessment]`（≤20，默认 `[]`） | 预算判定结果，由成本引擎在生成成本快照后确定性地回填；旧数据缺省为空列表 |
| `unit_request` | `MoneyRange \| None` | 单位请求成本区间（来自 `CostResult.unit_request`；仅当请求量 `monthly_requests` 可得时产生） |
| `unit_request_basis` | `CostQuantity \| None` | 单位请求成本分母（请求量区间 `monthly_requests`）；与 `unit_request` 对应 |

`CostItem` 字段：`item_id`、`category`（复用 `CostCategory`）、`label`、`amount`（`MoneyRange`）、
`basis`、`assumptions`、`sources`、`confidence`、`catalog_item_id`（可选，追溯目录条目）、
`formula_ref`（可选，`FormulaReference`）。

新增校验（只在提供了扩展字段时生效）：
- `cost_items[].item_id` 唯一；
- `annual` / `unit_task` / `unit_request` / `cost_items[].amount` 的币种必须等于 `CostEstimate.currency`；
- `status=unknown` 时，任何已提供的 `annual` / `unit_task` / `unit_request` / `cost_items[].amount`
  也必须 `value_status=unknown`；
- 提供 `unit_task` 时必须提供 `unit_task_basis`；
- `successful_tasks_per_month.value_status=unknown` 时，`unit_task` 不得为 known；
- `unit_request` 为 known 时必须提供 known 的 `unit_request_basis`，且 basis 的 `lower` / `upper`
  均须 > 0（与成本引擎请求量校验一致；`CostQuantity` 本身仍允许 known 下界为 0）；
- `ExchangeRateValue`：`value_status=unknown` ⇒ `rate=null`；known ⇒ 正数 `rate`。
- `budget_assessments[]`：`budget.amount.currency` 与 `cost.currency` 均须等于 `CostEstimate.currency`；
  `satisfied=True` 仅在 `status=within` 时允许（`exceeds` / `crosses` / `cost_unknown` /
  `budget_unknown` 必须为 `False`）；`overspend_risk` 必须为 `satisfied` 的否定（软上限超支风险保留，
  与 `cost_engine._assess_budget` 的 `overspend_risk = not satisfied` 一致）。

### 3.3 预算判定契约（t9）

- `BudgetStatus`：`within` / `exceeds` / `crosses` / `cost_unknown` / `budget_unknown`。
- `BudgetAssessment`（`StrictModel`，字段不变）：`name`、`period`（`one_time` / `monthly` /
  `annual`）、`is_hard_cap`、`budget`（`MoneyRange`）、`cost`（`MoneyRange`）、`status`、
  `satisfied`、`overspend_risk`、`message`。
- `BudgetStatus` / `BudgetAssessment` 定义在 `app/schemas/costing.py`；`app/services/cost_engine.py`
  从 schema 导入并保持同名 re-export，既有
  `from app.services.cost_engine import BudgetStatus, BudgetAssessment` 不变。
- `calculate_cost` 在生成 `snapshot_id` 与 `CostResult.budgets` 后，把 `budget_assessments` 与
  `cost_snapshot_id` 一起回填进 `CostEstimate`，满足
  `result.estimate.budget_assessments == result.budgets`；同输入 + 同快照结果确定一致。
  硬上限仅在成本上限明确 ≤ 预算下限时为 `within/satisfied=True`；成本未知或预算未知保持
  `satisfied=False`、`overspend_risk=True`，unknown 永不视为 0 或已满足。

### 3.4 单位请求成本与单位任务成本边界（t14）

- `CostQuantity` 定义在 `app/schemas/costing.py`（字段、校验与 `known` / `unknown` 类方法不变，
  `StrictModel`）；`app/services/cost_engine.py` 从 schema 导入并保留同名 re-export，
  既有 `from app.services.cost_engine import CostQuantity` 不变。
- `calculate_cost` 构造 `CostEstimate` 时传入 `unit_request=unit_request`、
  `unit_request_basis=request.monthly_requests`，因此 `result.estimate.unit_request ==
  result.unit_request`、`result.estimate.unit_request_basis == result.unit_request_basis`。
- `unit_request` 仅当请求量 `monthly_requests` 可得时产生：请求量 unknown 时 `unit_request`
  为 `value_status=unknown`（basis 保留 unknown 请求量并列入 `unit-request-basis` 缺失项）；
  未提供 `monthly_requests` 时 `unit_request` 与 `unit_request_basis` 均为 `null`（未估算）。
  `status=unknown` 时即使请求量 known，`unit_request` 仍为 unknown。
- `unit_task` 需显式提供 `successful_tasks_per_month`（`CostUnitTaskBasis`）才能计算；
  本阶段 profile / wizard 未提供该输入，主链路 `unit_task_basis=None`，`unit_task` 保持
  `null`（未估算，不传 unknown basis，避免给缺失项增加 `unit-task-basis` 把 complete 降为
  partial）；直接调用 `cost_engine.calculate_cost` 并显式传入 basis 时可计算。

`cost_items` / `annual` / `unit_task` 都是**区间**，不引入合计字段；求和/年化/单位成本由
公式注册表中的版本化公式与成本引擎计算，unknown 输入得到 unknown 输出。

## 4. 软评分与权重方案（`app/schemas/scoring.py`）

### 4.1 版本常量

- `SCORING_SCHEMA_VERSION = "1.0.0"`
- `WEIGHT_SCHEME_ID = "preference_rank_weight_scheme"`，`WEIGHT_SCHEME_VERSION = "1.0.0"`
- `SCORING_FORMULA_ID = "preference_weighted_score"`，`SCORING_FORMULA_VERSION = "1.0.0"`
- 维度：`quality`、`cost`、`latency`、`ops_simplicity`（复用 `PreferenceDimension`）

### 4.2 权重规则

- 用户偏好完整排序（4 个维度全部给出且不重复）rank 1..4 → `RANK_WEIGHTS = (0.4, 0.3, 0.2, 0.1)`，
  即第 1 名权重 0.4、第 2 名 0.3、第 3 名 0.2、第 4 名 0.1；`RANK_WEIGHT_BY_RANK` 提供查表。
- 偏好未知（无排序）→ `UNKNOWN_PREFERENCE_WEIGHTS = {四维各 0.25}`。
- 公开函数 `preference_weights(order, value_status)` 实现上述解析；known 但排序不完整/重复/缺维
  抛 `ValueError`；unknown 但携带排序也抛 `ValueError`。

### 4.3 结构

`SoftScoreDimension`（每维一条）：
`dimension`、`value_status`、`score`（0..1 或 `null`）、`weight`（0..1）、`basis`、
`assumptions`、`sources`、`confidence`。

`SoftScoreProfile`（每个主体一份）：
- `subject_id`、`subject_type`（`candidate` / `solution` / `tier`）
- `scoring_version = "1.0.0"`、`weight_scheme_id`、`weight_scheme_version`
- `preference_order`（四维排序；`null` 表示未知偏好）
- `dimensions`（恰好 4 条，四维各一次）
- `weighted_score`（0..1 或 `null`）
- `value_status`、`confidence`、`assumptions`、`notes`、`tie_break_key`（可选稳定排序键）

校验语义：
- 每维 `weight` 必须与权重方案一致（与 `preference_order` 对应的名次权重，或未知偏好时的 0.25），
  容差 `WEIGHT_TOLERANCE = 1e-9`；
- known 维度必须有 0..1 的 `score`，且至少有一条 `sources`；unknown 维度必须 `score=null`；
- **任一维度 unknown ⇒ 该 profile 的 `value_status` 必须为 `unknown` 且 `weighted_score=null`**
  （unknown 不得写成 0，也不得给出已知加权分）；
- 四维全 known ⇒ `value_status=known`，`weighted_score` 必填且等于 `sum(score_i * weight_i)`，
  容差 `SCORE_TOLERANCE = 1e-6`。

下游软排序约定（t4/展示层实现）：先按硬约束可行性分组，再按 `weighted_score` 降序排列；
`value_status=unknown` 的 profile 不参与数值排序且不得当作 0 分；同分时可用
`tie_break_key` 做稳定排序。软评分不改变硬性冲突排除与三档可行性结论。

### 4.4 既有模型的增量

- `Recommendation.soft_scores: list[SoftScoreProfile] = []`（≤100，`(subject_type, subject_id)` 不重复）
- `RecommendationTrace.soft_scores: tuple[SoftScoreProfile, ...] = ()`（同上唯一）
- `Report.soft_scores: list[SoftScoreProfile] = []`（≤100，同上唯一）

三者均为可选默认空，不改变阶段 1–5 的旧数据构造与既有测试。

## 5. 不可变成本快照（`app/schemas/costing.py`）

### 5.1 `CostSnapshot` 字段

```
snapshot_id            ArtifactId
schema_version         "1.0.0"
created_at             UtcDatetime
source_versions        dict[str, VersionString]（非空）
trace_id               TraceId | null
origin                 "production" | "test_only"（默认 production）
assumptions            string[]
confidence             low | medium | high
digest_algorithm       "sha256_canonical_json"
content_digest         Digest  # 对 canonical JSON(content) 的 SHA-256
content                CostSnapshotContent
```

`CostSnapshotContent`（与快照同样 `frozen=True`、`extra=forbid`）：
`catalog_snapshot_id`、`catalog_content_digest`（可选）、`pricing_catalog_version`、
`hardware_catalog_version`、`pricing_items`（`PricingCatalogItem[]`）、
`hardware_items`（`HardwareCatalogItem[]`）、`exchange_rates`（`ExchangeRateReference[]`）、
`formulas`（`FormulaReference[]`）。

- 模型全部 `frozen=True`（字段不可再赋值），`content_digest` 在加载/构造时重算校验，
  内容被篡改即 `ValidationError`；`ensure_unique` 保证条目 id、汇率 id、公式 id+version 唯一。
- 摘要算法：`sha256:<hex>` = SHA-256(canonical JSON)，与既有 `canonical_json_digest` 一致。
- **测试夹具隔离**：`origin=production` 时，任何 `source_url` 同时包含 `example.invalid`
  与 `test-only` 的定价/硬件条目都会被拒绝；合成价格只能以 `origin=test_only` 进入快照。
- 便捷函数：`is_test_only_catalog_item(item)`、`cost_snapshot_content_digest(content)`、
  `build_cost_snapshot(content, snapshot_id=..., created_at=..., source_versions=..., confidence=...,
  trace_id=None, origin=..., assumptions=())`（自动计算 `content_digest`）。
- unknown 价格/规格在 `pricing_items` / `hardware_items` 中保持 unknown（null），不置 0。

典型内容示例（节选）：

```json
{
  "snapshot_id": "cost-snap-1",
  "schema_version": "1.0.0",
  "origin": "test_only",
  "digest_algorithm": "sha256_canonical_json",
  "content_digest": "sha256:…",
  "content": {
    "catalog_snapshot_id": "catalog-snap-1",
    "pricing_catalog_version": "9.9.9-test",
    "hardware_catalog_version": "9.9.9-test",
    "pricing_items": [
      {
        "id": "stage6-test-llm-tokens",
        "price": {"status": "known", "lower": 2.0, "upper": 4.0}
      }
    ],
    "hardware_items": [],
    "exchange_rates": [],
    "formulas": [{"formula_id": "unit_task_cost", "formula_version": "1.0.0"}]
  }
}
```

（示例为说明格式的节选，实际条目还包含目录 envelope 的必填字段。）

## 6. 公式注册表（`formula_registry`）

`FormulaRegistry`：`registry_id`、`schema_version="1.0.0"`、`registry_version`、
`formulas`（1..100 条，`(formula_id, formula_version)` 唯一，frozen）。提供 `get(id, version)`。

`FormulaDefinition`（frozen）字段：`formula_id`、`formula_version`、`title`、`description`、
`expression`、`inputs`（`name`/`description`/`unit`/`required`）、`outputs`（`name`/`description`/`unit`）、
`assumptions`、`unknown_policy`（必填非空文本）、`deterministic=True`、`source`（可选）。

内置注册表 `default_formula_registry()`：`registry_id="stage6_formulas"`，
`registry_version="1.0.0"`，包含：

| formula_id | version | 表达式（摘要） |
| --- | --- | --- |
| `preference_weighted_score` | `1.0.0` | `Σ score_i * weight_i`（四维，权重方案见 §4） |
| `hardware_depreciation` | `1.0.0` | `purchase_price / useful_life_years` |
| `energy_cost` | `1.0.0` | `power_watts / 1000 * hours_per_year * electricity_price_per_kwh` |
| `currency_conversion` | `1.0.0` | `amount * rate`（`quote_per_base`，无隐式汇率） |
| `annual_cost_aggregation` | `1.0.0` | `annual = one_time + monthly * 12` |
| `unit_task_cost` | `1.0.0` | `annual / (successful_tasks_per_month * 12)` |

所有公式的 `unknown_policy` 明确：任何必填输入 unknown ⇒ 输出 unknown（null 边界），
绝不默认、绝不按 0；公式均确定性、版本锁定。年化/单位成本/折旧/能耗/汇率换算的具体实现由
t2 成本引擎按这些 id+version 产出，并在 `CostEstimate.formula_id` / 快照 `formulas` 中引用。

## 7. 报告导出清单与复算比对（`report_export` / `recompute`）

### 7.1 `ReportExportManifest`（frozen，导出文件旁的 sidecar 记录）

| 字段 | 说明 |
| --- | --- |
| `manifest_version` | `"1.0.0"` |
| `export_id`、`report_id`、`recommendation_id`、`trace_id` | 导出与来源标识 |
| `report_schema_id` | 固定 `https://rag-planner.local/contracts/report.schema.json` |
| `report_schema_version` | 报告契约版本（如 `1.0.0`） |
| `format` | `json` / `html` |
| `media_type` | `application/json; charset=utf-8`（json）或 `text/html; charset=utf-8`（html） |
| `filename` | 纯文件名（不含 `/`、`\`、`..`、不以 `.` 开头），扩展名必须与格式一致（`.json` / `.html`） |
| `created_at` | UTC 时间戳 |
| `encoding` | `utf-8` |
| `report_digest` | 报告对象 canonical JSON 的 SHA-256 |
| `artifact_digest` | 导出文件**实际字节**的 SHA-256 |
| `byte_size` | 导出文件实际字节数（≥0） |
| `source_versions` | 来源版本（非空） |
| `cost_snapshot_id` / `cost_snapshot_digest` / `price_snapshot_id` | 成本/价格快照引用；`cost_snapshot_digest` 存在时必须有 `cost_snapshot_id` |
| `formula_refs` | 使用的公式 id+version（不重复） |
| `weight_scheme_version` / `scoring_version` | 软评分版本引用 |
| `test_only` | 默认 `false`；夹具导出置 `true` |
| `assumptions` | 说明列表 |

导出约定：
- **JSON 导出**：文件内容就是 canonical `Report` JSON 本身，可直接用 `report.schema.json` 校验；
  不额外包信封。
- **HTML 导出**：单文件 HTML，用户文本必须转义（`ReportDisplay.html_escape_required=True`），
  可内嵌报告数据但不得注入未转义的用户 HTML。
- 清单始终作为**独立 sidecar 文件**保存，绝不嵌入其所描述的文件内部，因此
  `artifact_digest` 不存在自引用问题。
- 清单校验：`format=json` ⇒ `media_type` 为 JSON 类型且 `filename` 以 `.json` 结尾；
  `format=html` ⇒ `media_type` 为 HTML 类型且 `filename` 以 `.html` 结尾。

### 7.2 `RecomputeComparison`（frozen）

| 字段 | 说明 |
| --- | --- |
| `comparison_version` | `"1.0.0"` |
| `status` | `matched` / `mismatched` |
| `report_id`、`recommendation_id`、`trace_id` | 被比对报告标识 |
| `report_digest` | 原始报告 canonical JSON 摘要 |
| `recomputed_digest` | 复算报告 canonical JSON 摘要 |
| `compared_field_count` | 参与比较的字段数（≥0） |
| `compared_paths` | 参与比较的字段路径（≤2000） |
| `ignored_fields` | 忽略的易变字段及原因：`path`、`reason` |
| `differences` | 结构化差异列表 |
| `formula_refs`、`cost_snapshot_id`、`weight_scheme_version`、`scoring_version`、`test_only` | 追踪引用 |

`RecomputeDifference`：`path`、`expected`、`actual`（JSON 值或 null）、`kind`
（`value_mismatch` / `missing_in_recomputed` / `unexpected_in_recomputed`）、`message`（可选）。

校验：`matched` 必须 `differences=[]`；`mismatched` 必须至少有一条差异。忽略的易变字段
（例如导出/生成时间戳）必须逐条列入 `ignored_fields` 并说明原因，不得静默跳过。

### 7.3 下游接口约定

- **t2（成本计算复算/公式）**：按 §6 的公式 id+version 计算 `annual` / `unit_task` / `cost_items`，
  产出 `CostSnapshot`（夹具用 `origin=test_only`，正式数据用 `origin=production`）并回填
  `CostEstimate.cost_snapshot_id` 等字段；unknown 输入 ⇒ unknown 输出。
- **t3（软评分/偏好/三档方案）**：用 `SoftScoreProfile` 产出四维分与加权分，权重只能用
  `preference_weights` / 版本常量解析；偏好未知时四维各 0.25；任一维 unknown ⇒ 聚合 unknown、
  `weighted_score=null`；把 profiles 放入 `Recommendation.soft_scores`、`RecommendationTrace.soft_scores`、
  `Report.soft_scores`。
- **t4（报告/展示/向导结果页）**：读取 `Report.soft_scores`、`CostEstimate` 新字段与
  `cost_snapshot_id` 展示；未提供字段按缺省（`None`/`[]`）处理。
- **t5（导出/复算/固定 CLI）**：按 §7 生成 manifest sidecar；JSON 导出为纯 `Report` JSON；
  HTML 转义用户文本；固定 CLI 复算后输出 `RecomputeComparison`，忽略字段必须显式登记。
- **CLI 复算固定规则**：同一输入、同一 catalog/rule/formula/scoring 版本、同一成本快照 ⇒ 复算报告
  除显式列出的易变字段外逐字段一致；任何不一致必须出现在 `differences` 且落为 `mismatched`。
- **测试夹具**：仅从 `tests/fixtures/stage6/test_only_catalogs` 根加载（`load_pricing_catalog` /
  `load_hardware_catalog` / `load_catalogs` 均支持 `root=`），条目 `source_url` 以
  `https://example.invalid/test-only/...` 标记；不得复制进正式 `catalogs/`。

## 8. 兼容性说明

- 旧 `CostEstimate` 数据（仅 17 字段）与旧 `Recommendation` / `RecommendationTrace` / `Report`
  数据仍可校验并序列化；新字段默认 `None` / `[]`，不会出现在缺省 dump 中。
- 不新增 `total` / `total_cost`；`contracts/recommendation.schema.json` 与
  `contracts/report.schema.json` 的 `CostEstimate` 定义仅增加可选属性。
- 既有 schema 文件按新模型重新导出：`recommendation` 与 `report` 新增了可选字段定义及
  `scoring` 相关 `$defs`，其余既有必填约束不变；契约测试（含字段集合/`total` 否定断言）全部通过。
- `SCHEMA_REGISTRY` 仍只含 `company_profile` / `recommendation` / `report` 三个名称；
  `CONTRACT_NAMES` 长度与顺序不变；阶段 6 名称只出现在 `ALL_CONTRACT_NAMES`。
- 未改动任何业务服务、推荐逻辑、规则引擎、负载估算或既有 API 路由。

## 9. 验证命令与结果（t1）

```powershell
.venv\Scripts\python.exe scripts\export_contracts.py --contract all
.venv\Scripts\python.exe scripts\export_contracts.py --contract all --check
.venv\Scripts\python.exe -m pytest tests\unit\test_stage6_contracts.py -q
.venv\Scripts\python.exe -m pytest tests\contracts tests\unit -q
```

- 导出 `--contract all`：写入 9 个 schema 文件（含 5 个新文件）。
- `--contract all --check`：全部 OK。
- 新测试：21 passed。
- 契约 + 单元测试：1163 passed（既有）+ 21 passed（新增），无失败。
