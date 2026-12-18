# 阶段 7 基准命令行：`python -m app.cli.benchmark`

本文件说明阶段 7 基准 CLI 的子命令、退出码、默认安全边界、默认零网络行为与负控约定。CLI 只编排阶段 7 已有服务：`benchmark_contracts`（契约加载与跨文档校验）、`benchmark_runner`（受控执行与外部结果导入）、`benchmark_store`（不可覆盖记录）、`benchmark_adapters`（适配器边界与导入文档校验）、`benchmark_metrics`（聚合/判定/可比性）、`benchmark_calibration`（合格实测校准与报告复算）。

默认行为：**零外网、零付费调用**。未显式要求时只使用本地确定性模拟适配器（`SimulatedAdapter`），模拟结果始终标记 `origin=simulated`、`simulated=true`，并在输出中附带 `simulated_notice`，永不参与正式校准。

## 1. 入口与退出码

```powershell
.venv\Scripts\python.exe -X utf8 -m app.cli.benchmark <command> [options]
```

- 成功输出：单行 JSON 到 stdout（结构化结果）。
- 失败输出：单行 JSON 到 stderr，形如 `{"error": {"code", "message", ...}}`；消息与路径经 `redact_sensitive_text` 脱敏（本地路径显示为 `[redacted_path]`），不包含答案正文、密钥、Cookie。
- `--db-path` 缺省时沿用项目配置的默认数据库路径；测试请显式传入临时路径。

| 退出码 | 含义 |
| --- | --- |
| `0` | 校验通过 / 运行完成且判定 `pass` / 导入成功且判定 `pass` / 两次运行可比 / 校准已应用（`status=calibrated`）。 |
| `1` | 运行非 `complete`（`partial` 等）、仅测子集（`question_subset`）、判定非 `pass`、两次运行不可比、校准结果为 `needs_new_test`。 |
| `2` | 用法错误（argparse）、文件/JSON/契约校验失败、执行/导入/校准结构性错误、未知 run/trace。 |

## 2. 子命令

| 子命令 | 用途 | 主要参数 |
| --- | --- | --- |
| `validate-protocol` | 严格校验协议 JSON 文件 | `--protocol` |
| `validate-eval-set` | 校验评测集；可选对协议做身份/摘要/真值误用校验 | `--eval-set`，可选 `--protocol` |
| `run` | 受控执行本地模拟探针（默认）或外部适配器（默认拒绝） | `--protocol`、`--eval-set`、`--db-path`、`--run-id`、`--trace-id`、`--candidate-id`、`--question-id`（可重复）、`--seed`、`--known-source-id`、`--relevance-field`、限制与费用参数 |
| `import` | 导入外部真实/模拟测量结果文档（严格校验，零网络） | `--protocol`、`--eval-set`、`--document`、`--db-path`、`--run-id`、`--price-snapshot`、`--known-source-id`、`--relevance-field` |
| `query-run` | 按 `--run-id` 或 `--trace-id` 查询运行、聚合、观测摘要与事件 | `--run-id` / `--trace-id`（互斥必填）、`--db-path` |
| `compare` | 检查两次运行是否可比 | `--run-id-a`、`--run-id-b`、`--db-path` |
| `calibrate` | 用合格真实实测运行生成新校准版本并复算推荐/报告 | `--mapping`、`--protocol`、`--run-id`、`--baseline-report-id`、`--baseline-estimates`，可选 `--eval-set`、`--target-template-id`、`--score-targets`（内联 JSON 或文件）、`--created-at`、`--require-finished-after`、`--version-id`、`--db-path` |

## 3. `run` 的边界与费用

`run` 始终显式构造 `ExecutionLimits` 并交给执行器强制：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--max-requests` | 计划请求数（所选题目数 × repeats + warmup） | 含 warmup 的总调用上限。 |
| `--max-concurrency` | 协议 `load.concurrency` | 实际并发取 `min(协议并发, 该值)`，不会放大协议并发。 |
| `--max-duration-seconds` | 60 | 墙上时钟上限，超时后停止新提交，已提交请求由执行器按超时记录，未完成记为 `partial`。 |
| `--max-cost` | 不设 | 需同时提供 `--price-snapshot`；达到上限后停止提交，未完成记为 `partial`，`limit_reasons` 含 `max_cost_reached`。 |
| `--price-snapshot` | 不设 | `PriceSnapshot` JSON 文件（币种、计价单位、单价表）。无价格快照时成本字段为 `null`，不会伪造为 0。 |
| `--timeout-seconds` | 协议 `load.timeout_seconds` | 单请求超时；超时请求保留为 `outcome=timeout`。 |

安全/硬上限：

- 安全默认：`max_requests ≤ 25`、有效并发 `≤ 2`、时长 `≤ 60s`。超出任一项必须显式加 `--allow-high-load`，否则退出码 2，错误码 `high_load_requires_flag`。
- `--allow-high-load` 必须同时给出 `--max-cost`，否则错误码 `max_cost_required_for_high_load`。
- 给出 `--max-cost` 却未给 `--price-snapshot`：`price_snapshot_required_for_cost_limit`。
- 硬上限：`max_requests ≤ 200`、有效并发 `≤ 8`、时长 `≤ 600s`；超出即 `limit_exceeds_hard_cap`。
- 以上任一错误都发生在创建 run 之前，数据库不会留下运行记录。

限制触发、适配器致命错误或请求缺失时，运行以 `partial` / `failed` 结束（退出码 1 或 2），不会把不完整测量标成成功；`limit_reasons` 与 `metric_metadata.limits` 会记录具体原因。

运行输出（`run` / `import` 共用）包含：`run_id`、`trace_id`、`status`、`outcome`、`origin`、`simulated`、`failure_stage`、`error_message`、`limit_reasons`、`requests_planned`、`requests_completed`、`requests_failed`、`warmup_requests_completed`、`observations_recorded`、`invalid_samples`、`verdict`、`aggregate_result`、`metric_metadata`、`cost_spent_known`、`stored`；模拟结果附加 `simulated_notice`。

## 4. 外部真实系统适配器：默认禁用、失败关闭

`run --external` 选择外部真实适配器，必须同时满足：

1. `--authorize-external` 显式授权；否则错误码 `external_requires_authorization`。
2. `--authorized-by <who>`、`--authorization-ref <ref>` 且 `--allow-network`；缺任意一项错误码 `external_authorization_incomplete`。
3. 经契约 `ExternalAuthorization` 校验通过；不通过错误码 `external_authorization_invalid`。

即使授权完整，本 CLI **从不构造网络传输**（`transport=None`）。适配器会在预检阶段以 `adapter_not_configured` 失败关闭，不会创建 run、不会发出任何请求。真实测量结果应通过外部系统产生后走 `import` 导入；CLI 不把外部正文、密钥、Cookie 或敏感路径写入记录。

## 5. `import`：严格校验与负控

`import` 读取外部测量结果文档（大小/深度/重复键/NaN 均拒绝），并执行契约与导入边界校验；**全程不做任何网络调用**。校验失败不创建 run，错误码包括：

- `file_not_found`、`not_a_file`、`invalid_encoding`、`invalid_json`、`duplicate_key`、`document_too_large` 等加载错误；
- `schema_validation_failed`（严格 schema）；
- `simulated_marked_as_real`：`origin=external_measured` 但观测被标为 `simulated`，或探测名以 `simulated` 开头；绝不把模拟结果当真实；
- `simulated_origin_requires_simulated_observations`：`origin=simulated` 但存在未标模拟的观测；
- `sensitive_material`：文档包含密钥、Cookie、认证头、敏感路径等；错误信息不回显敏感值；
- `protocol_mismatch` 等身份/版本/摘要不一致错误。

导入成功后：

- `origin=external_measured` 的运行记为 `origin=external_real`、`simulated=false`，观测答案正文不写入存储（`answer_text=null`），查询输出也不包含正文；
- `origin=simulated` 的运行记为 `origin=simulated`、`simulated=true` 并带 `simulated_notice`，不能用于正式校准（`calibrate` 返回 `needs_new_test`，原因含 `simulated_origin`）；
- 覆盖全部（question_id, repeat_index）的计划记为 `complete`，否则记为 `partial`；
- 成本按文档 usage 与 `--price-snapshot` 计算；无价格快照时成本状态为 `not_configured`、数值为 `null`；usage 缺失/未知保持 `unknown`，不以 0 代替。

## 6. `query-run` 与 `compare`

- `query-run --run-id`：返回运行身份字段、`manifest`、快照是否存在、`environment`、`source_versions`、`price_snapshot`、已保存的聚合与判定、观测计数与结果计数（`simulated` 取运行来源，`all_observations_simulated` 取观测标记）、无效样本与事件流。不会把大体积快照整块打印。
- `query-run --trace-id`：返回该 trace 下所有运行的摘要与判定；无匹配时错误码 `run_not_found`。
- `compare` 先比较两次运行保存的协议快照（`check_comparability`：协议 id/版本、数据集、指标、参数、负载、环境、统计、阈值、评分方法等字段不一致产生 `<field>_mismatch`），再追加：
  - `eval_set_content_mismatch`：两次运行评测集内容摘要不同；
  - `origin_mismatch`：来源不同（模拟与真实永不可比）；
  - `run_not_complete`：任一侧状态不是 `complete`；
  - `run_question_subset`：任一侧只测了评测集子集（`question_subset`）；
  - `aggregate_missing`：任一侧没有已存聚合。
  - 可比退出码 0；不可比退出码 1 并列出 `reasons`。

## 7. `calibrate`

`calibrate` 调用 `apply_calibration`：

- 合格的外部真实运行（`external_real`、`complete`、判定 pass、通过映射条目的条件与来源限制）生成新的校准版本、推荐与报告，并对基准报告复算；输出含 `status=calibrated`、`version`、`records`、`reasons`、`recalculation`，退出码 0。
- 模拟运行、部分运行、失败运行或判定非 pass 的运行不会被应用：返回 `status=needs_new_test`、`version.applied_fields=[]`，基准估计保持不变，退出码 1。
- 版本只追加：重复使用同一 `--version-id` 以结构化错误失败（退出码 2），不静默覆盖。
- `--baseline-estimates` 为基准估计 JSON 对象（字段名 → `EstimateValue` 序列化）；`--score-targets` 接受内联 JSON 对象或文件。
- 输入映射/协议/评测集失败关闭；未知 run 错误码 `run_not_found`。

## 8. 测试

`tests/unit/test_stage7_cli.py`（45 条）覆盖：协议/评测集校验与错误码；模拟运行持久化与安全默认限制；子集/请求上限/费用上限导致的不完整运行；`--allow-high-load`、硬上限与价格快照前置校验；外部适配器默认拒绝、授权不完整拒绝、授权完整但未配置传输时失败关闭且零网络（阻断 `socket` 构造后运行）；导入成功（含外部真实、模拟、成本计算、无价格快照）；导入负控（模拟冒充真实、模拟探测名、缺文件、重复键、身份版本不一致、密钥/Cookie 且不回显）；查询按 id/trace、未知 run/trace；可比性（同协议、子集、未完成、模拟 vs 真实、协议版本不一致、未知 run）；校准（合格外部运行、重复版本冲突、模拟运行 `needs_new_test`、未知 run）；argparse 退出码与 `python -m` 子进程入口。

## 9. 扩展点

- 新外部传输实现只需实现适配器接口并通过显式授权与配置注入；CLI 默认路径保持不变（零网络）。
- 新子命令在 `build_parser()` 增加 parser 与 handler，返回 `EXIT_*` 常量；错误统一抛 `_CliError` 或服务层异常，由 `main()` 转为脱敏的结构化错误。
- 安全/硬上限常量位于 `app/cli/benchmark.py` 顶部（`SAFE_MAX_REQUESTS`、`SAFE_MAX_CONCURRENCY`、`DEFAULT_MAX_DURATION_SECONDS`、`HARD_MAX_*`）。
