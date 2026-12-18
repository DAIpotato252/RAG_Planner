# 阶段 8 端到端脱敏试点演练证据（任务 t5 / e2e）

- 执行人：e2e（AgentTeams 成员）
- 日期：2026-12-16
- 环境：Windows 11（`Windows-11-10.0.22631-SP0`），仓库虚拟环境 `.venv`：Python 3.12.1、pytest 8.3.4、FastAPI 0.115.6、Pydantic 2.10.4；基线提交 `521e548`（工作区含阶段 1–8 增量，未提交 git）。
- 范围：5 条脱敏端到端演练（正常路径、保守分支、无可行方案、PoC 校准、安全负控），全部离线执行；仅使用工作区内标准案例、测试夹具与 `tmp_path` 临时目录，未访问外部服务、未使用真实企业数据、未伪造人工确认。
- 约束：未修改产品代码、API/Schema/规则/估算/评分/校准/报告闭环；仅新增 `tests/drills/` 演练测试与本文档。未放宽任何既有断言。
- 声明：**以下均为内部脱敏演练，不构成企业正式验收**。真实企业试点所需的人员、数据、许可在本次演练中未提供，按 blocked 处理（见第 4 节）。

## 1. 结论摘要

| 项目 | 结果 |
| --- | --- |
| 新增演练测试 | `tests/drills/test_pilot_drills.py`（5 个测试）、`tests/drills/conftest.py`（离线守卫与临时设置夹具）、`tests/drills/__init__.py` |
| 执行命令 | `.venv\Scripts\python.exe -X utf8 -m pytest tests/drills -q --no-header -p no:cacheprovider --tb=short -s` |
| 结果 | **5 passed, 0 failed, 0 skipped**，1 warning（starlette `anyio.abc.BlockingPortal` DeprecationWarning），10.89s，退出码 0 |
| 零外调 | 5 条演练全程 `offline_guard == []`（0 次非回环外联尝试）；复算 CLI 以真实子进程执行，两次输出逐字节一致 |
| 新增产品缺陷 | 无。演练编写过程中发现的问题均为脚本对既有契约的误用（如报告列表/推荐结构字段名、`/api/v1/recommendations/{id}` 无 `state` 字段），已按现行契约修正测试断言，不涉及产品代码。 |
| 遗留观察 | 见第 4 节（非阻断） |

## 2. 演练公共约定

- 请求层：`TestClient(create_app(tmp_settings))`，应用真实挂载向导/画像/推荐/报告/文档分析/基准校准/复算 API；每个测试使用独立 `tmp_path` 数据库与项目目录。
- 离线守卫：`tests/drills/conftest.py` 的 `offline_guard` 在 socket 层阻断并记录所有非回环连接/域名解析尝试；每条演练末尾断言记录为空。
- 输入版本：标准案例均来自 `tests/cases`（`load_case_bundle`），`definition.version == "1.0.0"`、`schema_version == "1.0.0"`：
  - `case_01_low_risk_low_load_low_budget` v1.0.0（default）
  - `case_02_no_egress_no_gpu` v1.0.0（default）
  - `case_09_unknown_boundary_public_api` v1.0.0（default）
  - `case_10_hard_budget_or_missing_info` v1.0.0（变体 `hard_budget_no_candidate`）
- 隐私脱敏：演练中对项目名/标题使用「t5-演练-…-脱敏样本」等占位文本；安全负控使用合成恶意载荷与合成越界文件，不含真实敏感数据。
- 证据位置：`tests/drills/test_pilot_drills.py` 对应测试函数；运行期生成的 ID 通过 `DRILLn_TRACE_IDS` 打印，以下 trace 取自最终一次运行（重复运行会生成新的 run-scoped ID，但固定输入下的确定性片段保持一致，例如 `analysis-fe4e77035912`、`trace-fe4e77035912dcf1`、`calver-1`、`run-cal-1`、`trace-import-1`、`rep-d9287168a83f43424f9f68160879`）。

## 3. 五条演练明细

### 3.1 演练 1：正常路径（新建项目→八步填写→草稿保存/恢复→不可变快照→文档分析→估算→成本与评分→三档方案→HTML/JSON 报告→固定命令复算）

- 测试：`tests/drills/test_pilot_drills.py:180` `test_drill1_normal_path_from_draft_to_recomputed_report`
- 输入版本：`case_01_low_risk_low_load_low_budget` v1.0.0；另构造本地脱敏文档语料（含 2 个无法解析文件，验证部分失败显式表达）。
- 步骤与关键断言：
  1. 新建草稿（第 1 步基本字段），通过 `GET /api/v1/wizard/drafts/{id}` 恢复后提交完整八步 `draft_data` 并保存；校验保存/恢复一致。
  2. `validate` 状态 `ready`、`can_submit=true`；首次 `submit` 生成不可变快照 v1 与推荐。
  3. 在临时目录生成脱敏文档样本，以真实子进程运行 `tools/analyze_documents.py` 生成文档画像；通过 `document-profiles/import` 导入并绑定，触发新输入版本 v2；断言 v2 与 v1 不同、推荐 ID 不同。
  4. 画像中显式记录 2 个失败文件：`sample.analysis_result_confirmation.measured.failed_file_count == 2`，`binding.document_analysis_completion_status == "partial_failure"`（未静默成功）。
  5. 推荐返回三档 `tiers`（3 个）；生成档位均含非空架构模板、组件、`cost_estimate` 与 `quality_gate`；`confidence` 非空，`soft_scores` 保持列表（本流程未提供已知价格目录快照，软评分为空、成本保持 unknown 口径，不伪造金额/评分）。
  6. 生成报告：13 个 sections、3 个 tiers、输入快照非空、`freshness.stale=false`、`is_latest_for_input=true`；重复生成返回同一 `report_id`（幂等）。
  7. 下载 JSON 与 HTML：JSON 与 `report` 对象一致且不含 `manifest`；HTML 以 `<!DOCTYPE html>` 开头、无 `<script`、含 CSP `default-src 'none'`、含「本阶段未执行 PoC 实测」「不构成合规认证」；manifest 的 `report_digest`/`artifact_digest`/`byte_size` 与下载内容 sha256 一致（JSON/HTML 各一）。
  8. 固定命令复算：以真实子进程运行复算 CLI 两次，退出码均 0，两次 stdout 逐字节一致，`status == "matched"`、`differences == []`、`compared_field_count >= 1`、`report_id` 正确。
- 结果：PASSED。
- 证据位置：`tests/drills/test_pilot_drills.py:180-455`；摘要打印 `DRILL1_TRACE_IDS`。
- 最终运行 trace：`draft_id=wizd_4661400fa72a542d7eee55b70c8d7992`，`snapshot_v1=wiz_4661400fa72a542d7eee55b70c8d7992_r2`，`recommendation_v1=rec_3c72a416a6e7c723bfe6dc03a50705de`，`analysis_id=analysis-fe4e77035912`，`analysis_trace_id=trace-fe4e77035912dcf1`，`snapshot_v2=wiz_4661400fa72a542d7eee55b70c8d7992_r3`，`recommendation_v2=rec_f9690fd8fefd7a2f8033e70ec42f87aa`，`report_id=report_73dc48c5749c62a1e413ef5006a57969`。

### 3.2 演练 2：保守分支（数据出域 unknown→明确待确认→公共 API 不被视为可用→补充确认→新输入版本→旧报告保留并标记过期）

- 测试：`tests/drills/test_pilot_drills.py:460` `test_drill2_unknown_egress_confirmation_new_input_and_stale_report`
- 输入版本：`case_09_unknown_boundary_public_api` v1.0.0。
- 步骤与关键断言：
  1. 数据出域字段为 `unknown`：`validate` 为 `ready`，但 `unknown_fields` 含 `security.retrieval_chunks_egress_allowed`，`required_confirmations` 含 `unknown_data_boundary_public_api_confirmation`。
  2. `submit` 后快照仍保留 `retrieval_chunks_egress_allowed == "unknown"`；推荐中仍带该确认项；所有生成档位的组件均不出现 `public_llm_api`，`placement != "external_service"`（unknown 不被视为允许外发）。
  3. 为 v1 生成报告：`freshness.stale=false`，JSON 下载 `x-report-stale=false`。
  4. 用户补充明确边界：所有出域字段显式 `false`、`external_service_permission="not_allowed"`、`deployment_mode="enterprise_local"`；PATCH 草稿后 `submission.stale=true`、`stale_reason="draft_modified"`，仍指向旧快照 v1。
  5. 仅修改草稿不会让旧报告过期：`GET /api/v1/reports/{id}` 仍 `stale=false`（过期以新的已提交输入版本为准，草稿修改仅将草稿提交标记为 stale）。
  6. 再次 `validate`：unknown 字段与待确认项消失；`submit` 生成新快照 v2 与推荐 v2；v2 出域字段全部 `false`、`external_service_permission="not_allowed"`，生成档位无 `external_service` 放置。
  7. v1 画像与推荐内容保持不可变可读；草稿当前推荐指向 v2。
  8. 旧报告保留但标记过期：`freshness.stale=true`、`stale_reason="newer_input_snapshot_available"`、`current_input_trace_id=v2`，`report` 内容不变；默认下载与 manifest 返回 409 `report_stale`；`allow_stale=true` 下载返回 200、`x-report-freshness: stale`、`x-report-stale: true`、`x-report-stale-reason: newer_input_snapshot_available`，内容与旧报告一致；默认列表隐藏过期报告，`include_stale=true` 可见。
  9. 为 v2 生成新报告，不受旧报告过期影响。
- 结果：PASSED。
- 证据位置：`tests/drills/test_pilot_drills.py:460-636`；摘要打印 `DRILL2_TRACE_IDS`。
- 最终运行 trace：`draft_id=wizd_b0c1e0efa11308d541cc7822dcfc7fb8`，`snapshot_v1=wiz_b0c1e0efa11308d541cc7822dcfc7fb8_r1`，`recommendation_v1=rec_ffc218e82baf4d0c79e3aed9327f74d1`，`report_v1=report_e23c83d168f47771067597ceea6f8844`，`snapshot_v2=wiz_b0c1e0efa11308d541cc7822dcfc7fb8_r2`，`recommendation_v2=rec_d6269482e07c4201b314ae4a30d4db07`，`report_v2=report_12d035e6f511cd1900e0dd68d4762eea`。

### 3.3 演练 3：无可行方案（真实硬约束冲突→无合适方案→展示排除原因与解除条件→不改价/不通过评分强行生成）

- 测试：`tests/drills/test_pilot_drills.py:639` `test_drill3_no_feasible_solution_explains_exclusions_and_never_forces_a_plan`
- 输入版本：`case_10_hard_budget_or_missing_info` v1.0.0，变体 `hard_budget_no_candidate`（零硬预算上限，构造真实硬约束冲突）。
- 步骤与关键断言：
  1. `validate` 为 `ready`、`can_submit=true`，提交成功。
  2. 推荐 `status == "no_suitable_solution"`；`no_solution.summary/reasons` 非空；三档均为 `not_generated`、`solution is None`、带 `not_generated_reason` 与 `unlock_conditions`。
  3. `excluded_options` 非空；每项含候选 ID、`reason_code`、`message`、`rule_id`、`rule_version`、`field_paths`；其中必有 `budget_exceeded`，且对应 `rule_id == "zero_hard_budget_cap"`。
  4. 不通过评分/改价强行生成：档位对象仅含 `tier/status/not_generated_reason/unlock_conditions`（无 solution/成本/评分）；预算未被静默修改。
  5. 报告 `status == "no_solution"`，同样展示排除原因与解除条件；JSON 与报告对象一致；HTML 含「解除条件」「budget_exceeded」、无 `<script`，含未执行 PoC 实测与不构成合规认证声明。
  6. 偏好重排（`quality→latency→ops_simplicity→cost`）后重新提交：仍为 `no_suitable_solution`、各档 `not_generated`、仍含 `budget_exceeded`；生成新的推荐 ID（未复用旧推荐，未因偏好变化强行出方案）。
- 结果：PASSED。
- 证据位置：`tests/drills/test_pilot_drills.py:639-752`；摘要打印 `DRILL3_TRACE_IDS`。
- 最终运行 trace：`draft_id=wizd_b2b93b20f5610e4fa1020a8a9ba8ef47`，`snapshot_v1=wiz_b2b93b20f5610e4fa1020a8a9ba8ef47_r1`，`recommendation_v1=rec_d1e924e8922a56be34fa8ce45c10d23b`，`report_id=report_59d6b62c2225ca6486bbe8d73144145f`，`snapshot_reordered=wiz_40a53d75ce0f741b21fc194bfdb9fe3e_r1`，`recommendation_reordered=rec_b38525e99d7c2fc4bfd8f78f1244532a`。

### 3.4 演练 4：PoC 校准（模拟结果不得校准→导入合格实测结果→校验条件→生成新推荐和报告→追溯 benchmark run 与复算结果）

- 测试：`tests/drills/test_pilot_drills.py:758` `test_drill4_poc_calibration_only_qualified_measured_run_calibrates`
- 输入版本：`case_01_low_risk_low_load_low_budget` v1.0.0 + 测试目录快照 `stage8-drill-snapshot`；基准库由 `import_run`/`_install_library` 导入合成数据（`run-sim` 模拟来源、`run-cal-1` 合格实测来源，映射 `map-1`，trace `trace-import-1`）。
- 步骤与关键断言：
  1. 基线报告：`generate_and_save_report` 生成基线报告（`report_40102d96eabe8ea9c99fc8f6445390c0`），记录数据库原始行以便验证不可变。
  2. 模拟结果不得校准：`run-sim/metric-sources` 显示 `simulated=true`、`origin="simulated"`，notes 含「simulated 不参与正式校准」；提交校准后 `status="needs_new_test"`，原因仅为 `simulated_origin`，`recalculation=None`，无新报告/新推荐/报告链接；估计值保持未校准；基线报告行逐字节不变，`reports` 表仍为 1 行。
  3. 导入合格实测 `run-cal-1`：`simulated=false`，`metric-sources` 为 `origin="external_real"`；与 `run-sim` 的可比性为 `comparable=false`，原因含 `origin_mismatch` 与 `simulated_flag_mismatch`。
  4. 合格校准：经显式确认提交，`status="calibrated"`、`reasons=[]`、`run_id="run-cal-1"`、`trace_id="trace-import-1"`；版本 `calver-1`、`status="calibrated"`、`applied_fields` 为延迟与质量两个字段、`rejected_fields=[]`；延迟记录 `condition_checks` 为 `cond-hardware` 且 `satisfied=true`、`observed="hw-1"`；校准后估计值按实测更新（延迟 lower≈100.0、质量 lower≈1.0）；生成新报告与新推荐。
  5. 基线报告不可变（数据库行不变，报告总数 2）；基线报告 `provenance is None`，新报告与新推荐 `provenance.calibration_version_id="calver-1"`、`run_ids=["run-cal-1"]`。
  6. 追溯：`GET /api/v1/benchmarks/traces/trace-import-1` 计数 `{runs:1, calibrations:1}`，指向 `run-cal-1`；按 `run_id=run-cal-1` 查询校准得到 `calver-1` 与新报告 ID；报告 provenance 含 `mapping_id="map-1"`、`benchmark_trace_ids=["trace-import-1"]`、`baseline_report_id`、逐字段 `metric_changes`（`source_before="estimate"` → `source_after="poc_measured"`、`applied=true`、`measured.value≈100.0`、`run_id`/`trace_id`）、`metric_source_summary.poc_measured` 含两字段、`benchmark_runs[0].found=true`、`ranking_impact.summary`。
  7. 新报告 HTML 含「阶段 7 PoC 实测来源与校准追溯」、`run-cal-1`、`trace-import-1`、`poc_measured`、`estimate`、排序影响摘要，且无 `<script`。
  8. 复算：API `POST /api/v1/benchmarks/reports/{id}/recompute` 与固定命令复算 CLI 均 `status="matched"`、`differences=[]`、`calibration_source.calibration_version_id="calver-1"`、`run_ids=["run-cal-1"]`、`metric_sources[latency]="poc_measured"`；CLI 退出码 0。
- 结果：PASSED。
- 证据位置：`tests/drills/test_pilot_drills.py:758-992`；摘要打印 `DRILL4_TRACE_IDS`。
- 最终运行 trace：`baseline_report_id=report_40102d96eabe8ea9c99fc8f6445390c0`，`simulated_version_id=calver-sim`，`calibration_version_id=calver-1`，`run_id=run-cal-1`，`benchmark_trace_id=trace-import-1`，`new_report_id=rep-d9287168a83f43424f9f68160879`，`new_recommendation_id=rec_92672c5804d043b2f33f515538d594a7`。

### 3.5 演练 5：安全负控（注入、越界路径、恶意文件、未授权外发均被阻止）

- 测试：`tests/drills/test_pilot_drills.py:1003` `test_drill5_security_negative_controls`
- 输入版本：`case_02_no_egress_no_gpu` v1.0.0（注入负控）、合成越界目录（路径负控）、`tests/fixtures/stage5` 的恶意语料生成器（恶意文件负控）、`case_09_unknown_boundary_public_api` v1.0.0（未授权外发负控）。
- 步骤与关键断言：
  1. **注入**：项目名 `HOSTILE_PROJECT="<img src=x onerror=alert(1)>"`、标题 `HOSTILE_TITLE="<script>alert('drill-page')</script>"`、假设 `HOSTILE_ASSUMPTION="<svg onload=alert(2)>"` 写入草稿；`/wizard` 与 `/wizard/{draft_id}` 页面不出现原样标签（列表页 JSON 以 `\u003c` 转义，草稿标题在解码后正确还原）；提交并生成报告后：JSON 报告保留原文字段内容，HTML 报告中三处载荷均被 `html.escape` 转义、无 `<script`/`<img src=x`/`<svg onload=`、带 CSP `default-src 'none'`。
  2. **越界路径**：`tools/analyze_documents.py` 三类请求均退出码 2 并返回机器可读错误码：`--directory ../outside/secret.txt` → `path_traversal_rejected`；`--directory input --output input/profile.json` → `output_inside_input_directory`；`--input input/sample.txt --output input/sample.txt` → `output_overlaps_input_file`；输出文件中不出现越界文件内容（`OUTSIDE_SECRET_DO_NOT_READ`），不产生输出文件，原输入/越界文件保持不变。
  3. **恶意文件**：`build_malicious_corpus` 生成含脚本 HTML、内联/填充 DTD XXE DOCX、深度嵌套 XML、ZIP 路径穿越、ZIP 炸弹、宏文档 .docm、外部关系、带 onload 的 SVG、NUL 注入文本等合成恶意语料；在进程内运行文档分析（退出码 0，隔离为失败/跳过项而非执行/泄漏）；输出画像中不出现 `PWNED_BY_MALICIOUS_SAMPLE`、`SCRIPT_TOKEN_MUST_NOT_APPEAR`、`127.0.0.1`；语料目录文件树与修改时间前后一致；stdout/stderr 无载荷泄漏。
  4. **未授权外发**：所有出域字段显式 `false`、`external_service_permission="not_allowed"`、`external_service_regions=None`，但部署要求（来自 case_09）仍无法在禁止外部服务下满足：`validate` 返回 `blocked`、`can_submit=false`，硬冲突含 `data_egress_public_api_conflict` 与 `external_service_not_allowed_conflict`；`submit` 返回 409 `wizard_draft_blocked` 且 details 中 assessment 为 blocked；`GET .../recommendation` 返回 404（不产生正式推荐/报告）。可本地化满足的保守路径由演练 2 覆盖（无 `external_service` 放置）。
  5. 全程 `offline_guard == []`。
- 结果：PASSED。
- 证据位置：`tests/drills/test_pilot_drills.py:1003-1197`；摘要打印 `DRILL5_TRACE_IDS`。
- 最终运行 trace：`draft_id=wizd_0d21865aac048330a034d198f949ac38`，`snapshot_trace=wiz_0d21865aac048330a034d198f949ac38_r1`，`report_id=report_61673d929610ae177109370fa0f430bb`，`egress_blocked_draft_id=wizd_a90d4e9354441be71e2ad0a2df8f411f`，`egress_hard_conflict_codes=["data_egress_public_api_conflict","external_service_not_allowed_conflict"]`。

## 4. 问题列表、边界说明与 blocked 项

### 4.1 新增产品缺陷

无。演练未发现需修改产品代码的缺陷。

### 4.2 遗留观察（非阻断，供下一轮参考）

1. **向导提交流程的软评分/成本为显式 unknown**：`client` 默认未挂载已知价格目录快照时，推荐 `soft_scores` 为空、`cost_estimate` 保持 unknown，未伪造金额或评分；这与「成本/评分 unknown 不伪造」的既有口径一致。演练 1 因此断言 `confidence` 非空且成本字段存在，而不要求具体金额/软评分。若下一轮希望向导路径展示已知价格/软评分，需要单独的需求确认。
2. **报告过期判定基于「新的已提交输入快照」**：仅 PATCH 草稿不会使旧报告过期（草稿提交状态另标 `draft_modified`），只有新 `submit` 产生新输入版本后旧报告才 `newer_input_snapshot_available`。演练 2 按现行契约验证，不作为缺陷。
3. **未授权外发负控在 case_09 部署要求下直接 blocked**：若企业场景要求零外发，需同时调整部署要求为本地部署（演练 2 已验证该组合可行）。
4. **无真实浏览器 DOM 验证**：注入负控在 HTTP 响应文本与 HTML 报告层面断言转义/CSP，与 t3 的边界说明一致；未引入真实浏览器执行环境。
5. **固定命令复算以子进程实际执行两次**；两次 stdout 完全一致，但运行期生成的 draft/recommendation/report ID 为 run-scoped（见各演练 trace 列表），不影响可复现性结论。

### 4.3 blocked 项（不得以内部演练冒充正式验收）

| 项目 | 状态 | 原因 / 解除条件 |
| --- | --- | --- |
| 真实企业试点（正式验收） | **blocked** | 缺少真实企业试点所需的人员、真实业务数据与相应许可/授权；本次仅完成离线脱敏内部演练。需在企业方提供授权人员、脱敏或合规数据与许可后，按正式试点流程另行验收。 |
| 外部服务与真实 LLM/OCR/监控对接验证 | **blocked（不在本任务范围）** | 阶段 8 要求全程离线、不访问外部服务；本次以零外调守卫与 fail-closed 负控覆盖，真实对接只能在获得授权后由正式试点验证。 |

## 5. 复现步骤

```powershell
# 在仓库根目录执行；全程离线
.\.venv\Scripts\python.exe -X utf8 -m pytest tests\drills -q --no-header -p no:cacheprovider --tb=short -s
```

- 预期：`5 passed`，warning 为既有 starlette `anyio.abc.BlockingPortal` 弃用告警。
- 演练文件：
  - `tests/drills/__init__.py`
  - `tests/drills/conftest.py`（`client`、`offline_guard`）
  - `tests/drills/test_pilot_drills.py`（5 条演练）
- 本次未改动产品代码、未提交 git。
