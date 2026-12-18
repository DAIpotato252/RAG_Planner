# 阶段 8 可靠性与全量回归证据（任务 t4、t11、t12 / reliability）

- 执行人：reliability（AgentTeams 成员）
- 日期：2026-12-16
- 环境：Windows，仓库虚拟环境 `.venv`（Python 3.12），全程离线，仅使用工作区内脱敏标准案例与临时目录，未访问外部服务/真实企业数据。
- 范围：异常不静默成功、失败状态/不可变/重试/`trace_id` 可定位、10 个标准案例（11 变体）硬断言、全量回归与最小兼容修复。
- 未改动需求口径、API/Schema/规则/估算/评分/校准/报告闭环；未删除或放宽任何既有断言；未提交 git。

## 1. 结论摘要

| 项目 | 结果 |
| --- | --- |
| 新增离线可靠性测试 | `tests/unit/test_reliability.py`，6 个测试，全部通过（4.65s） |
| 任务 t11 新增回归测试 | `tests/unit/test_report_store_failclosed.py`，5 个测试全部通过（3.15s）；全量回归 **2055 passed, 0 failed, 0 skipped**，1 warning，195.16s |
| 任务 t12 新增回归测试 | `tests/unit/test_report_store_failclosed.py` 扩充至 9 个测试全部通过（5.35s）；全量回归 **2059 passed, 0 failed, 0 skipped**，1 warning，148.65s |
| 全量回归（t4 时点，含其他成员新增测试） | **2050 passed, 0 failed, 0 skipped**，1 warning（starlette `anyio.abc.BlockingPortal` DeprecationWarning），152.52s |
| 基线（本人改动前） | 2015 passed，151.61s |
| 标准案例断言专项 | `tests/cases` 279 passed（10 案例 / 11 变体硬断言、trace 可追溯性、成本占位等） |
| 发现缺陷 | 3 个（REL-01、REL-02、REL-03），均已最小修复并加回归测试 |
| 阻断性问题 | 无 |
| 可选大模型解释器 | 当前代码未实现，标记 `not_applicable`（待产品确认）；静态扫描 + 零网络测试证明无隐藏调用 |

## 2. 缺陷 REL-01：复算 CLI 在数据库不可用/损坏时抛未捕获异常，退出码 1 与「报告不一致」冲突

**最小复现（修复前实测）**

```powershell
# 把 --db-path 指向一个目录，SQLite 无法打开
.\.venv\Scripts\python.exe -m app.cli.recompute --report-id report_any --db-path <some_directory>
```

修复前表现：stderr 输出 Python traceback（`sqlite3.OperationalError: unable to open database file`），进程退出码为 **1**。而本 CLI 的契约是 `0 = matched`、`1 = mismatched`、`2 = 显式错误`；退出码 1 会被调用方误读为「复算完成且结果不一致」，属于异常被错误归类而非显式失败。损坏的 SQLite 文件（同路径、非 SQLite 内容）同样触发未捕获的 `sqlite3.DatabaseError`。同一仓库的 `app/cli/benchmark.py` 已对 `sqlite3.Error` / `OSError` 做了显式错误映射，`recompute.py` 是遗漏项。

**根因**：`app/cli/recompute.py` 的 `main()` 只捕获了领域异常（`ReportNotFoundError`、`ReportSnapshotMissingError`、`ReportStoreError`、`RecomputeError`），未捕获底层的 `sqlite3.Error` 与 `OSError`。

**最小兼容修复**（`app/cli/recompute.py:154-173`，另加 `import sqlite3` 与 docstring 说明）：

- `sqlite3.Error` → stderr 输出 `{"error": {"code": "storage_error", "message": "The database could not be read.", "report_id": <id>}}`，退出码 **2**，stdout 保持为空。
- `OSError` → stderr 输出 `code = "io_error"` 的同类 JSON，退出码 **2**。
- 不改变既有错误码、不改变成功/不一致输出格式、不改变任何 API/Schema/口径。

**回归测试**（`tests/unit/test_reliability.py::test_recompute_cli_unavailable_database_is_explicit_error`）：

- 目录作 `--db-path`（子进程）：退出码 2、stdout 为空、stderr 为合法 JSON 且 `code == "storage_error"`、无 `Traceback`、不回显绝对路径；
- 父目录不存在（进程内 `recompute_main`）：退出码 2、`storage_error`；
- 非 SQLite 内容文件（损坏库）：退出码 2、`storage_error`、无 `Traceback`。
- 既有 `tests/unit/test_recompute.py`（matched=0、mismatch=1、缺失报告/快照/损坏快照=2）全部继续通过。

## 3. 新增测试清单（`tests/unit/test_reliability.py`）

| # | 测试 | 覆盖的异常/边界 | 关键断言 | 结果 |
| --- | --- | --- | --- | --- |
| 1 | `test_recompute_cli_unavailable_database_is_explicit_error` | 复算 CLI 数据库不可用、路径不存在、库文件损坏 | 退出码 2、stdout 空、stderr 机器可读 `storage_error`、无 traceback、不回显路径 | PASSED |
| 2 | `test_api_database_unavailable_fails_closed_and_is_traceable` | API 运行期 DB 不可用（`app.state.db_path` 指向目录） | 8 个端点（推荐读取/链表/生成、报告生成/读取/HTML 下载、benchmark runs、复算）全部 500 `internal_error`，无路径/异常泄露；`X-Request-ID == trace_id`；`/healthz` 仍 200；日志含 `status=500` 与 `unhandled_exception`，每条可按 `trace_id` 定位 | PASSED |
| 3 | `test_write_failure_is_atomic_and_retryable_without_orphans` | 报告与推荐写入失败（SQLite 触发器 `RAISE(ABORT)` 故障注入） | 500 `internal_error`；report/report_snapshot 与 recommendations 行数不变、无孤儿；已存在报告仍可读且复算 `matched`；恢复后重试 201、幂等同 id、计数正确；不覆盖不可变历史 | PASSED |
| 4 | `test_recompute_missing_snapshot_fails_closed_without_mutating_report` | 复算快照缺失 | 409 `benchmark_recompute_failed`（`details.report_id`），`report_json`/`report_digest`/`stale` 不变，GET 报告仍 200（已保存记录可读但复算失败关闭） | PASSED |
| 5 | `test_full_api_flow_opens_no_network_socket` | 离线负控：画像→推荐→报告→HTML 下载→复算完整 API 流程 | 在 `socket.socket.connect/connect_ex`、`create_connection`、`getaddrinfo` 被守卫/阻断时全流程 201/200/`matched`，无任何外联尝试 | PASSED |
| 6 | `test_application_package_has_no_llm_or_network_client_imports` | 可选 LLM 解释器未实现的事实核查 | AST 扫描 `app/**/*.py`：无 `socket/requests/httpx/openai/anthropic/aiohttp/urllib/http/ssl/ftplib/smtplib/urllib3` 导入；无 `llm`/`explainer` 模块 | PASSED |

## 4. 异常不静默成功覆盖矩阵

| 故障类别 | 实际行为 | 覆盖证据 | 结论 |
| --- | --- | --- | --- |
| 数据库不可用（API） | 显式 500 `internal_error`，统一错误包 `{code,message,details,trace_id}`，按 `trace_id` 在日志定位；不返回 200、不返回空数据 | `test_reliability.py::test_api_database_unavailable_fails_closed_and_is_traceable` | 已覆盖 |
| 数据库不可用/损坏（复算 CLI） | 显式退出码 2 + `storage_error` JSON；不再与 mismatch 的退出码 1 混淆 | `test_reliability.py::test_recompute_cli_unavailable_database_is_explicit_error`（REL-01 回归） | 已修复并覆盖 |
| 写入失败（报告/推荐插入） | 显式 500，事务回滚无孤儿行，历史记录不变，恢复后重试成功且幂等 | `test_reliability.py::test_write_failure_is_atomic_and_retryable_without_orphans` | 已覆盖 |
| 磁盘空间不足 | 用 SQLite 写失败注入（`RAISE(ABORT)`）与不可打开 DB 路径模拟「不可写/不可读」路径，均显式失败关闭 | 同上 + 数据库不可用测试 | 逻辑等价覆盖；真实 OS `ENOSPC` 未在本机复现（见 §8） |
| 目录/规则/价格/快照缺失或损坏 | 失败关闭，不沿用旧值、不补 0 | `test_recommendation_engine.py::test_missing_quality_floor_rule_fails_closed`、`test_missing_tier_rule_fails_closed_in_engine`、`test_empty_architecture_catalog_fails_closed`、`test_missing_prices_fall_back_to_phase3_unknown_cost_and_fixed_preference`；`test_report_store.py::test_missing_and_corrupt_snapshots_fail_closed`；`test_recompute.py::test_missing_snapshot_fails_closed`、`test_tampered_saved_price_or_rule_snapshot_fails_closed`；`test_document_profile_contract.py::test_load_missing_file_is_a_sanitized_validation_error`；`test_recommendation_store.py::test_corrupt_stored_recommendation_fails_closed` | 已覆盖（既有） |
| 成本项未知 / 价格不适用 | 保持 `unknown`，永不为 0；未知汇率/未知数量/未知分母不捏造 | `test_cost_engine.py::test_unknown_price_is_never_zero`、`test_missing_exchange_rate_keeps_amount_unknown`、`test_unknown_quantity_required_makes_period_unknown`、`test_unit_task_cost_unknown_when_annual_unknown`、`test_missing_catalog_item_keeps_both_periods_unknown` | 已覆盖（既有） |
| 文档解析部分失败 | 失败/不可读/跳过单独计数且不记为 0；截断/超限/超时分类为 failure；不泄露正文/路径 | `test_document_analyzer.py::test_scanned_and_encrypted_and_corrupt_pdf_are_not_zero_content`、`test_ooxml_limits_classified_as_failures_not_zero`、`test_parse_timeout_recorded_as_failure`、`test_extract_classifies_disappeared_permission_and_non_regular`、`test_rejects_output_inside_scanned_directory`；`test_stage5_acceptance.py::test_real_corpus_failures_are_classified_and_never_zero`、`test_permission_denied_and_disappearing_files_are_failures_not_zero`、`test_oversize_file_is_skipped_not_zero_content` | 已覆盖（既有） |
| PoC 中断/超时/部分完成/无效结果 | 运行保持 `partial`/`failed` 等显式状态，保留已完成观测；无效样本记录原因并排除；结果不记为 0 | `test_stage7_runtime.py::test_interrupt_marks_run_partial_and_keeps_completed_requests`、`test_timeout_behavior_is_preserved_as_observation`、`test_max_requests_limit_stops_run_partial`、`test_max_duration_limit_marks_partial`、`test_request_timeout_limit_records_timeout`、`test_fatal_adapter_error_marks_failed_and_keeps_prior_observations`、`test_invalid_samples_persist_with_reasons_and_exclusion`、`test_unknown_usage_keeps_cost_unknown_not_zero`；`test_stage7_metrics.py::test_missing_answer_never_treated_as_zero_but_getting_zero`、`test_verdict_partial_from_partial_run_or_missing_expected_requests` | 已覆盖（既有） |
| 部分/失败/无效运行进入校准 | 一律拒绝，不覆盖估算值；校准版本不可变，旧版本与报告保持完整 | `test_stage7_calibration.py::test_partial_run_is_rejected`、`test_failed_verdict_run_is_rejected_and_never_zeroes_estimate`、`test_invalid_verdict_run_is_rejected`、`test_simulated_run_is_never_applied`、`test_second_calibration_version_keeps_first_version_and_report_intact`、`test_unmapped_and_missing_fields_are_not_overwritten_or_invented` | 已覆盖（既有） |
| 可选大模型解释器超时/不可用 | 当前代码无解释器组件；无隐藏导入/调用 | `test_reliability.py::test_application_package_has_no_llm_or_network_client_imports` + `test_full_api_flow_opens_no_network_socket` | `not_applicable`（待确认） |
| 报告生成失败 / 复算快照缺失 | 生成失败显式返回不落库；快照缺失复算 409，不改写报告 | `test_reliability.py::test_recompute_missing_snapshot_fails_closed_without_mutating_report`；`test_report_store.py::test_missing_and_corrupt_snapshots_fail_closed`；`test_recompute.py::test_missing_snapshot_fails_closed` | 已覆盖 |
| 错误按 `trace_id` 定位 | API 响应 `trace_id == X-Request-ID`；日志 ERROR 行含 `status=500` 与 `unhandled_exception`，可用同一 `trace_id` 检索 | `test_reliability.py::test_api_database_unavailable_fails_closed_and_is_traceable` | 已覆盖 |

## 5. 失败状态、不可变历史、重试与 trace 核对

- 部分失败有明确状态：PoC 运行 `partial`/`failed`/`completed` 状态迁移与非法状态拒绝见 `test_stage7_runtime.py::test_status_transitions_and_invalid_status_rejected`、`test_import_incomplete_coverage_is_partial`；校准拒绝 partial/failed/invalid 见上表。
- 失败不被记为 0：`test_unknown_usage_keeps_cost_unknown_not_zero`、`test_missing_answer_never_treated_as_zero_but_getting_zero`、`test_real_corpus_failures_are_classified_and_never_zero`、`test_unknown_price_is_never_zero`；新测试中写入失败后计数不变、无 0 值占位行。
- 不覆盖不可变历史：`test_recommendation_store.py`/`test_report_store.py::test_new_input_marks_old_report_stale_but_keeps_it_readable`、`test_generating_new_report_marks_old_one_stale_at_insert`、`test_stage7_runtime.py::test_terminal_run_immutable_via_api_and_raw_sql`、`test_stage7_calibration.py::test_second_calibration_version_keeps_first_version_and_report_intact`、`test_wizard_store.py::test_edit_after_submit_marks_old_recommendation_stale_and_snapshot_immutable`；新测试复算快照缺失时报告 JSON/digest/stale 不变、写入失败时既有报告仍可读可复算。
- 重试不产生意外冲突/覆盖：`test_wizard_store.py::test_submit_creates_bound_snapshot_and_is_idempotent_to_read`、`test_duplicate_submission_and_revision_conflict`、`test_report_store.py::test_generate_is_idempotent_for_same_input`；新测试报告/推荐重试返回同一 id 且计数正确。
- 服务异常不把未完成流程显示为已完成：API 在 DB 不可用/写入失败时返回 500 而非 2xx；`/healthz` 保持 200 仅表示进程存活，不改变业务状态；失败请求不产生任何完成态记录（行数不变）。
- trace 定位：见 §4 最后一行；CLI 错误 JSON 含 `report_id`（CLI 契约不含 `trace_id`，以 `report_id` 定位）。

## 6. 10 个标准案例及 11 个变体核对（`tests/cases` 279 passed）

运行 `tests/cases` 前，先用真实引擎逐变体跑一遍并记录状态/档位/排除数，供核对（硬断言由 `tests/cases/test_recommendation_flow.py` + `test_recommendation_assertions.py` 独立判定，全部通过）：

| 案例 | 变体 | 推荐状态 | 置信度 | 三档（tier:status:architecture） | 排除候选数 | no_solution |
| --- | --- | --- | --- | --- | --- | --- |
| case_01 low_risk_low_load_low_budget | default | partial | low | balanced:generated:lightweight_api; high_quality:generated:hybrid; economic:not_generated:— | 2 | 否 |
| case_02 no_egress_no_gpu | default | no_suitable_solution | high | balanced:not_generated; high_quality:not_generated; economic:not_generated | 11 | 是 |
| case_03 single_gpu_private | default | partial | high | balanced:generated:private_single_node; high_quality:generated:distributed; economic:not_generated | 3 | 否 |
| case_04 scanned_documents | default | partial | medium | balanced:generated:private_single_node; high_quality:generated:distributed; economic:not_generated | 3 | 否 |
| case_05 department_acl | default | partial | low | balanced:generated:lightweight_api; high_quality:generated:hybrid; economic:not_generated | 2 | 否 |
| case_06 high_concurrency_service | default | partial | high | balanced:generated:distributed; high_quality:not_generated; economic:not_generated | 6 | 否 |
| case_07 realtime_business_tools | default | partial | low | balanced:generated:lightweight_api; high_quality:generated:hybrid; economic:not_generated | 2 | 否 |
| case_08 high_risk_audit_human_review | default | partial | high | balanced:generated:private_single_node; high_quality:generated:distributed; economic:not_generated | 3 | 否 |
| case_09 unknown_boundary_public_api | default | recommended | low | balanced:generated:hybrid; high_quality:generated:private_single_node; economic:generated:distributed | 1 | 否 |
| case_10 hard_budget_or_missing_info | hard_budget_no_candidate | no_suitable_solution | low | balanced:not_generated; high_quality:not_generated; economic:not_generated | 10 | 是 |
| case_10 hard_budget_or_missing_info | severe_missing_information | no_suitable_solution | low | balanced:not_generated; high_quality:not_generated; economic:not_generated | 5 | 是 |

说明：

- 每个变体的 `tiers` 均包含 `balanced`/`high_quality`/`economic` 三个档位条目；未生成档位以 `not_generated` 状态及原因呈现，硬断言全部通过；未放宽或改写 `cases/expected/*.json`。
- case_02、case_10 两变体为「无合适方案」，`no_solution` 非空，排除原因/规则触发由 `verify_exclusion_traceability`、`verify_rule_trace`、`verify_hard_assertions` 校验并通过。
- 注意区分：本次只核对现行硬断言与排除原因可追溯性，不对档位生成策略做口径调整。

## 7. 网络与可选 LLM 解释器

- **默认零外调**：`test_full_api_flow_opens_no_network_socket` 在完整 API 闭环（画像→推荐→报告→HTML 导出→复算）中守卫 `connect/connect_ex/create_connection/getaddrinfo`，全流程成功且无外联。既有 `test_stage7_cli.py` 的 `no_network`、`test_stage7_runtime.py::test_default_zero_network_for_simulated_run_and_import`、`test_stage5_acceptance.py::test_in_process_analysis_makes_zero_network_calls`、`test_document_analyzer.py::test_no_network_module_imported_and_no_calls_during_analysis` 继续通过。
- **无隐藏 LLM 调用**：AST 扫描 `app/**/*.py`，无任何 HTTP/LLM 客户端导入，无 `llm`/`explainer` 模块；代码中也不存在解释器配置项或调用分支。
- **结论**：阶段 8 要求的「可选大模型解释器超时/不可用」在当前代码中不存在对应实现，记为 `not_applicable`，待产品/架构确认是否纳入后续迭代；当前推荐闭环无大模型仍可完成。

## 8. 全量回归命令与结果

在仓库根目录 `E:\AI项目汇总\RAG_Planner` 下执行（`$env:PYTHONUTF8="1"`）：

| 命令 | 结果 |
| --- | --- |
| `.\.venv\Scripts\python.exe -m pytest -q` | **2050 passed, 1 warning in 152.52s**（0 failed / 0 skipped / 0 error） |
| `.\.venv\Scripts\python.exe -m pytest tests/unit/test_reliability.py -q` | 6 passed, 1 warning in 4.65s |
| `.\.venv\Scripts\python.exe -m pytest tests/cases tests/unit/test_reliability.py tests/unit/test_recompute.py tests/unit/test_stage5_acceptance.py tests/unit/test_stage7_runtime.py tests/unit/test_stage7_calibration.py tests/unit/test_report_store.py -q` | 395 passed, 1 warning in 50.45s |
| `.\.venv\Scripts\python.exe -m pytest --collect-only -q`（按目录统计） | 合计 2050：unit 1116、contracts 529、cases 279、e2e 97、security 29 |

- 失败项：无。
- 唯一 warning：`.venv\Lib\site-packages\starlette\testclient.py:40` 的 `DeprecationWarning: The anyio.abc.BlockingPortal alias is deprecated`，来自第三方库，与本次改动无关。
- 基线对比：改动前 2015 passed；改动后 2050 passed，其中包含本人新增 6 个测试与其他成员并行新增的测试，无失败/回退。
- 全量输出副本：`%TEMP%\rag_full_regression.txt`（本机临时文件，不作为交付物）。

## 9. 残余风险与待确认事项

1. **报告存储读取路径的宽泛兜底（t11、t12 已修复，见第 11、12 节）**：`app/services/report_store.py:165-187` 的 `_load_saved_workload` 原捕获 `except Exception: return None`，读取失败时回退到由画像重新推导工作负载；`app/services/report_store.py:190-200` 的 `_lineage_for_connection` 同样捕获 `except Exception` 回退到默认 lineage `trace:{trace_id}`。t11 已移除两处宽泛兜底，改为存储/意外异常显式传播，仅在查询正常返回无行时保留 `None` / `trace:{trace_id}` 回退。`_db_row_to_record` 的 freshness/staleness 查询原同样吞掉异常并把报告当作 fresh，t12 已收窄（仅无行保留回退，异常显式传播）。
2. **API 与 CLI 错误码粒度不同**：复算 CLI 对存储错误返回显式 `storage_error`/`io_error`；API 层未捕获的 `sqlite3.Error` 走全局兜底为 `internal_error`（500），可通过 `trace_id` 定位且不静默成功。是否在 API 错误契约中新增存储类错误码属于契约决策，本次未改。
3. **真实磁盘满（ENOSPC）未复现**：离线沙箱无法可靠制造卷级 ENOSPC；本次以 SQLite 触发器写失败 + 不可打开/损坏 DB 文件覆盖同一失败关闭与回滚路径。建议在试点环境以可丢弃的测试卷补一次真 ENOSPC 验证。
4. **可选 LLM 解释器**：未实现 → `not_applicable`，待确认是否进入下一版本以及其超时/不可用/断网降级要求。
5. **测试夹具经验（非产品缺陷）**：在 Windows 上，`TestClient`/anyio portal 运行期间把 `socket.socket` 整个替换为函数会导致请求挂起（anyio 本地 socketpair/portal 唤醒被破坏）；离线守卫应使用 `GuardedSocket(socket.socket)` 子类覆盖 `connect`/`connect_ex`，并阻断 `create_connection`/`getaddrinfo`。已在 `test_full_api_flow_opens_no_network_socket` 中采用。

## 10. 变更文件

| 文件 | 类型 | 说明 |
| --- | --- | --- |
| `app/cli/recompute.py` | 最小兼容修复 | 捕获 `sqlite3.Error` → `storage_error`、`OSError` → `io_error`，退出码 2，stderr JSON，stdout 保持为空；更新 docstring；新增 `import sqlite3` |
| `tests/unit/test_reliability.py` | 新增 | 6 个离线可靠性/故障注入/零外调/无隐藏 LLM 测试 |
| `docs/evidence/reliability.md` | 新增 | 本证据文档 |

- 未修改任何既有测试断言、案例期望、规则、价格/目录快照、Schema 或契约文件；未提交 git。

## 11. 任务 t11 补充：REL-02 报告存储读取失败不再静默回退

### 11.1 缺陷与根因

- **位置**：`app/services/report_store.py` 的 `_load_saved_workload`（原 :165-187）与 `_lineage_for_connection`（原 :190-200）。
- **现象**：两处 `except Exception` 会把任何读取异常吞掉——`_load_saved_workload` 返回 `None`（报告改为从画像重新推导 workload，丢失已保存快照工作负载）；`_lineage_for_connection` 回退为 `trace:{trace_id}`（丢失已保存草稿的 `draft:{draft_id}` 血缘）。若 `wizard_snapshots` 读取瞬时失败而后续写入成功，会静默生成一份血缘/工作负载降级的报告。
- **修复**：移除两处 `try/except Exception`，`sqlite3.Error`/`OSError` 等异常向上传播；仅当查询成功且 `fetchone()` 返回 `None` 时保留既有回退语义。校验失败仍抛 `ReportStoreError`。函数补充 docstring 说明 fail-closed 语义。
- **错误路径核对**：API `POST /api/v1/reports`（`app/api/reports.py:151-188`）未捕获 `sqlite3.Error`，由 `app/main.py` 注册的全局异常处理器返回统一 500 `internal_error`（`{error:{code,message,details,trace_id}}`，`trace_id == X-Request-ID`，日志含 `status=500` 与 `unhandled_exception`）；`OSError` 仍按既有分支走 `_generation_failed()`。CLI 仅 `recompute` 子命令，不调用报告生成/`wizard_snapshots`；其 `sqlite3.Error`/`OSError` 已在 REL-01 映射为退出码 2，无需再改。`app/services/recompute.py` 只读 `reports`/`report_snapshots`，不经过这两个函数，无需同步。
- **剩余观察（未改，超出 t11 范围）**：`app/services/report_store.py:390` 与 `:410` 在 `_db_row_to_record` 的 freshness/staleness 查询中仍有 `except Exception` 兜底（失败时 `current_input_trace_id=None`/不判定 stale）。它不影响报告生成血缘，但仍是读取失败静默降级点，建议下一轮评估是否收窄。

### 11.2 新增回归测试（`tests/unit/test_report_store_failclosed.py`，5 个）

| # | 测试 | 故障注入 | 关键断言 | 结果 |
| --- | --- | --- | --- | --- |
| 1 | `test_generate_report_propagates_wizard_snapshot_read_failure` | 将 `wizard_snapshots` 重命名为 `wizard_snapshots_offline`（画像可读、快照表不可读） | `generate_and_save_report` 抛 `sqlite3.Error`（消息含 `wizard_snapshots`）；`reports`/`report_snapshots` 行数均为 0，无部分写入 | PASSED |
| 2 | `test_missing_wizard_snapshot_row_keeps_trace_lineage_fallback` | 不注入故障、无快照行 | 查询正常无行时仍生成成功，`input_lineage == "trace:<trace_id>"`、`draft_id IS NULL`（合法无记录语义不变） | PASSED |
| 3 | `test_lineage_read_failure_propagates_instead_of_silent_trace_downgrade` | monkeypatch `report_store.open_connection`：仅 `SELECT draft_id FROM wizard_snapshots` 抛 `sqlite3.OperationalError`，其余查询（含 workload 查询）正常；已先登记草稿快照 | 抛 `sqlite3.OperationalError`，0 行写入（不会落一条 `trace:` 血缘报告）；撤销注入后同一输入生成成功且 `input_lineage == "draft:draft_t5_failclosed"`、`draft_id` 一致 | PASSED |
| 4 | `test_report_api_fails_closed_when_wizard_snapshot_read_fails` | 通过 `TestClient` 走 API，先保存画像，再把 `wizard_snapshots` 改名 | POST `/api/v1/reports` 返回 500，响应仅含 `{error:{code,message,details,trace_id}}`，`code=internal_error`、`trace_id==X-Request-ID=="rel-wizard-read-fail"`、不泄露路径/表名/异常文本；0 行报告/快照；恢复表后重试 201 且写出 1 报告 + 6 快照；日志可按 `trace_id` 查到 `status=500` | PASSED |
| 5 | `test_report_api_traceable_failure_when_lineage_read_fails` | API 场景 + 仅血缘查询失败的连接包装；已登记草稿快照 | 500 统一错误、`trace_id=="rel-wizard-lineage-fail"`、0 行写入；撤销注入后重试 201，报告血缘为 `draft:draft_t5_failclosed` | PASSED |

### 11.3 判别力负控（旧代码）

- 临时把两函数恢复为旧 `except Exception` 版本仅运行新测试文件（运行后立即还原并校验 sha256 与还原前一致，前 16 位 `8ce20131bb6c6ab1`）：
  - 结果：**4 failed, 1 passed in 3.75s**（exit 1）。
  - 失败的是 #1、#3、#4、#5（旧代码静默成功/不抛错）；#2 正常通过，证明「正常无行」语义未被收紧。即新测试能抓住旧缺陷，且只约束故障路径。

### 11.4 命令与结果

| 命令 | 结果 |
| --- | --- |
| `.\.venv\Scripts\python.exe -m pytest tests/unit/test_report_store_failclosed.py -q` | 5 passed, 1 warning in 3.15s |
| `.\.venv\Scripts\python.exe -m pytest tests/unit/test_report_store_failclosed.py tests/unit/test_report_store.py tests/e2e/test_report_api.py tests/unit/test_reliability.py tests/unit/test_recompute.py -q` | 32 passed, 1 warning in 29.61s |
| `.\.venv\Scripts\python.exe -m pytest -q` | **2055 passed, 1 warning in 195.16s**（0 failed / 0 skipped / 0 error） |
| 负控（临时旧代码）`pytest tests/unit/test_report_store_failclosed.py -q` | 4 failed, 1 passed in 3.75s |

### 11.5 变更文件（t11）

| 文件 | 类型 | 说明 |
| --- | --- | --- |
| `app/services/report_store.py` | 最小兼容修复 | `_load_saved_workload`、`_lineage_for_connection` 移除 `except Exception` 静默兜底，仅保留查询无行回退；补充 docstring |
| `tests/unit/test_report_store_failclosed.py` | 新增 | 5 个故障注入/API 统一错误/正常回退回归测试 |
| `docs/evidence/reliability.md` | 证据更新 | 第 11 节（REL-02）、摘要、残余风险第 1 条与变更清单 |

- 未改需求口径、既有断言、案例期望、规则/价格/目录快照、Schema/契约；未访问外网；未伪造人工确认；未提交 git。

## 12. 任务 t12 补充：REL-03 报告新鲜度/过期判定读取失败不再静默降级

### 12.1 缺陷与根因

- **位置**：`app/services/report_store.py` 的 `_db_row_to_record`（原 :379-411，现 :379-412）。
- **现象**：freshness 判定查询 `wizard_drafts` / `wizard_snapshots` 时两处 `except Exception` 吞掉存储错误：
  - 未过期分支把 `draft_row = snap_row = None`，`latest` 变为 `None`，`current_input_trace_id=None` 且 `stale` 保持 `False`，可能把过期报告显示为最新；
  - 已过期分支把 `current_input_trace_id` 置 `None`，丢失当前输入 trace 的追溯信息。
  - 当表被改名/损坏/被锁或查询失败时，GET 列表、读取、下载、清单均会返回 200 并声称 `fresh`（或 `X-Report-Stale: false`），失败被隐藏。
- **修复**：移除两处 `try/except Exception`，仅当查询成功且 `fetchone()` 返回 `None` 时保留原回退（未过期分支：无快照行则用 `draft_row.latest_snapshot_trace_id`，两者均无则 `latest=None`；已过期分支：无行则 `current_input_trace_id=None`）。`sqlite3.Error`/`OSError` 等异常显式传播。未改 schema、API、报告契约或既有断言。

### 12.2 调用路径核对

- `_db_row_to_record` 调用点：`generate_and_save_report`（existing 分支 :504 / insert 后 :544）、`get_report_record`（:557）、`list_reports`（:587）；`get_report`、`load_report_context` 经 `get_report_record`。
- `app/api/reports.py`：
  - GET `/api/v1/reports` → `list_reports`，仅捕获 `ReportStoreError` → `_generation_failed()`（500）；`sqlite3.Error` 未捕获 → 全局 `unhandled_exception_handler`（`app/core/errors.py:289-312`）返回 500 `internal_error`，错误体 `{error:{code,message,details,trace_id}}`，`trace_id == X-Request-ID`，日志含 `unhandled_exception` 与 `status=500`。
  - GET `/api/v1/reports/{id}` → `_load_record_or_404` → `get_report_record`，同上。
  - GET `.../download`、`.../manifest` → `_report_and_freshness` → `_load_record_or_404`（在导出 try 块之前），失败同样走全局 500 `internal_error`；导出 try 块只覆盖 `build_export_artifact`。
- 其他读取链路：`app/services/recompute.py:165` 的 `load_report_context` 在 try 块之外，异常透传，recompute API 只捕获领域异常 → 数据库读错误走全局 500 `internal_error`；`app/api/benchmarks.py:578-591` 报告 provenance 仅捕获 `ReportStoreError` → 数据库读错误走全局 500 `internal_error`；`app/services/benchmark_calibration.py:1342` 直接调用 `get_report_record`，无捕获。
- `grep "except Exception" app/services/report_store.py`：修复后为 0 处。

### 12.3 新增回归测试（`tests/unit/test_report_store_failclosed.py`，新增 4 个用例，共 9 个）

| # | 测试 | 故障注入 | 关键断言 | 结果 |
| --- | --- | --- | --- | --- |
| 6 | `test_report_freshness_propagates_wizard_table_read_failure[wizard_snapshots-wizard_snapshots]`、`[wizard_drafts-wizard_drafts]`（参数化 2 例，:406） | 生成带 draft 血缘的 fresh 报告后，将 `wizard_snapshots` 或 `wizard_drafts` 改名 | `get_report_record` 与 `list_reports(include_stale=False)` 均抛 `sqlite3.OperationalError`（消息含表名）；`reports` 行 staleness 保持 `(0, None, None)`；恢复表后 `stale=False`、`current_input_trace_id == profile.trace_id`、列表仍返回该报告 | PASSED ×2 |
| 7 | `test_report_api_freshness_read_failure_returns_traceable_500`（:442） | TestClient：保存画像 + 登记草稿快照 → POST 生成报告（201、draft 血缘、`stale=false`）→ 将 `wizard_snapshots` 改名 | GET list、list?include_stale=true、read、download、manifest 全部 500 `internal_error`，错误体仅 `{error:{code,message,details,trace_id}}`、`trace_id == X-Request-ID`（各请求独立 id）、不泄露路径/表名/`report_id`、响应不含报告内容；DB 中 `reports` staleness 未被改写；恢复后 list/read 200 且 `stale=false`、`current_input_trace_id == profile.trace_id`，download/manifest 200 且 `X-Report-Stale: false`、`X-Report-Freshness: fresh`；5 个失败请求均可用各自 `trace_id` 在日志中查到 `status=500` | PASSED |
| 8 | `test_missing_wizard_rows_keep_freshness_fallback_semantics`（:534） | 无故障：依次删除 `wizard_snapshots` 行、清空 `draft.latest_snapshot_trace_id`、把 draft 指针改为新 trace、再次读取已 stale 报告 | ①仅快照无行 → 回退 draft 指针，`current_input_trace_id == profile.trace_id`、`stale=false`；②两者均无 → `current_input_trace_id=None`、`stale=false`；③draft 指针为新 trace（无快照行）→ `stale=true`、`reason=newer_input_snapshot_available`、`current_input_trace_id == trace_newer_snapshot`、`is_latest_for_input=false`；④已 stale 且无快照行（`elif` 分支）→ `stale=true`、原 reason 保留、`current_input_trace_id=None` | PASSED |

### 12.4 判别力负控（旧代码）

- 先备份当前 `app/services/report_store.py`（sha256 `1F3383D4A9479DD8F8DD7381FF933B008A3D8FF122A6168A1FCB7DB9581EC9E7`），临时把两处查询恢复为旧 `try/except Exception` 实现，仅运行新用例：

  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/unit/test_report_store_failclosed.py -q -k "freshness or missing_wizard_rows"
  ```

  - 结果：**3 failed, 1 passed, 5 deselected in 3.37s**（exit 1）。
  - 失败：参数化直接读取 ×2（旧实现不抛错而返回报告）、API 场景 ×1（旧实现返回 200 且把报告标为 `fresh`）；通过的 1 个是「正常无行回退」测试，证明只收紧故障路径、未改变合法回退语义。
- 运行后从备份还原并校验 sha256 与备份一致（`1F3383D4A9479DD8F8DD7381FF933B008A3D8FF122A6168A1FCB7DB9581EC9E7`）。

### 12.5 命令与结果

| 命令 | 结果 |
| --- | --- |
| `.\.venv\Scripts\python.exe -m pytest tests/unit/test_report_store_failclosed.py -q`（修复后首次） | 9 passed, 1 warning in 5.35s |
| 负控（临时旧代码）`.\.venv\Scripts\python.exe -m pytest tests/unit/test_report_store_failclosed.py -q -k "freshness or missing_wizard_rows"` | 3 failed, 1 passed, 5 deselected in 3.37s |
| `.\.venv\Scripts\python.exe -m pytest tests/unit/test_report_store_failclosed.py -q`（还原后复核） | 9 passed, 1 warning in 5.70s |
| `.\.venv\Scripts\python.exe -m pytest -q`（全量） | **2059 passed, 1 warning in 148.65s**（0 failed / 0 skipped / 0 error） |

- 全量较 t11 的 2055 增加 4 个新用例；唯一 warning 仍为第三方 starlette `anyio.abc.BlockingPortal` DeprecationWarning。

### 12.6 变更文件（t12）与残差观察

| 文件 | 类型 | 说明 |
| --- | --- | --- |
| `app/services/report_store.py` | 最小兼容修复 | `_db_row_to_record` 移除两处 `except Exception`，freshness 查询失败显式传播；仅查询正常无行保留既有回退；补充注释说明 fail-closed |
| `tests/unit/test_report_store_failclosed.py` | 扩充 | 新增 4 个用例（参数化直接读取 2 + API list/read/download/manifest 1 + 正常无行回退 1） |
| `docs/evidence/reliability.md` | 证据更新 | 本节（REL-03）、摘要、残余风险第 1 条与标题 |

其他静默兜底点核查（仅记录，未扩大改动）：

1. `app/services/wizard_store.py:1025-1037` 的 `_release_reservation` 捕获 `sqlite3.Error` 后 `pass`（best-effort 释放 `submitting` 预留）；若释放写失败，draft 可能停留在 `submitting`，属提交失败清理路径，与报告读取无关，建议后续评估。
2. `app/services/report_engine_helpers.py:1581-1590` 的 `_workload_section_from_snapshot` 对无法解析的目录工作量快照返回「无法解析；相关数值保持 unknown」展示文案，不再展示数字（不构成“声称最新/记为 0”），保留。
3. `app/services/wizard_store.py:610-615` 的 `except Exception` 会包装为 `WizardStoreError`（非静默）；`app/api/reports.py:236/265/324` 的 `except Exception` 均转为显式 500（fail closed）；`app/services/recompute.py:190`、`benchmark_calibration.py:1628/1680/1709` 等为显式失败/边界错误封装，未改动。
4. `app/web/pages.py:37-48` 的 `_recent_drafts` 捕获 `Exception` 后返回 `[]`（首页最近草稿列表 best-effort，展示用途，不影响报告新鲜度）。报告存储/新鲜度读取链路上未发现其他吞掉 `_db_row_to_record` 异常后仍返回报告的点。
