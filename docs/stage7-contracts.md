# 阶段 7 契约：PoC 协议、评测集、实测记录与校准映射

本文件是阶段 7 增量契约的字段、口径、版本与扩展点说明。所有模型**纯增量**，不改动阶段 1～6 的任何契约文件；阶段 7 的 schema 版本独立为 `1.0.0`。

## 1. 变更文件与产物

| 文件 | 内容 |
| --- | --- |
| `app/schemas/benchmark.py` | 阶段 7 全部严格版本化模型（`extra="forbid"`、`frozen=True`）、枚举、JSON Schema 导出函数。 |
| `app/services/benchmark_contracts.py` | 协议/评测集/映射/运行记录的结构校验、只读 JSON 加载器、跨文档一致性校验（版本、单位、真值误用、可比性条件）与 `BenchmarkContractError`。 |
| `tests/unit/test_stage7_contracts.py` | 合法、非法、缺失、版本不一致、单位不一致、unknown 与 0/null 区分、只读加载与跨文档拒绝用例（105 条）。 |
| `docs/stage7-contracts.md` | 本文件。 |

未改动 `app/schemas/common.py`、阶段 1～6 的 schema、`scripts/export_contracts.py` 与 `SCHEMA_REGISTRY`；阶段 7 的 `export_*_schema()` 已提供，是否登记入导出注册表由后续集成任务决定。

## 2. 契约 ID 与版本

| 契约 | 模型 | Schema 版本 | `x-schema-version` | 导出函数 | Schema `$id` |
| --- | --- | --- | --- | --- | --- |
| 基准协议 | `BenchmarkProtocol` | `1.0.0` | `1.0.0` | `export_benchmark_protocol_schema()` | `https://rag-planner.local/contracts/benchmark_protocol.schema.json` |
| 评测集 | `EvalSet` / `EvalQuestion` | `1.0.0` | `1.0.0` | `export_eval_set_schema()` | `https://rag-planner.local/contracts/eval_set.schema.json` |
| 运行记录 | `BenchmarkRun` + `RunManifest` 等 | `1.0.0` | `1.0.0` | `export_benchmark_run_schema()` | `https://rag-planner.local/contracts/benchmark_run.schema.json` |
| 映射与校准 | `MetricToEstimateMapping` / `CalibrationRecord` / `CalibrationLedger` | `1.0.0` | `1.0.0` | `export_calibration_schema()` | `https://rag-planner.local/contracts/calibration.schema.json` |

版本口径：

- 每个顶层文档都带 `schema_version: Literal["1.0.0"] = "1.0.0"`，缺失时取默认值，**显式传入其他值即被拒绝**（`ValidationError`）。
- 业务版本与内容版本独立：`protocol_version`、`eval_set_version`、`question_version`、`mapping_version`、`judge_model_version`、`prompt_version` 都是 `VersionString`（`[A-Za-z0-9][A-Za-z0-9_.:+-]{0,127}`）。
- 判等口径见 §4 与 §8：所有跨文档版本/ID/摘要必须逐字相等；单位必须逐字相等。

## 3. unknown / 0 / null 的区分

阶段 7 的“不知道”绝不等同于 0，也不等同于“未提供”。

| 表达 | 模型 | 语义 |
| --- | --- | --- |
| 已测到 0 | `MetricValue(value_status="known", value=0.0, unit=...)` | 合法已知值；`0` 是真实测量结果。 |
| 已测到但无法给出值 / 缺失 | `MetricValue(value_status="unknown", value=None, unit=...)` | `unknown` 必须且只能配 `value=null`；`value_status="unknown"` 且 `value=0` 被拒绝。 |
| 未记录/不适用 | 字段为 `None`（如 `retrieval_latency: null`、`currency: null`） | 表示没有该记录或该字段不适用，不是数值 0，也不是 `unknown`。 |
| 三态未知 | `TriState = true \| false \| "unknown"`（如 `permission_violation`、`gpu_enabled`、`rerank_enabled`、`ConditionCheck.satisfied`） | `"unknown"` 与 `false` 不同；不得把未知当 false 或 true 使用。 |

相关强制规则：

- `EstimateValue`：`value_status="unknown"` 时 `lower`/`upper` 必须为 `null`（用 `0` 作为边界会被拒绝）；`known` 需要 `lower` 且 `lower >= 0`，`upper` 可选但不得小于 `lower`。
- `LatencySummary`：`sample_count == 0` 时 `p50`/`p95` 必须为 `unknown`（不能写 0）；`sample_count > 0` 时 `p50`/`p95` 必须为 `known`；`min ≤ max`、`p50 ≤ p95 ≤ p99`。
- `AggregateMetrics`：`valid_requests == 0` 时 `success_rate` 必须 `unknown`；`total_requests == 0` 时 `invalid_ratio` 必须 `unknown`；有样本时 `success_rate == successful_requests / valid_requests`、`invalid_ratio == invalid_requests / total_requests`（相对误差 `1e-9`）。
- `ThresholdResult`：`observed` 为 `unknown` 时 `outcome` 不得为 `pass`（未知永远不能通过阈值）。
- `DatasetRepresentativeness` / `DesensitizationSpec`：`unknown` 状态不得携带描述/方法等“已知”证据字段，反之已知状态必须带说明。
- `ModelConfig.precision/quantization`、`VectorStoreConfig.distance_metric/hosting`、`DeploymentConfig.deployment_mode`、`RetrievalParams.retrieval_mode` 等字符串枚举显式带 `"unknown"` 取值，与 `null`（未提供）区分。

## 4. BenchmarkProtocol

`BenchmarkProtocol` 是预注册的测量协议，版本由 `protocol_id` + `protocol_version` 标识。

### 4.1 顶层字段

| 字段 | 类型 | 必填 | 口径 |
| --- | --- | --- | --- |
| `schema_version` | `Literal["1.0.0"]` | 默认 | 协议 schema 版本。 |
| `protocol_id` | `ArtifactId` | 是 | 协议稳定标识。 |
| `protocol_version` | `VersionString` | 是 | 协议版本；运行清单必须一致。 |
| `title` / `objective` | 非空文本 ≤200 / ≤2000 | 是 | 目标。 |
| `scope_in` / `scope_out` | 非空文本列表 1..50 / 0..50 | `scope_in` 是 | 范围（纳入 / 排除）。 |
| `created_at` | UTC 时间 | 否 | 预注册时间。 |
| `candidates` | `CandidateConfig` 1..50 | 是 | 候选配置，`candidate_id` 唯一。 |
| `dataset` | `DatasetSpec` | 是 | 评测集版本/来源/代表性。 |
| `environment` | `EnvironmentSpec` | 是 | 硬件/OS/运行时/依赖版本。 |
| `params` | `RetrievalParams` | 是 | Chunk/检索/重排/生成参数。 |
| `load` | `LoadProfile` | 是 | 并发/请求数/预热/持续/超时。 |
| `latency_definitions` | `LatencyDefinitions` | 是 | 首字/完整回答/排队/驻留时延定义。 |
| `metric_definitions` | `MetricDefinitions` | 是 | 检索/答案/成功率/成本指标定义。 |
| `scoring_methods` | `ScoringMethodRecord` 1..20 | 是 | 评分方法（含可选 LLM-as-judge）。 |
| `thresholds` | `PassThresholds` | 是 | 通过阈值/失败条件/无效判定。 |
| `statistics` | `StatisticsPlan` | 是 | 随机种子/重复/汇总与分位口径。 |
| `notes` | 非空文本 0..50 | 否 | 备注。 |

### 4.2 CandidateConfig

| 字段 | 类型 | 口径 |
| --- | --- | --- |
| `candidate_id` / `display_name` | `ArtifactId` / 文本 | 候选标识与显示名。 |
| `measurement_scope` | `end_to_end` \| `retrieval_only` \| `embedding_only` \| `generation_only` | 决定必需组件（见下）。 |
| `generation_model` / `embedding_model` / `reranker_model` | `ModelConfig` \| null | 模型配置。 |
| `vector_store` | `VectorStoreConfig` \| null | 向量库配置。 |
| `deployment` | `DeploymentConfig` | 部署配置。 |
| `notes` | 文本 0..30 | 备注。 |

必需组件：`end_to_end`/`retrieval_only` 需 `embedding_model` + `vector_store`；`end_to_end`/`generation_only` 需 `generation_model`；`embedding_only` 需 `embedding_model`。`reranker_model` 必须搭配 `embedding_model`（`generation_only` 除外）。

- `ModelConfig`：`model_id`、`provider` 必填；`model_version`、`model_family` 可选；`precision ∈ {fp32, fp16, bf16, int8, int4, unknown}`；`quantization ∈ {none, awq, gptq, gguf_q4, gguf_q8, other, unknown}`；`quantization="other"` 必须带 `quantization_detail`，其他非 `unknown` 取值不得带该字段；`context_window_tokens ≥ 1`。
- `VectorStoreConfig`：`store_type` 必填，`store_version`、`index_type` 可选，`distance_metric ∈ {cosine, dot_product, l2, unknown}`，`hosting ∈ {local, self_hosted, managed, unknown}`。
- `DeploymentConfig`：`deployment_mode ∈ {local, self_hosted, private_cloud, public_api, hybrid, unknown}`，`region`、`gpu_enabled`（TriState）、`replicas ≥ 1`、`notes`。

### 4.3 EnvironmentSpec

| 字段 | 类型 | 口径 |
| --- | --- | --- |
| `hardware` | `HardwareSpec` 1..32 | `hardware_id` 唯一；`role ∈ {client, server, gpu, database, other}`；`description` 必填；`cpu_model`/`cpu_cores ≥1`/`memory_gb ≥0`/`gpu_models`/`gpu_count ≥0`，`gpu_count > 0` 时必须有 `gpu_models`。 |
| `os` | 文本 ≤200 | 操作系统及版本。 |
| `runtime` | 文本 ≤200 | 运行时及版本。 |
| `dependencies` | `DependencyVersions` | RootModel：依赖名 → 版本字符串；键匹配 `^[A-Za-z][A-Za-z0-9._-]{0,63}$`，1..200 项，不允许空。 |

### 4.4 RetrievalParams

| 字段 | 约束 |
| --- | --- |
| `chunk_size_tokens` / `chunk_overlap_tokens` | ≥1 / ≥0，且重叠必须小于块大小。 |
| `chunking_method` | 可选文本。 |
| `embedding_dimension` | ≥1。 |
| `retrieval_mode` | `dense` \| `sparse` \| `hybrid` \| `unknown`。 |
| `top_k` / `rerank_top_k` | ≥1；`rerank_top_k ≤ top_k`。 |
| `score_threshold` | 有限数值，可选。 |
| `rerank_enabled` / `filter_before_retrieval` | TriState，默认 `"unknown"`。 |
| `temperature` | 0..2。 |
| `max_output_tokens` | ≥1。 |

### 4.5 LoadProfile

`concurrency ≥1`、`request_count ≥1`、`warmup_requests ≥0`（默认 0）、`measurement_duration_seconds > 0`、`timeout_seconds > 0`、`arrival_pattern ∈ {closed_loop, open_loop, unknown}`、`request_rate_qps > 0`（可选）。

### 4.6 LatencyDefinitions

`unit ∈ {"ms", "s"}`（默认 `"ms"`），`first_token`、`full_answer`、`queue`、`residency` 为必填非空文本（≤600）。四个时延边界的**定义文本**随协议固定；运行记录中的时延单位必须与 `unit` 一致（见 §8.3）。`RawRequestObservation.retrieval_latency`、聚合中的 `retrieval_latency` 同样参与单位一致性校验。

### 4.7 MetricDefinitions 与 ScoringMethodRecord

- `retrieval_metrics`（1..30）：`metric_name ∈ {recall_at_k, precision_at_k, mrr, ndcg_at_k, hit_rate_at_k}`，`definition` 必填，`unit` 固定 `"ratio"`；除 `mrr` 外必须提供 `k ≥ 1`，`mrr` 不得带 `k`；`(metric_name, k)` 在协议内唯一。
- `answer_metrics`（1..30）：`metric_name`（lower_snake）、`definition`、`scoring_method_id` 必须指向协议 `scoring_methods` 中已声明的方法，`unit` 固定 `"ratio"`；`metric_name` 唯一。
- `success_rate`：`definition`、`success_criteria`（1..50 条非空文本）、`unit="ratio"`。
- `cost`：`definition`、`basis ∈ {per_successful_task, per_request, per_month, per_1000_requests}`、`unit` 必须与 `basis` 匹配（`major_currency_per_task` / `major_currency_per_request` / `major_currency_per_month` / `major_currency_per_1000_requests`）、`currency`（`CNY`/`USD`/`OTHER`+`other_text`）、`includes`/`excludes`。
- `ScoringMethodRecord`：`method_id` 唯一，`method_type ∈ {human, domain_expert, rule_based, llm_judge, hybrid}`，`description` 必填，`rubric` 可选。
  - `llm_judge` 必须带 `llm_judge` 配置；`human`/`domain_expert`/`rule_based` 不得带该配置。
  - `LLMJudgeConfig` 必填：`judge_model_id`、`judge_model_version`、`judge_provider`、`prompt_template`（≤8000）、`prompt_version`、`temperature`（0..2）；`max_output_tokens ≥1` 可选。
  - **评审模型不得是被测生成模型**：若 `judge_model_id` 等于任一候选 `generation_model.model_id`，协议结构校验直接拒绝。

### 4.8 PassThresholds

- `pass_criteria`（1..50，`rule_id` 唯一）：`metric_name`、`statistic ∈ {mean, p50, p95, p99, min, max, success_rate, invalid_ratio}`、`comparator ∈ {>=, >, <=, <, ==}`、`threshold` 有限数（`unit="ratio"` 时必须 0..1）、`unit`。
- `failure_conditions`（1..50 非空文本）。
- `invalid_conditions`（1..50，`code` 唯一，匹配 `^[a-z][a-z0-9_]{0,127}$`）：`description`、`max_invalid_ratio` 0..1。
- `unknown_metric_outcome ∈ {fail, invalid}`，默认 `fail`（未知指标不得默认通过）。

### 4.9 StatisticsPlan

`random_seed ≥ 0`（严格整数）、`repeats ≥ 1`、`repeat_aggregation ∈ {mean, median, pooled}`（默认 `mean`）、`percentile_method ∈ {nearest_rank, linear_interpolation}`（默认 `linear_interpolation`）、`confidence_interval ∈ {none, bootstrap, t_student}`（默认 `none`）。

### 4.10 DatasetSpec 与代表性

`eval_set_id`、`eval_set_version`、`source`、`content_digest`（`sha256:<64hex>`，可选，内容的规范 JSON 摘要）、`representativeness`：`{value_status: known|unknown, description, limitations[]}`。`known` 必须有 `description`；`unknown` 必须 `description=null`。

## 5. EvalSet 与 EvalQuestion

### 5.1 EvalSet

| 字段 | 口径 |
| --- | --- |
| `schema_version` | `Literal["1.0.0"]`。 |
| `eval_set_id` / `eval_set_version` | 评测集标识与版本；必须与协议 `dataset` 一致。 |
| `title` / `description` | 标题必填，描述可选。 |
| `source` | `EvalSource`：`source_type ∈ {internal_docs, sme_authored, production_logs_sanitized, public_benchmark, synthetic, other}`、`source_name` 必填、`source_uri`/`collected_at`/`collection_method` 可选。 |
| `desensitization` | `DesensitizationSpec`：`status ∈ {desensitized, partially_desensitized, not_desensitized, not_applicable, unknown}`；`desensitized` 必须带 `method` 与 `reviewed_by`。 |
| `domain_tags` / `languages` | 各 1..50 / 1..20，去重。 |
| `representativeness` | 同 §4.10。 |
| `ground_truth_policy` | `GroundTruthPolicy`：`allowed_origins`（1..3，去重）、`excludes_tested_model_generated_ground_truth` 与 `require_human_review_for_model_assisted` **恒为 true**（传 false 会被拒绝）。 |
| `questions` | 1..5000，`question_id` 唯一；每题 `ground_truth_origin` 必须被 `allowed_origins` 允许。 |
| `created_at` / `notes` | 可选。 |

### 5.2 EvalQuestion

| 字段 | 口径 |
| --- | --- |
| `question_id` / `question_version` | 题目稳定标识与版本。 |
| `question_text` | 非空文本 ≤2000。 |
| `question_type` | `factoid` \| `multi_hop` \| `comparison` \| `summarization` \| `procedure` \| `table_lookup` \| `permission_sensitive` \| `realtime_business` \| `unanswerable` \| `other`。 |
| `expected_document_ids` / `expected_segment_ids` | 应命中文档/片段标识，各自去重；不得与 `flags.forbidden_document_ids` 重叠。 |
| `reference_answer` / `answer_key_points` | 标准答案与要点（`KeyPoint`: `key_point_id` 唯一、`text`、`required` 默认 true、`weight` 0..1）。非 `unanswerable` 题必须有 `reference_answer` 或至少一个要点；`unanswerable` 题不得声明 `expected_document_ids`。 |
| `synonyms` | 同义表达 0..50。 |
| `scoring_rules` | `QuestionScoringRule`：`rule_id` 唯一，`rule_type ∈ {exact_match, contains, regex, numeric_tolerance, key_point_match, rubric, llm_judge, manual, custom}`，`description` 必填，`scoring_method_id` 可选，`parameters` 为有限 JSON 对象或 null。 |
| `flags` | 必填 `EvalQuestionFlags`：`permission_isolation_required`、`authorized_principal_ids`、`unauthorized_principal_ids`、`forbidden_document_ids`、`realtime_business`、`expected_tool_ids`、`requires_human_review`（默认 false/空）。`permission_isolation_required=true` 必须有 `forbidden_document_ids` 或 `unauthorized_principal_ids`；`realtime_business=true` 必须有 `expected_tool_ids`。`permission_sensitive` 题型要求 `permission_isolation_required=true`；`realtime_business` 题型要求 `realtime_business=true`。 |
| `source` | `QuestionSource`：`source_type ∈ {sme, customer, production_log, public_dataset, synthetic, other}`、`source_reference` 必填、`collected_at` 可选。 |
| `desensitization_status` | 同 `DesensitizationSpec.status` 的五个取值。 |
| `ground_truth_origin` | `GroundTruthOrigin`：`human` \| `domain_expert` \| `model_assisted`。 |
| `ground_truth_generator` | `GroundTruthGenerator` 或 null。`model_assisted` 必填，`human`/`domain_expert` 不得携带。 |
| `tags` | 去重，0..50。 |

`GroundTruthGenerator`：`model_id`、`model_version`、`provider`（可选）、`prompt_version`（可选）、`reviewed_by_human` **必须为 true**、`reviewer` 必填。任何未人工复核的模型辅助真值都无法通过结构校验。

### 5.3 拒绝“被测模型生成真值”的误用

两层防线：

1. 结构层：`model_assisted` 真值必须有人工复核的 `GroundTruthGenerator`；协议内置规则禁止被测生成模型充当 LLM judge。
2. 跨文档层：`validate_eval_set_against_protocol(eval_set, protocol)` 把协议所有 `generation_model.model_id` 收集为被测模型集合，若任一题的 `ground_truth_generator.model_id` 命中，抛出 `BenchmarkContractError(code="ground_truth_from_tested_model")`，并指出题号与模型。非被测模型辅助且经人工复核的真值允许。

同函数还校验：`eval_set_id` / `eval_set_version` 必须与协议 `dataset` 相等（`eval_set_id_mismatch` / `eval_set_version_mismatch`）；若协议给出 `dataset.content_digest`，则必须等于 `eval_set_content_digest(eval_set)`（`eval_set_digest_mismatch`）。摘要算法复用 `canonical_json_digest`（UTF-8、键排序、无多余空白、非 ASCII 原样），覆盖 `EvalSet` 的 JSON 表示。

## 6. 运行记录

### 6.1 RunManifest

| 字段 | 口径 |
| --- | --- |
| `schema_version` | `Literal["1.0.0"]`。 |
| `run_id` | 运行标识。 |
| `protocol_id` / `protocol_version` | 必须与协议一致。 |
| `eval_set_id` / `eval_set_version` | 必须与协议 `dataset` 一致。 |
| `eval_set_content_digest` | 可选；若与协议 `dataset.content_digest` 同时存在则必须一致。 |
| `candidate_id` | 必须属于协议 `candidates`。 |
| `origin` | `MeasurementOrigin`：`simulated` \| `external_real`。`is_official_calibration_eligible` 仅 `external_real` 为 true。 |
| `probe_name` / `probe_version` / `executor` | 探针与执行者标识；`probe_name`、`executor` 必填。 |
| `started_at` / `finished_at` | UTC；`finished_at` 不得早于 `started_at`。 |
| `environment` | `EnvironmentSpec`（运行环境快照）。 |
| `random_seed` / `repeats` | 必须与协议 `statistics` 一致（`seed_mismatch` / `repeats_mismatch`）。 |
| `source_versions` | 可选 `SourceVersions`。 |
| `trace_id` | 必须等于运行 `trace_id`。 |
| `notes` | 可选。 |

### 6.2 RawRequestObservation

| 字段 | 口径 |
| --- | --- |
| `observation_id`、`run_id`、`candidate_id`、`question_id` | 关联键；`run_id`/`candidate_id`/`trace_id` 必须与所属运行及 manifest 一致（见 §6.4）。 |
| `repeat_index` ≥1、`request_index` ≥0、`trace_id`、`started_at` | 定位信息。 |
| `queue_latency`、`first_token_latency`、`full_answer_latency`、`residency_latency` | 必填 `MetricValue`，单位 `ms` 或 `s`，同一观测内所有时延（含可选 `retrieval_latency`）必须同一单位。 |
| `retrieval_latency` | 可选 `MetricValue`。 |
| `input_tokens` / `output_tokens` | 可选 `MetricValue`，单位 `tokens`，非负整数。 |
| `outcome` | `success` \| `failure` \| `timeout` \| `error` \| `invalid`。 |
| `valid` | `true` 时 `outcome` 不得为 `invalid`；`false` 时 `outcome` 必须为 `invalid`。 |
| `error_type` / `error_message` | `failure`/`timeout`/`error` 必须带 `error_type`；`success` 不得带二者。 |
| `retrieved_document_ids` / `retrieved_segment_ids` | 去重。 |
| `answer_text` | 可选。 |
| `answer_scores` | `AnswerMetricScore`（`metric_name` 唯一；`score` 为 ratio 的 `MetricValue`；`method_id`、`rationale` 可选）。 |
| `tool_calls` | 去重。 |
| `permission_violation` | TriState，默认 `"unknown"`。 |
| `cost` / `currency` | `cost` 单位 `major` 且必须配显式 `currency`；无 `cost` 时不得带 `currency`。 |

### 6.3 AggregateMetrics 与 InvalidSample

- `SampleCounts`：`total_requests = valid_requests + invalid_requests`；`successful_requests + failed_requests + timeout_requests = valid_requests`；所有计数非负。
- `AggregateMetrics`：`first_token_latency` / `full_answer_latency` 必填 `LatencySummary`；`queue_latency` / `residency_latency` / `retrieval_latency` 可选；`sample_count` 不得超过 `valid_requests`；`retrieval_metrics`（`NamedMetric`，`value` 为 ratio，`(metric_name, k)` 唯一）、`answer_metrics`（`metric_name` 唯一）；`success_rate` / `invalid_ratio` 必填并与计数一致（见 §3）；`failure_rate` 可选 ratio；`throughput` 可选，单位 `requests_per_second`；成本聚合 `cost_per_successful_task`（`major_currency_per_task`）、`cost_per_request`（`major_currency_per_request`）必须与 `currency` 同时出现。
- `InvalidSample`：`invalid_sample_id`、`run_id`、`observation_id`、`rule_code`、`failure_category ∈ {timeout, upstream_error, rate_limited, invalid_response, permission_leak, harness_error, protocol_deviation, other}`、`reason`、`excluded_from_aggregates`（**必须为 true**）、`recorded_at` 可选。无效样本被记录并排除，**不计为 0**。

### 6.4 BenchmarkRun

`run_id` 必须等于 `manifest.run_id`；`trace_id` 必须等于 `manifest.trace_id`；所有观测的 `run_id`/`candidate_id`/`trace_id` 必须与运行/manifest 一致；`observation_id` 唯一。每个 `valid=false` 的观测必须被一条 `InvalidSample` 引用，且 `InvalidSample` 只能引用无效观测（`invalid_sample_id` 唯一，`run_id` 一致）。

`AggregateMetrics.sample_counts` 必须与原始观测逐项精确一致：`total`、`invalid`、`valid`、`successful`、`timeout`、`failed`（`failure` + `error`）均由观测重新计数核对，禁止先写聚合再补原始记录。

`status ∈ {completed, partial, failed, invalid}`，`outcome ∈ {pass, fail, invalid, not_evaluated}`，`threshold_results` 的 `rule_id` 唯一：

- `outcome="pass"`：`threshold_results` 非空且全部 `outcome="pass"`。
- `outcome="fail"`：至少一条 `outcome="fail"`。
- `outcome="invalid"`：`status="invalid"` 或至少一条 `outcome="invalid"`；`status="invalid"` 必须配 `outcome="invalid"`（反之不强制，允许有无效阈值结果但整体判 fail）。
- `outcome="not_evaluated"`：不得携带 `threshold_results`（如 simulated 探针只产原始数据不做正式判定）。

`ThresholdResult`：`observed.unit` 必须等于规则 `unit`；`observed` 为 `unknown` 时不得 `pass`；`observed` 已知且 `outcome ≠ invalid` 时，`outcome` 必须与 `comparator` 对 `threshold` 的比较结果一致；`outcome="invalid"` 必须带 `reason`。

## 7. 显式 MetricToEstimateMapping 与 CalibrationRecord

### 7.1 MetricToEstimateMapping / MetricMappingEntry

| 字段 | 口径 |
| --- | --- |
| `mapping_id` / `mapping_version` | 映射集标识与版本（校准记录必须一致）。 |
| `entries` | 1..200；`entry_id`、`estimate_field`、`(benchmark_metric, aggregate_statistic)` 各自唯一。 |
| `benchmark_metric` | `MetricName`。 |
| `aggregate_statistic` | `mean` \| `p50` \| `p95` \| `p99` \| `min` \| `max` \| `success_rate` \| `value`。 |
| `estimate_field` | 被校准的估算字段路径/名（如 `candidate.full_answer_latency_p95`）。 |
| `estimate_domain` | `latency` \| `cost` \| `throughput` \| `quality` \| `capacity`。 |
| `source_unit` / `estimate_unit` | **必须逐字相等**（拒绝单位换算式隐式替换）；单位须为 lower_snake。 |
| `accepted_origins` | 1..2，去重；**`simulated` 永远不被接受**（传入即结构校验失败），默认仅 `["external_real"]`。 |
| `required_conditions` | `ComparabilityCondition` 0..30：`condition_id` 唯一、`protocol_field_path`（`FieldPath`）、`expected`（有限 JSON 值）、`description` 可选；同一映射条目内 `protocol_field_path` 不重复。 |

### 7.2 CalibrationRecord

| 字段 | 口径 |
| --- | --- |
| `schema_version` | `Literal["1.0.0"]`。 |
| `calibration_id` | 校准记录标识。 |
| `mapping_id` / `mapping_version` / `entry_id` | 指向一次明确映射；`estimate_field` 必须与条目一致。 |
| `run_id` / `trace_id` | 来源运行与追踪标识。 |
| `origin` | `simulated` \| `external_real`。`simulated` 时 **`applied` 必须为 false**。 |
| `previous_estimate` | `EstimateValue`（原估算，单位须等于映射 `estimate_unit`）。 |
| `measured` | `MetricValue`（实测，单位须等于映射 `source_unit`，且等于 `previous_estimate.unit`）。 |
| `condition_checks` | `ConditionCheck` 0..30，`condition_id` 唯一。 |
| `applied` | 是否应用到估算。 |
| `rejection_reason` | `unmet_comparability` \| `simulated_origin` \| `unknown_measurement` \| `failed_run` \| `stale_run` \| `version_mismatch` \| `manual_hold` \| `other` \| null。 |
| `rejection_detail` | 可选说明。 |
| `applied_at` / `new_estimate` | 应用时必填。 |

结构规则：

- `applied=true`：`rejection_reason` 必须为 null；`measured.value_status` 必须 known；`applied_at` 必填；所有 `condition_checks.satisfied` 必须为 `true`；`new_estimate` 必填、`known`、单位等于实测单位、币种等于原估算、且 `lower == upper == measured.value`（直接代入，不做隐式换算；不做置信区间构造）。
- `applied=false`：必须给出 `rejection_reason`，不得带 `new_estimate`；`simulated` 来源只允许 `rejection_reason ∈ {simulated_origin, other}`。
- `previous_estimate.unit` 必须等于 `measured.unit`。
- `unknown` 实测（`value_status="unknown"`）不可能被应用；拒绝时需记录拒绝原因（如 `unknown_measurement`），**不得把它当 0 代入**。

`CalibrationLedger`（schema v1.0.0）：`ledger_id`、`created_at`、可选 `trace_id`、`records`（最多 10000 条，`calibration_id` 唯一）、`notes`。账本只追加；同 `calibration_id` 重复被拒绝。

## 8. 结构校验与只读加载工具

模块：`app/services/benchmark_contracts.py`。错误统一为 `BenchmarkContractError(ValueError)`，带稳定 `code`、`message`、`path`、`issues`。

### 8.1 结构校验入口

| 函数 | 说明 |
| --- | --- |
| `validate_protocol_document(data, source=...)` | 校验协议映射/JSON 文档，返回 `BenchmarkProtocol`；已是模型实例时原样返回。 |
| `validate_eval_set_document(data, source=...)` | 校验评测集，返回 `EvalSet`。 |
| `validate_metric_mapping_document(data, source=...)` | 校验映射集，返回 `MetricToEstimateMapping`。 |
| `validate_run_document(data, source=...)` | 校验运行记录，返回 `BenchmarkRun`。 |
| `validate_calibration_ledger_document(data, source=...)` | 校验校准账本，返回 `CalibrationLedger`。 |

结构校验失败 code：`root_not_object`（不是 JSON 对象）、`schema_validation_failed`（Pydantic 校验失败，`issues` 逐条给出 `字段路径: 原因`）。

### 8.2 只读加载器

`load_protocol(path)`、`load_eval_set(path)`、`load_metric_mapping(path)`、`load_calibration_ledger(path)`：

- **只读**：只做 `stat`/`read_bytes`，不写文件、不改 mtime、不在目录中创建任何文件、不访问网络。
- 单文档字节上限 `DEFAULT_MAX_DOCUMENT_BYTES = 5 MiB`，JSON 嵌套深度上限 `DEFAULT_MAX_DEPTH = 32`，可用关键字参数 `max_bytes` / `max_depth` 覆盖。
- 编码 UTF-8（允许 BOM）；顶层必须是 JSON 对象。
- 重复键、`NaN`/`Infinity`/`-Infinity` 一律拒绝（不做静默覆盖或数值近似）。
- 文件缺失/编码/JSON/大小/深度错误均以 `BenchmarkContractError` 返回，code 如下：

| code | 触发 |
| --- | --- |
| `file_not_found` | 路径不存在 |
| `read_error` | `stat`/读取的 OS 错误 |
| `not_a_file` | 路径是目录等非普通文件 |
| `document_too_large` | 超过 `max_bytes` |
| `invalid_encoding` | 非 UTF-8 |
| `invalid_json` | JSON 语法错误 |
| `duplicate_key` | 对象中出现重复键 |
| `invalid_json_constant` | JSON 中出现 `NaN`/`Infinity` |
| `document_too_deep` | 嵌套超过 `max_depth` |
| `root_not_object` | 顶层不是对象 |
| `schema_validation_failed` | 结构（字段/取值/版本/唯一性/交叉字段）校验失败 |

### 8.3 跨文档校验（版本、单位、真值与可比性）

| 函数 | 校验内容与 code |
| --- | --- |
| `validate_eval_set_against_protocol(eval_set, protocol)` | `eval_set_id_mismatch`、`eval_set_version_mismatch`、`eval_set_digest_mismatch`、`ground_truth_from_tested_model`。 |
| `validate_run_manifest_against_protocol(manifest, protocol)` | `protocol_id_mismatch`、`protocol_version_mismatch`、`eval_set_id_mismatch`、`eval_set_version_mismatch`、`eval_set_digest_mismatch`、`candidate_not_in_protocol`、`seed_mismatch`、`repeats_mismatch`。 |
| `validate_run_against_protocol(run, protocol)` | 上述 manifest 校验 + 每条观测的 `queue_latency`/`first_token_latency`/`full_answer_latency`/`residency_latency`/`retrieval_latency` 与聚合中的时延单位必须等于协议 `latency_definitions.unit`（`unit_mismatch`）。 |
| `resolve_protocol_field(protocol, field_path)` | 在协议的 JSON 表示上按点号与 `[index]` 解析字段，返回 `(found, value)`：字段缺失 `(False, None)` 与字段存在且值为 null `(True, None)` 明确区分；非法路径段抛 `invalid_field_path`。 |
| `evaluate_condition_checks(entry, protocol)` | 逐条求值 `required_conditions`，返回 `ConditionCheck` 列表：相等 `True`、不等 `False`、字段缺失 `"unknown"`（永不当成满足）；布尔与数字严格区分（`true != 1`），JSON 数值 `1 == 1.0`。 |
| `validate_calibration_record_against_mapping(record, mapping, protocol=None)` | `mapping_id_mismatch`、`mapping_version_mismatch`、`entry_not_found`、`estimate_field_mismatch`、`unit_mismatch`、`origin_not_accepted`、`missing_condition_check`（应用记录缺少必需条件检查）、`condition_check_mismatch`（检查的路径/期望/observed/satisfied 与映射或协议求值不一致）、`unmet_comparability`（应用记录存在未满足/未知条件）。传入 `protocol` 时会重新按协议求值并比对。 |
| `validate_calibration_record_against_protocol(record, mapping, protocol)` | 上述组合校验。 |
| `validate_calibration_ledger_against_mapping(ledger, mapping, protocol=None)` | 对账本每条记录执行映射校验。 |

摘要辅助：`eval_set_content_digest(eval_set)`（规范 JSON `sha256:`），`calibration_ledger_digest(ledger)`。

## 9. 扩展点

- **新增字段/模型**：只新增字段或子模型，并用默认值或 `Literal[version]` 保护旧文档；任何不兼容变更必须提升 `schema_version` 并保留旧解析路径，不修改既有字段语义。新增字段名直接进入 `extra="forbid"` 的严格校验，未知字段不会被静默忽略。
- **新增指标**：协议侧在 `RetrievalMetricDefinition`/`AnswerMetricDefinition` 的枚举/结构上扩展；聚合侧在 `AggregateMetrics` 新增可选 `MetricValue`/`NamedMetric` 字段；映射侧新增 `estimate_domain` 或 `aggregate_statistic` 枚举值即可显式建立新映射，不改动校准记录结构。
- **新增测量来源**：`MeasurementOrigin` 目前只有 `simulated`/`external_real`。增加来源（如 `pilot_real`）时必须同步修改 `MetricMappingEntry.accepted_origins` 与 `CalibrationRecord` 的来源门禁及测试，默认仍只接受真实外部实测；任何新增来源都不得让 `simulated` 参与正式校准。
- **新增无效规则/失败类别**：`InvalidCondition.code`、`InvalidSample.rule_code` 使用通用 lower_snake 错误码；`failure_category` 为受控枚举，扩展时同步下游统计。
- **LLM-as-judge**：`LLMJudgeConfig` 已固定模型、版本、提示词模板、提示词版本与温度；如需多次采样或 rubric 版本化，新增可选字段而不改现有字段含义。
- **多币种/单位换算**：当前口径要求同单位直接代入且币种一致。若未来需要换算，应新增显式换算记录（原单位、目标单位、汇率/系数与来源）而不是放宽 `source_unit == estimate_unit`。
- **导出/页面/CLI 集成**：阶段 7 的 `export_*_schema()` 可在后续任务的契约导出注册表中登记；CLI、API、页面与校准裁决逻辑由后续任务在此契约上实现，本任务不修改阶段 1～6 的运行路径。

## 10. 非目标

- 不做协议/评测集/映射的命令行或 HTTP 接口、页面与报告渲染。
- 不实现真实探针执行、结果存储或校准应用逻辑（本任务只提供模型、结构/跨文档校验与只读加载）。
- 不做单位换算、统计重算或阈值判定执行；阈值/计数一致性已在模型内以不变量形式约束。
- 不修改阶段 1～6 的 schema、服务、注册表与测试。
