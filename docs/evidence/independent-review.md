# 阶段 8 独立复核记录（t10）

- 复核人：`reviewer`（非作者评审人；attempt `c8baa6c3-88a4-4a57-b3e3-f9b3492721aa`）
- 复核时间：2026-12-16（Asia/Shanghai）
- 复核对象：`E:\AI项目汇总\RAG_Planner` 工作区（`git HEAD 521e548d53f7534feff1dd6735c9807420f2b3b2`；工作树含阶段 1–8 未提交增量）
- 边界：全程离线、未访问外部服务/网络、未使用真实企业数据；**未修改产品代码、测试、契约、验收矩阵、发布证据或任何其他成员交付文档**；仅新增本文件。本复核不构成企业人工签认、合规批准或正式发布批准。

## 1. 复核结论

**verdict：需修订（needs_revision）。**

- **产品行为、测试真实性、安全负控辨别力、默认零外调、日志/数据最小化、注入防护、复算可复现性与发布候选数据本身均通过独立复核**，未发现阻断性的产品功能/安全缺陷，未发现伪造测试结果、伪造人工确认/签名、伪造企业试点、把 `failed` 改成 `not_applicable`、删除需求或放宽断言。
- **阻断结论的问题是最终交付文档的一致性**：t13 已在文档定稿后重跑发布候选验证（新 `release_input_digest sha256:5b7e259f…`、干净副本 278 文件、37/37、`pytest 2118 passed/183.33s`、`generated_at 2026-12-16T07:37:24Z`），但 `README.md`、`docs/acceptance-report.md`、`docs/deployment-operations.md`、`docs/human-acceptance-checklist.md`、`docs/next-iteration-backlog.md`、`docs/acceptance-matrix.yaml` 与 `docs/acceptance-matrix.summary.json` 仍把旧摘要 `48abe4a7…` / 271 文件 / 188.87s 当作当前值，或仍称 `OBS-DIGEST-01` 未关闭、发布证据“需重跑”。验收矩阵与摘要还称已存在的 `docs/acceptance-report.md` 等三份文档“尚未生成（当前不存在）”“待 t9 生成”。详见 §6（IR-01、IR-02、IR-03）。这些不是产品缺陷，但使“最终验收证据”与真实证据状态互相矛盾，需修订后再作为最终版本引用。
- 其余观察项见 §6.2；`RC-BLOCK-01/02`、`PILOT-BLOCK-01`、`EXT-BLOCK-01`、`BROWSER-BLOCK-01` 以及 4 项人工确认、6 项 NA 候选均如实保持 blocked/pending，本次复核未要求也不得将其伪造为通过或 `not_applicable`。

## 2. 独立复跑命令与结果

所有命令在 `.\.venv\Scripts\python.exe`（Python 3.12.1）下执行；未联网。两次完整 pytest 在同一最终代码树上**按顺序连续**执行，中间未修改任何被测文件（仅本复核文件写入 `docs/`，不在被测摘要集合内）。

| # | 命令（要点） | 结果 | 备注 |
|---|---|---|---|
| 1 | `.\.venv\Scripts\python.exe -X utf8 scripts\validate_acceptance_matrix.py` | 退出码 0；61 项 = 54 passed / 5 pending / 2 blocked / 0 failed / 0 not_applicable；6 项 NA 候选全部 `pending_user_confirmation`、`user_confirmed=false`；4 项人工确认 pending；22 条 issue_register（6 blocked + 15 observation + 1 follow_up） | 详见 §4 |
| 2 | `.\.venv\Scripts\python.exe -X utf8 -m pytest tests/security tests/drills tests/unit/test_reliability.py tests/unit/test_report_store_failclosed.py -q --no-header -p no:cacheprovider --tb=short` | **103 passed, 1 warning in 26.31s**（退出码 0） | 与 t8 记录的 103 passed/28.61s 一致（耗时差异为机器波动） |
| 3 | `.\.venv\Scripts\python.exe -X utf8 -m pytest -q`（第 1 次，完整套件） | **2118 passed, 1 warning in 162.50s**；0 failed / 0 skipped / 0 error；退出码 0 | 1 warning 为第三方 starlette/anyio `BlockingPortal` DeprecationWarning |
| 4 | `.\.venv\Scripts\python.exe -X utf8 -m pytest -q`（第 2 次，完整套件，紧接第 1 次之后、同一代码树） | **2118 passed, 1 warning in 159.15s**；0 failed；退出码 0 | 两次连续全量均无瞬时失败；t3 历史记录的 3 个 `recommendation_engine` 瞬时失败未复现（与 `OBS-REL-03` 记录一致） |
| 5 | `.\.venv\Scripts\python.exe -X utf8 -m pytest --collect-only -q` 按目录统计 | unit 1125 + contracts 529 + cases 279 + e2e 97 + security 83 + drills 5 = **2118** | 与全量通过数、README/报告“2015 基线 + 103 新增”一致；用例数无减少 |
| 6 | 负控后受影响测试复跑（`tests/security/test_html_injection.py tests/security/test_file_security.py tests/security/test_negative_controls.py tests/unit/test_report_store_failclosed.py`） | **26 passed, 1 warning in 8.09s** | 变异测试已全部还原（见 §3） |
| 7 | 用 `scripts/verify_release_candidate.py` 的 `tree_digest(DIGEST_TREES + DIGEST_FILES)` 重算当前摘要并与 `docs/evidence/release-candidate-run.json` 的 `source.release_input_digest` 比对 | **一致**：`sha256:5b7e259f69405917ea1e4194749394b45fdf51f3a2015a45eb061761bc780fa8` | 在两次全量和变异还原之后再次比对仍一致 |

> 未由本评审人重跑 `scripts/verify_release_candidate.py` 本身：该脚本会覆盖 `docs/evidence/release-candidate-run.json`，超出“只新增本文件”的写入范围；t13 的运行记录经 §5 的内部一致性核对与摘要重算验证，其 `verdict=pass`、37 个检查全为 `passed`、`failed_checks=[]`、`offline=true`、`temp_workspace_cleaned=true`。

## 3. 安全负控辨别力（独立变异，故意破坏→红，恢复→绿）

除成员自带的测试内负控（`tests/security/test_negative_controls.py` 3 项，使用 `monkeypatch` 在进程内临时破坏并自动还原，产品文件不被改动）外，本评审人对产品源码做了**文件级独立变异**：先备份原字节并记录 sha256，注入“旧行为/关闭防护”变异，运行目标测试，再按原字节恢复并校验 sha256，并重算发布摘要确认与证据一致。

| 代号 | 变异（临时注入的缺陷） | 目标测试 | 变异后结果（应为红） | 恢复校验 |
|---|---|---|---|---|
| A | `app/services/report_store.py` 谱系读取重新包 `try/except Exception: pass`，失败时静默降级为 `trace:`（t11 修复前行为） | `tests/unit/test_report_store_failclosed.py` | rc=1，**2 failed, 7 passed**（4.82s）：`test_lineage_read_failure_propagates_instead_of_silent_trace_downgrade`、`test_report_api_traceable_failure_when_lineage_read_fails` 失败 | 字节恢复为 True，sha256 一致 |
| B | `app/services/report_store.py` 新鲜度/过期读取重新静默回退（t12 修复前行为） | `tests/unit/test_report_store_failclosed.py` | rc=1，**3 failed, 6 passed**（5.21s）：含 `test_report_freshness_propagates_wizard_table_read_failure[wizard_drafts-wizard_drafts]`、`test_report_api_freshness_read_failure_returns_traceable_500` | 字节恢复为 True，sha256 一致 |
| C | `app/services/report_export.py` 关闭 HTML 转义（注入未转义内容） | `tests/security/test_html_injection.py` | rc=1，**3 failed, 5 passed**（3.78s）：含 `test_html_report_never_loads_remote_resources_from_fields`、`test_api_report_html_escapes_profile_and_device_fields` | 字节恢复为 True，sha256 一致 |
| D | `tools/document_analyzer/office_parser.py` 移除 UTF-16/32 编码 DTD 扫描（t3 修复前行为） | `tests/security/test_file_security.py`、`tests/security/test_negative_controls.py` | rc=1，**4 failed, 9 passed**（1.26s）：含 `test_dtd_entity_declarations_rejected_in_every_encoding[utf-16-be-UTF-16BE]` 与对应负控 | 字节恢复为 True，sha256 一致 |

- 四个变异均使测试**按预期变红**，证明 t11/t12、HTML 注入转义、UTF-16/32 DTD 防护的测试具备辨别力；恢复后受影响测试 26 passed（§2 #6），发布输入摘要重算仍为 `sha256:5b7e259f…`（§2 #7）。
- **工作区无破坏代码残留**：恢复前后文件 sha256 相同；工作区无 `*.bak`/`*.orig`/`*.rej`/`~` 备份文件；产品源码中未检出 `MUTANT`/`MUTATION`/`NEGATIVE_CONTROL`/`do not commit` 等标记（`deliberately` 命中均为既有合法注释，如 `scoring_engine.py:82`、`tier_selection.py:4` 等）；当前源码与发布摘要一致，且两次全量均通过。

## 4. 验收矩阵、人工确认与证据真实性

- **矩阵状态统计**（校验脚本退出码 0，与 `docs/acceptance-matrix.yaml` 一致）：61 项 = **54 passed / 5 pending / 2 blocked / 0 failed / 0 not_applicable**；`by_acceptance_type`：`automated_test` 53（全 passed）+ `manual_check` 4（1 passed / 1 pending / 2 blocked）+ `human_confirmation` 4（全 pending）。
- **没有把 failed 改成 not_applicable**：`not_applicable` 为 0；6 项 `NA-001`~`NA-006` 全部 `pending_user_confirmation`、`user_confirmed=false`，未生效。关联项（`ACC-COMP-005`、`ACC-SEC-005`、`ACC-SEC-012`、`ACC-POC-004`、`ACC-POC-001`、`ACC-COMP-004` 等）为 `passed`，但通过范围仅限“事实核验/协议与不变量/离线演练”，带 `not_applicable_candidate` 指向对应 NA 候选，notes 明确候选未生效、未标为不适用也未标为已实现（例如 `ACC-COMP-005` 只验证“无 LLM 解释器、无隐藏 LLM 调用、主流程不依赖 LLM”）；没有任何条目的状态被改为 `not_applicable`。
- **人工确认未被伪造**：`docs/human-acceptance-checklist.md` 共 54 处“待填写”，签署页为空；4 项 `human_confirmation`（`ACC-INPUT-007`、`ACC-COMP-001/002/003`）均为 `pending`（`evidence_class=enterprise_declaration`/`human_review`），清单无签名、无批准记录、无默认同意。4 项 `manual_check` 中仅 `ACC-OPS-003` 为 `passed`（`evidence_class=system_verified`，由发布验证记录与文档核对完成，notes 明确“非独立人工复核签名”）；`ACC-REPORT-006` pending（真实浏览器检查）、`ACC-OPS-002` blocked（RC-BLOCK-01/02）、`ACC-OPS-005` blocked（DOC-BLOCK-01，见 IR-02）。未发现伪造企业试点：`PILOT-BLOCK-01` 保持 blocked，5 条演练明确为内部离线脱敏演练，不冒充企业验收。
- **需求/断言未被删减或放宽**：阶段 7 基线 2015 + 阶段 8 新增 103（security 83 = 隐私/边界 54 + 注入/文件/API 29；drills 5；test_reliability 6；test_report_store_failclosed 9）= 2118，`--collect-only` 统计与全量通过数一致；`tests/cases` 279 项（10 案例 11 变体硬断言）在全量中通过；未发现跳过/xfail 增多。
- **证据文件与声明一致**：`docs/evidence/privacy-boundary.md`、`injection-file-api.md`、`reliability.md`、`e2e-drills.md`、`release-candidate.md` 的核心计数与本次独立复跑一致（54 + 29 + 6 + 9 + 5 = 103；总 2118；发布 37/37）。
- **矩阵文本本身存在过期陈述**（不影响上述状态统计的真实性，但影响“最终文档一致”）：详见 §6 IR-02，例如矩阵 `actual_result` 仍称三份 t9 文档“尚未生成（当前不存在）”、`owner_role/notes` 仍写“待 t10”，而它们已存在且 t10 已完成；`issue_register` 的 `OBS-DIGEST-01` 仍记旧摘要/271 文件。

## 5. 关键安全与可靠性属性核对

1. **默认零外调 / 未授权外发为零**
   - `tests/drills/conftest.py` 的 `offline_guard` 在测试内拦截 `socket.create_connection`、`socket.getaddrinfo`、`urllib.request.urlopen`、`http.client.HTTPConnection.connect`/`HTTPSConnection.connect` 及 `socket.socket.connect/connect_ex`，只放行 `127.0.0.1`/`::1`/`localhost`，teardown 断言 `attempts == []`；5 条演练均断言 `offline_guard == []`（即 0 次非回环外联尝试）。演练测试独立复跑通过（包含在全量 2118 中）。
   - 静态审计：产品代码 `app/`、`tools/` 无网络客户端导入、无 subprocess 调用、无真实密钥（测试中仅假值）；仅 `scripts/verify_release_candidate.py:50,56-57` 导入 `socket`/`urllib` 供离线探针使用；脚本自身 `static_audit` 记录 `network_imports=["<none>"]`、`wildcard_binds=["<none>"]`。
   - `ExternalRealAdapter` 默认禁用/无内置传输，CLI 不注入 transport（fail-closed）；`tests/security/test_offline_zero_external.py` 等零外调用例通过。
2. **硬约束违规为零**：`tests/cases` 279 passed（10 案例 11 变体硬断言）；5 条演练中 drill3（硬预算冲突）为 `no_suitable_solution`、各档 `not_generated`、附排除原因与解除条件，偏好重排仍不出方案；drill5 禁止外发 + 不可满足部署要求时 validate `blocked`、submit `409 wizard_draft_blocked`、无推荐/报告；`unknown` 边界走保守分支而非“未知即允许”。
3. **日志与数据最小化**：发布验证 run JSON 中 `run1/run2: request log does not contain profile project name/trace id`（`project_name=false`、`profile_trace_id=false`，line_count=21）；隐私证据覆盖请求/访问日志、422/404/500 错误体、数据库与导出、source_label 的最小化测试（54 项通过）。
4. **报告/页面注入防护**：`tests/security` 29 项（注入/文件/API）通过；HTML 转义、页面无脚本/无外部资源、CSP 静态与 JS 汇审计；独立变异 C 证明转义测试可区分破坏（§3）。
5. **复算可复现**：演练 drill1/drill4 固定 CLI 复算 `matched`；发布验证 run1/run2 各 `matched`（比较 3300 字段、差异 0、仅忽略 `$.created_at`），两轮推荐 id/正文/追溯、报告 id、去 `created_at` 正文摘要（`a4ccecf2…`）与 HTML 规范化摘要一致；原始 `report_digest`/导出字节唯一差异来自既有契约内嵌的报告生成墙钟时间（`report_engine.py:716`），未被当作差异掩盖；本次未改产品契约。
6. **t11/t12 修订未引入回归**：变异 A/B 证明 `report_store` fail-closed 测试能捕获旧静默回退；当前实现下完整测试两次通过；`app/services/report_store.py` 的静默兜底未被恢复；与 `docs/evidence/reliability.md` §11/§12 描述一致。
7. **合规表述**：全部交付 md 未发现“已通过验收/已认证/已合规/生产就绪/可正式上线/已签认”等越界承诺；多处显式声明“不宣告正式验收通过、不是生产批准、不构成合规结论”“不伪造签名/批准”“模拟运行零风险但不可校准”“实际企业试点 blocked”。合规边界表述合格。

## 6. 发现清单

### 6.1 需修订（阻断“最终验收文档”一致性）

#### IR-01（medium）发布候选摘要/测试耗时/证据状态在多份最终交付文档中过期，与 t13 刷新后的证据矛盾

- **现状事实（t13 刷新后，本次重算验证）**：`docs/evidence/release-candidate-run.json` 的 `generated_at=2026-12-16T07:37:24.037665+00:00`、`release_input_digest=sha256:5b7e259f69405917ea1e4194749394b45fdf51f3a2015a45eb061761bc780fa8`、干净副本 278 文件、37/37 检查通过、`pytest 2118 passed in 183.33s`、`verdict=pass`；`docs/evidence/release-candidate.md:46,48,90,192,205-208` 与 `docs/release-candidate.md:34,120,153` 已按此刷新（NA-001 措辞也已改为 `pending_user_confirmation`、未标 `not_applicable`）。
- **仍按旧状态书写的文档（文件:行）**：
  - `README.md:810`、`:1084`、`:1100`：把 `188.87s`（t6 时点）称为阶段 8 最终干净副本基线；`README.md:1127`：仍以 `sha256:48abe4a726061df662cc34c2f0f46b65619be58032140c2dc2b942bc26b60e71` 为当前 `release_input_digest`；`README.md:1056` 仍称“尚待 t10 独立复核”。
  - `docs/acceptance-report.md:23`（t6 干净副本 188.87s）、`:64`（ACC-OPS-005 待 t10 与发布摘要刷新）、`:111`（blocked 原因称摘要已过期需重跑）、`:140`/`:144`/`:264`/`:265`（271 文件/188.87s 作为最终基线）、`:285-289`（§7.4 整节称 `OBS-DIGEST-01` 未关闭、须重跑、列为 `NB-DEF-01` P0）、`:310`（`DOC-BLOCK-01` 仍待重跑发布验证）、`:334`（仍以重跑刷新摘要为前置）、`:345`（把“发布证据刷新”列为正式验收前置）。
  - `docs/deployment-operations.md:128`（仍以 `48abe4a7…` 为当前 `release_input_digest`）、`:266`（188.87s 为基线）。
  - `docs/human-acceptance-checklist.md:24`（t6 发布候选取证 + OBS-DIGEST-01 需重跑）、`:91`（`HC-T-02` 因摘要过期置 blocked）、`:110`（`HC-P-02` 发布证据待刷新）。
  - `docs/next-iteration-backlog.md:28`（`NB-BLK-03` 仍以 P0 列 `OBS-DIGEST-01` 待重跑并引用旧摘要/271）、`:44`（`NB-DEF-04` 仍在等 t10 连续全量复核结论）、`:142-143`（阶段 8 收尾/独立复核待办仍写“待 t10”）。
  - `docs/acceptance-matrix.yaml:2096,2098`（`ACC-OPS-001` notes 引旧摘要/挂 `OBS-DIGEST-01`）、`:2214,2217`（`ACC-OPS-004` notes 称摘要过期须重跑）、`:2656-2666`（`OBS-DIGEST-01` 仍为待重跑的 follow_up，记旧摘要/271）；`docs/acceptance-matrix.summary.json:508-516` 同步含旧摘要/271。
- **影响**：最终验收报告、README、运维文档、人工确认清单与反馈清单对“当前发布证据是否有效、哪个摘要是当前值”给出互相矛盾的陈述；读者按 README/验收报告会误以为发布验证尚未对最终文档快照重跑（或重跑时使用了旧摘要作为当前值），供应商/企业复核无法据以引用唯一证据版本。
- **要求修订**：文档责任人在不改动 `release-candidate-run.json` 的前提下，将上述位置统一为当前事实：`release_input_digest sha256:5b7e259f…`、干净副本 278 文件（t13 运行时时点）、`37/37`、`pytest 2118 passed/183.33s`；将 `OBS-DIGEST-01` 标记为已由 t13 刷新解决/关闭（保留旧摘要 `48abe4a7…`/271 仅作历史记录），移除已不成立的“必须重跑发布验证才能引用”的阻断/前置条件；同步修正 `NB-BLK-03`、`NB-DEF-01`（如有）等条目的状态与优先级，但 **`RC-BLOCK-01/02` 保持 blocked 不变**（未被 t13 解除）。文档定稿时需注意 t10 新增本文件后干净副本若再重跑将计入本文件（见 §6.2 OB-01）。
- **复现**：`Select-String -Path README.md,docs\*.md,docs\acceptance-matrix.yaml,docs\acceptance-matrix.summary.json -Pattern '48abe4a7|188\.87|271 个文件|271 文件|OBS-DIGEST-01|待重跑'`；对照 `docs/evidence/release-candidate-run.json` 的 `generated_at/source.release_input_digest/clean_copy.file_count/checks` 与 `docs/evidence/release-candidate.md` §10。

#### IR-02（medium）验收矩阵与摘要仍称已交付文档“尚未生成/待 t9”，`ACC-OPS-005` 的 blocked 依据与事实不符

- **位置**：`docs/acceptance-matrix.yaml:2242`（`ACC-OPS-005.actual_result`：“`docs/acceptance-report.md`、`docs/human-acceptance-checklist.md`、`docs/next-iteration-backlog.md` 尚未生成（当前不存在，…待 t9 补齐）”——这三份文档已于 t9 交付并存在于 `docs/`）；`:2249-2250`（`owner_role`/`notes` 仍写“独立评审人（t10 待）”“解除条件：t9 生成并核对 3 份文档”）；`:420`、`:2285`、`:2316`、`:2319`、`:2351`、`:2354`、`:2392`、`:2398`、`:2435`、`:2510-2513`（证据位置与 issue_register 文本仍写 `docs/human-acceptance-checklist.md`/`docs/evidence/independent-review.md`“待 t9 生成 / 待 t10 独立复核”）；`docs/acceptance-matrix.summary.json:206,214,254,274,284,353`（同样的过期文本，如第 254 行对称复制了“三份文档尚未生成”）。
- **影响**：验收矩阵是“权威状态清单”，其中 `ACC-OPS-005` 的 blocked 原因（文档不存在）已不成立，且大量 `owner_role/notes/evidence` 指向已完成的任务；t10 完成后仍将复核描述为“待 t10/待生成”，使矩阵不能如实反映当前交付状态，构成文档一致性缺陷（未影响 54/5/2/0/0 的计数本身与任何 `passed` 的依据）。
- **要求修订**：在 t10 结论落盘后回填矩阵与摘要：删除/改写“尚未生成（当前不存在）/待 t9 生成”的表述；按实际状态处理 `ACC-OPS-005` 与 `DOC-BLOCK-01`（文档存在 + t10 复核结论为需修订 → 在 IR-01/IR-02/IR-03 修订并复核前保持 blocked 或如实记录未通过，不得改为 passed；修订完成后由授权复核更新）；将 `owner_role/notes` 中“独立复核待 t10”改为已复核结论；更新 issue_register 中 `DOC-BLOCK-01` 解除条件与 `OBS-DIGEST-01` 状态；同步重生成 `docs/acceptance-matrix.summary.json` 并通过 `scripts/validate_acceptance_matrix.py` 校验（含负控语义不被放宽）；**不得**更改 `failed`/`pending`/`blocked` 为 `not_applicable`，不得改动 4 项人工确认与 6 项 NA 候选的 pending 状态。
- **复现**：`Select-String -Path docs\acceptance-matrix.yaml,docs\acceptance-matrix.summary.json -Pattern '尚未生成|待 t9|待 t10|t10 待|t10 待生成|独立复核待'`；`Test-Path docs\acceptance-report.md,docs\human-acceptance-checklist.md,docs\next-iteration-backlog.md,docs\evidence\independent-review.md`（均存在）。

#### IR-03（low）验收报告中关于 release-candidate §6.9 的“口径提示”已过期

- **位置**：`docs/acceptance-report.md:124`（称 `docs/release-candidate.md` §6 第 9 条写作“可选 LLM 解释器未实现：相关能力标记为 `not_applicable`，待产品确认”，并建议下次刷新时修正）。
- **事实**：t13 已修正为 `docs/release-candidate.md:153`：“**候选 NA-001，保持 `pending_user_confirmation` 待用户确认，未标记为 `not_applicable`**，也未标为已实现（与验收矩阵 NA-001..NA-006 一致）”。
- **影响**：验收报告向读者提示一个已不存在的不一致，并留下一个已完成的“NB-DEF-06”式待办，属低风险文档残留。
- **要求修订**：将该提示改为“已于 t13 修正，与矩阵 NA-001 一致；仍为候选、未生效”，或删除该提示并同步 backlog 中对应条目状态（若存在）。
- **复现**：`Select-String -Path docs\acceptance-report.md,docs\release-candidate.md -Pattern '§6 第 9 条|not_applicable|NA-001'`。

### 6.2 非阻断观察项（记录，不单独要求修订）

- **OB-01（文档计数时效）**：`docs/` 不在 `verify_release_candidate.py` 的 `DIGEST_TREES/DIGEST_FILES` 中（其内容仅影响输入摘要之外的文件），但 `docs/` 会被复制进干净副本并计入 `clean_copy.file_count`。`release-candidate-run.json` 记录 278 文件是 t13 运行时点值；本次新增 `docs/evidence/independent-review.md` 后若重跑，干净副本计数将为 279（发布输入摘要仍应为 `5b7e259f…`）。建议相关文档明确“278 为 t13 运行时点值，docs/ 不计入 `release_input_digest`”，避免下一次复核误以为摘要失效或文件数漂移；无需为此修改发布契约。
- **OB-02（tests 树摘要变化归因）**：t13 已如实记录 `tests` 树摘要 `afad20f2…→22572c74…` 而同期无测试源文件修改，原因未进一步定位；本次无法用被覆盖的旧运行 JSON 逐文件复核，仅确认当前 `release_input_digest` 与实际工作区一致且 2118 项两次全量通过、零失败。维持 t13 的如实记录，不影响发布 `pass` 结论。
- **OB-03（工作区遗留探针输出）**：仓库根存在未跟踪文件 `.tmp_probe13_out.txt`、`.tmp_probe14_out.txt`、`.tmp_probe15_out.txt`（2026-12-16 14:29）与 `baseline_pytest.txt`（13:44），内容为阶段 8 成员手工探针/基线输出；它们不属于产品/测试/契约代码，未被 `.gitignore` 覆盖，也未被发布验证的干净副本 `includes` 复制，不构成破坏代码残留或发布污染。建议交付前删除或移出工作区（或加入 `.gitignore` 的本地临时产物模式），保持交付工作区整洁。
- **OB-04（历史瞬时失败）**：t3 首轮全量的 3 个 `recommendation_engine` 瞬时失败未在本次两次连续全量中复现（两次均 2118 passed），与 `OBS-REL-03`/`NB-DEF-04` 记录一致；按任务要求如实保留该观察项供后续排查（不删除/不放宽测试、不以“重跑通过”掩盖其历史记录）。建议 `HC-T-11` 与 `ACC-OPS-004` 的 notes 在 IR-01/IR-02 修订时同步写入“t10 独立复核连续两次全量 2118 passed（162.50s / 159.15s），未复现瞬时失败”的事实。
- **OB-05（未由本评审人重做的验证）**：受离线与“仅新增本文件、不改证据”的范围约束，本评审人未重跑 `scripts/verify_release_candidate.py`（会覆盖运行记录 JSON）、未重做“干净副本+全新 venv”完整流程、未做真实浏览器 DOM/CSP 执行验证、未复现真实 SQLite ENOSPC；这些分别已有 t13 运行记录与 `BROWSER-BLOCK-01`/`OBS-REL-*` 如实标注。本评审人已做的是：重算摘要并比对、核对 run JSON 内部一致性、独立两次全量、103 项定向复跑、4 组文件级变异负控、矩阵校验、人工确认/合规/一致性检查。

## 7. 结论与后续动作建议

1. **系统侧事实通过**：离线安全/可靠性/演练/全量回归、负控辨别力、默认零外调、日志与报告最小化、注入防护、复算可复现、发布候选 37/37 与摘要一致性，均有可复核证据；无产品阻断缺陷。
2. **需修订文档后方可作为最终验收证据引用**：按 IR-01、IR-02、IR-03 修订 `README.md`、`docs/acceptance-report.md`、`docs/deployment-operations.md`、`docs/human-acceptance-checklist.md`、`docs/next-iteration-backlog.md`、`docs/acceptance-matrix.yaml` 与 `docs/acceptance-matrix.summary.json`，统一到 t13 后的事实与 t10 复核结论；修订属文档层，不需要改动产品代码、测试、契约或 `docs/evidence/release-candidate-run.json`（如后续重跑发布验证，需按 t13/README 流程并保留新运行记录；`RC-BLOCK-01/02` 仍 blocked）。
3. **修订完成后**：需由授权复核人（或 captain 重新指派独立复核）对修订后的文档与矩阵回填再核对一次；在此之前，`ACC-OPS-005`/`DOC-BLOCK-01` 不应改为 passed，4 项人工确认、5 项 pending、2 项 blocked 与 6 项 NA 候选保持原状；不得对外宣称正式验收通过、合规或可上线。
4. 本文件为独立复核记录，不构成人工签认；如需进一步取证，可按 §2 复跑命令与 §6 的 `Select-String` 复现项逐条核对。

## 8. 复核声明

- 本评审人未参与阶段 8 产品代码、测试、演练、发布脚本、验收矩阵及交付文档的编写；本复核为独立非作者复核。
- 复核期间未联网、未调用外部服务、未接触真实企业数据；未修改任何产品/测试/契约/文档（仅新增本文件）。
- 所有命令与结果均为本次实际运行所得；命令耗时以输出为准，与既有文档的耗时差异属机器波动，不计为不一致缺陷（摘要/文件数/状态的事实性过期除外，见 IR-01）。
- 发现按严重度排序：IR-01（medium）、IR-02（medium）、IR-03（low）；观察项 OB-01~OB-05 不单独阻断。

— reviewer，2026-12-16

---

## 复核第 2 轮（IR 返工复核，t16）

- 复核人：`reviewer`（非作者评审人；attempt `20404fd4-360b-4fb5-ad10-fb9fbaddc0d6`）
- 复核时间：2026-12-16（Asia/Shanghai）
- 复核对象：t15 文档修订后的工作区（`README.md`、`docs/*.md`、`docs/acceptance-matrix.yaml`、`docs/acceptance-matrix.summary.json` 等）；本节为追加记录，**保留上文 §1–§8 第一轮原始记录不改写**。
- 边界：全程离线、未访问外部服务/数据；**本轮只追加本节到本文件**，未改矩阵、交付文档、产品代码、测试、契约或发布证据；本复核不构成人工签认、合规批准或正式发布批准。

### 9. 第 2 轮结论

**verdict：仍需修订（needs_revision）。**

- **IR-02、IR-03、IR-04 已关闭；IR-01 的文本修订已完成，但因 t15 修订了 `README.md` 而重新触发发布摘要失配（新发现 IR-05，阻断收口）**。
- **IR-05**：`README.md` 属于 `scripts/verify_release_candidate.py` 的 `DIGEST_FILES`。t15 为修正 IR-01 修改了 `README.md`（mtime `2026-12-16 15:58:03`），但未重跑发布验证，因此当前工作区实际 `release_input_digest` 已变为 `sha256:212be3d25dc9952b70e6dfd02bc6bc1eaa9b86d8ff1e58acf97350d751468ca0`，与 `docs/evidence/release-candidate-run.json` 及所有文档现在宣称的当前值 `sha256:5b7e259f…`（t13）**不一致**。这是“README 内嵌精确 digest”的自引用问题：任何 README 文本修订都会改变摘要。文档现在把 `5b7e259f…`/278 文件/183.33s 当作当前事实，但它们已再次过期。
- 因 IR-05，`ACC-OPS-005` 与 `DOC-BLOCK-01` **不得收口**，继续 `blocked`；`t14` 收口需待 IR-05 修复并复核通过之后。4 项人工确认保持 `pending`、6 项 NA 候选保持 `pending_user_confirmation`（`user_confirmed=false`）、`RC-BLOCK-01/02` 保持 `blocked`，本轮复核未要求也不得改动。

### 10. 逐条核验（对照第一轮 IR 定位）

- **IR-01（文本层面已修订，但被 IR-05 重新打破）**：
  - 旧摘要 `48abe4a7…`/271 文件/188.87s 现在只在“历史节点/仅作历史”语境出现：`README.md:810,1084,1100,1127`、`docs/acceptance-report.md:140,144,163,263,264,287,288`、`docs/deployment-operations.md:128,266`、`docs/human-acceptance-checklist.md:24,91,110`、`docs/next-iteration-backlog.md:28`、`docs/acceptance-matrix.yaml:205,2096,2130,2204,2214,2660`、`docs/acceptance-matrix.summary.json:243,510` 等；未见把旧值当作当前值。
  - `OBS-DIGEST-01` 已标为 t13 关闭：`docs/next-iteration-backlog.md:5,28,142`、`docs/human-acceptance-checklist.md:24,67,91,110`、`docs/acceptance-report.md:128,132,285-288,315,334,343`、矩阵 `issue_register` 中 `OBS-DIGEST-01` 状态为 `closed`、`docs/acceptance-matrix.summary.json` 同步 `closed`。
  - “干净副本 278 文件（t13 时点；新增 `docs/evidence/independent-review.md` 后重跑为 279，`docs/` 不计入 digest）”的时点说明已写入 `README.md:1127`、`docs/human-acceptance-checklist.md:24,91`、`docs/acceptance-matrix.yaml:2096`、`docs/acceptance-matrix.summary.json:510` 等。
  - `RC-BLOCK-01/02` 在矩阵与 summary 中仍为 `blocked`，未被误标为通过或解除。
  - 问题：t15 把 `README.md`（digest 覆盖文件）改为引用 `5b7e259f…` 后，当前实际 digest 已变化（见 IR-05）。
- **IR-02（已关闭）**：三份 t9 文档 `docs/acceptance-report.md`、`docs/human-acceptance-checklist.md`、`docs/next-iteration-backlog.md` 与 `docs/evidence/independent-review.md` 均存在；`docs/acceptance-matrix.yaml` 与 `docs/acceptance-matrix.summary.json` 中已无“尚未生成/当前不存在/待 t9 生成/待 t10 独立复核”的残留（独立 grep 仅在本文件 §6 历史记录中命中第一轮原文）。`ACC-OPS-005` 仍为 `blocked`、`DOC-BLOCK-01` 仍为开放 `blocked`，其 notes 已如实记录“t10 复核 `verdict=needs_revision`；t15 已完成 IR-01/02/03 修订、待返工复核；返工复核通过前保持 blocked”。4 项人工确认（`ACC-INPUT-007`、`ACC-COMP-001/002/003`）保持 `pending`；6 项 NA 候选全部 `pending_user_confirmation`、`user_confirmed=false`；未发现伪造签认或把 failed 改为 not_applicable。标注说明见 IR-06。
- **IR-03（已关闭）**：`docs/acceptance-report.md:124` 已改为“已由 t13 修正为候选 `NA-001` 保持 `pending_user_confirmation`，与 `docs/release-candidate.md:153` 一致；当前没有任何条目被标为 `not_applicable`；此前不一致已按 `NB-DEF-06` 关闭”。
- **IR-04（已关闭）**：根目录 `.tmp_probe13_out.txt`、`.tmp_probe14_out.txt`、`.tmp_probe15_out.txt`、`baseline_pytest.txt` 经 `Test-Path` 复核均为 `False`（已删除）。

### 11. 本轮独立命令与结果

| # | 命令（要点） | 结果 |
|---|---|---|
| 1 | `.\.venv\Scripts\python.exe -X utf8 scripts\validate_acceptance_matrix.py` | 退出码 0；`items: 61  candidates: 6`；`by_status: {'passed': 54, 'pending': 5, 'blocked': 2}`；`by_acceptance_type: {'automated_test': 53, 'human_confirmation': 4, 'manual_check': 4}`；`by_category` 9 类齐全；`[OK] 验收矩阵校验通过` |
| 2 | 解析 `docs/acceptance-matrix.yaml` 与 `docs/acceptance-matrix.summary.json` 独立比对 | YAML `items=61`、状态计数 54/5/2 与 summary 的 `by_status` 一致；`matrix_version=1.1.0`；4 项 `human_confirmation` 均 `pending`；6 项 NA 候选均 `pending_user_confirmation`、`user_confirmed=false`；`issue_register`：`RC-BLOCK-01/02` blocked、`DOC-BLOCK-01` blocked、`OBS-DIGEST-01` `closed` |
| 3 | `grep '48abe4a7\|188\.87\|271\|OBS-DIGEST-01\|待重跑'`（README/docs/*.md）与 `grep '尚未生成\|待 t9\|待 t10\|待重跑\|...'`（docs/*.yaml、summary.json） | md 中仅历史/已关闭语境；yaml/json 中无“尚未生成/待 t9/待 t10/待重跑”残留；独立复核历史段落（本文件 §6）按约定保留旧文本 |
| 4 | 用 `scripts/verify_release_candidate.py` 的 `tree_digest(DIGEST_TREES + DIGEST_FILES)` 重算当前 `release_input_digest` 并对比 `docs/evidence/release-candidate-run.json` | **不一致**：重算 `sha256:212be3d25dc9952b70e6dfd02bc6bc1eaa9b86d8ff1e58acf97350d751468ca0`；run.json `source.release_input_digest = sha256:5b7e259f69405917ea1e4194749394b45fdf51f3a2015a45eb061761bc780fa8` |
| 5 | 逐树重算并与 run.json `source.tree_digests` 对比 | 10 棵树全部一致：`app e7abc3ed…`、`architectures 01f4be26…`、`catalogs 8e1b2662…`、`cases e34e0c5a…`、`contracts 68ab75ea…`、`examples 3feb974a…`、`rules ae31238c…`、`scripts c0b63829…`、`tests 22572c74…`、`tools 663ad05f…`；`DIGEST_FILES` 含 `README.md`；当前 `README.md` 原始 sha256 `3c0afa44ececf273879316ddc7712d508b7c74a0f78396a7df2e2472366b7d03`（168821 字节，mtime 2026-12-16 15:58:03），即失配来源为 t15 修改 README |
| 6 | 核对发布证据是否被 t15 改动 | `docs/evidence/release-candidate-run.json` mtime `2026-12-16 15:40:56`、`docs/evidence/release-candidate.md` mtime `15:42:42`（均早于 t15 的 15:58 修改，未被改动）；run.json `checks 37/37 passed`、`verdict=pass`、`failed_checks=[]`、`offline=true`、`temp_workspace_cleaned=true`；10 棵 digest 树与 t13 记录一致，说明 t15 未改产品代码/测试/契约/脚本/工具等 |
| 7 | `Test-Path` 检查 IR-04 四个根目录临时文件 | 全部 `False`（已删除） |

> 说明：本轮范围是文档一致性与发布摘要核对，未重复 t10 的两次完整 pytest/变异负控；那些结论的依据是 §2/§3，且本轮树摘要核对确认 10 棵代码/测试树与 t13 记录一致。

### 12. 本轮发现

#### IR-05（阻断收口，severity: high；t15 修订 README 导致发布输入摘要再次失效）

- **位置**：`README.md:810,828,1056,1084,1100,1116,1127`（t15 改写的发布事实/矩阵状态/摘要文本）；`docs/evidence/release-candidate-run.json:source.release_input_digest`（仍为 `5b7e259f…`）；`scripts/verify_release_candidate.py` 的 `DIGEST_FILES` 含 `README.md`。
- **事实**：t15 在 15:58 修改了 `README.md`（`README.md` 同时被复制进干净副本并计入 `release_input_digest`），但未重跑 `scripts/verify_release_candidate.py`。本轮重算：当前 `release_input_digest = sha256:212be3d25dc9952b70e6dfd02bc6bc1eaa9b86d8ff1e58acf97350d751468ca0`；run.json 与所有文档宣称的当前值为 `sha256:5b7e259f…`；10 棵 digest 树全部未变，失配仅来自 `README.md`。这形成自引用循环：README 内嵌精确 digest，则任何 README 文本修订都会使 digest 过期，而 digest 又必须反映 README。
- **影响**：发布验证记录不再对应当前被测输入；README/验收报告/运维/人工清单/backlog/矩阵/summary 中“当前发布证据摘要 `5b7e259f…`、干净副本 278 文件、2118 passed/183.33s”的陈述再次不成立（干净副本若现在重跑还会因新增 `docs/evidence/independent-review.md` 变为 279 文件）。`ACC-OPS-005`/`DOC-BLOCK-01` 的收口条件未满足。
- **要求修订（按 captain 方向，不改 `release-candidate-run.json`、不回退 README）**：
  1. `README.md` 不再内嵌易变的精确 `release_input_digest`/测试耗时/干净副本文件数/可变矩阵状态计数，改为指向 `docs/evidence/release-candidate-run.json`（发布证据机读记录）与 `docs/acceptance-matrix.summary.json`（矩阵状态机读摘要），仅保留稳定的阶段性描述；
  2. README 定稿后由 release 责任人重跑 `scripts/verify_release_candidate.py` 生成新 `release_input_digest` 与新运行记录（新 digest 不写回 README），把精确 digest/文件数/耗时只写在 `docs/`（`docs/` 不计入 `release_input_digest`）；
  3. 同步 `docs/acceptance-report.md`、`docs/acceptance-matrix.yaml`、`docs/acceptance-matrix.summary.json`、`docs/deployment-operations.md`、`docs/human-acceptance-checklist.md`、`docs/next-iteration-backlog.md` 中的新 digest/新时点说明（278→279 等），再提交独立复核。
  4. 修复并复核通过前 `ACC-OPS-005`/`DOC-BLOCK-01` 保持 `blocked`；`RC-BLOCK-01/02` 保持 `blocked` 不变。
- **复现**：`\.\.venv\Scripts\python.exe -X utf8 -c "import json,importlib.util,pathlib; spec=importlib.util.spec_from_file_location('v','scripts/verify_release_candidate.py'); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m); d=m.tree_digest(m.DIGEST_TREES+m.DIGEST_FILES, pathlib.Path('.').resolve()); run=json.loads(pathlib.Path('docs/evidence/release-candidate-run.json').read_text(encoding='utf-8')); print(d, run['source']['release_input_digest'], d==run['source']['release_input_digest'])"` → 输出 `sha256:212be3d2…`、`sha256:5b7e259f…`、`False`。

#### IR-06（low；返工复核任务编号标注不准确）

- **位置**：`docs/acceptance-report.md:111`（“待返工复核（t14）”）、`:310`（“待返工复核（t14）通过后关闭”）；`docs/acceptance-matrix.yaml:2242,2249,2250`（同）；`docs/next-iteration-backlog.md:29,142,150`（“待返工复核（t14）”）。
- **事实**：第二轮独立复核任务是 `t16`；`t14` 是复核通过后的收口任务（ACC-OPS-005 改 passed、DOC-BLOCK-01 关闭）。现文本把 `t14` 写成复核任务本身。
- **影响**：仅任务编号引用不准确，不影响状态与证据；但在 IR-05 返工时一并修正为“待独立复核（t16）通过后由 t14 收口”。

#### 本轮观察项（不单独要求修订）

- **OB-06（run.json/脚本中 NA-001 叙事残留）**：`docs/evidence/release-candidate-run.json:841` 的 `known_limitations` 与 `scripts/verify_release_candidate.py:1654` 仍含 `"Optional LLM interpreter is not implemented (not_applicable / pending confirmation)."`；与文档/t13 修正后的“候选 NA-001 保持 `pending_user_confirmation`、未标 `not_applicable`”措辞略有歧义。run.json 为 t13 机读记录且（按本轮要求）不得改动；脚本属于 DIGEST_TREES，若顺手改脚本会再次改变摘要——建议在 IR-05 的重跑周期中一并评估该文案，若不改则在文档中注明其指“候选待确认”。不阻断。
- **OB-07（矩阵/摘要仍保留 t10 当时结论措辞）**：矩阵与 summary 的 notes 多处为“t10 独立复核已完成（verdict=needs_revision；IR-01/02/03 已修订、待返工复核）”，这是 t10 结论的如实记录；IR-05 修复后需在下一轮复核记录中更新为“t16 needs_revision（IR-05）→ t17 pass”等真实结论，不能把第一轮 needs_revision 改写掉。

### 13. 第 2 轮后续动作

1. **IR-05 修复**：按 §12 IR-05 的 (1)(2)(3) 执行；不得修改 `docs/evidence/release-candidate-run.json` 以“对齐”当前 README，也不得回退 README 到旧文本。
2. **IR-06**：在同步文档时一并把“返工复核（t14）”更正为“独立复核（t16，需修订）/ 下一轮独立复核通过后由 t14 收口”。
3. **收口限制**：在 IR-05 修复并再次独立复核 `verdict=pass` 之前，`ACC-OPS-005`/`DOC-BLOCK-01` 保持 `blocked`，`t14` 不得收口；4 项人工确认、6 项 NA 候选、`RC-BLOCK-01/02` 均维持原状。
4. 复核通过后，`t14` 可依据复核结论将 `ACC-OPS-005` 改为 `passed`、关闭 `DOC-BLOCK-01`，并同步矩阵摘要；`not_applicable` 保持 0，人工确认项不得代签。

— reviewer，2026-12-16（复核第 2 轮，t16）

---

## 复核第 3 轮（IR-05/06 复核，t20）— verdict: pass

- **复核人**：reviewer（非作者独立评审人，任务 t20，attempt `04e8fa7d-6a01-4d17-aef2-e2be8b3caff5`）
- **复核时间**：2026-12-16 16:10–16:2x（Asia/Shanghai）
- **复核对象**：t17（README 定稿冻结）、t18（README 冻结后重跑发布候选验证并刷新发布证据）、t19（docs 同步新发布事实并修正 IR-06）之后的最终工作区
- **结论**：**pass**。IR-05、IR-06 均已关闭；t10/t16 两轮 `needs_revision` 的文档一致性/发布摘要问题已全部修订且当前证据与工作区一致；`ACC-OPS-005`/`DOC-BLOCK-01` 的收口前置已满足，可由 t14 收口（见文末“给 t14 的收口指引”）。`RC-BLOCK-01/02` 仍为 blocked，4 项人工确认仍为 pending，6 项 NA 候选仍为 `pending_user_confirmation`（未伪造、未改状态），`not_applicable` 仍为 0。
- **范围说明**：本轮只复核文档/发布摘要/矩阵一致性、README 冻结与链接、目录树完整性与 IR-05/IR-06 关闭；未重跑全量 pytest 或变异负控——产品/测试/安全/发布的验证事实由 t10 的两轮独立全量（连续两次 2118 passed，162.50s/159.15s）、文件级变异负控（4 组红→恢复绿）与 t18 干净副本全量 2118 passed/167.66s（记录于 run.json）支撑，且本轮确认 10 棵 DIGEST 树与 t13/t16 记录逐棵一致、t17–t19 未触碰任何产品/测试/契约/脚本文件。本轮只修改本文件（`docs/` 不在 `release_input_digest` 与 `DIGEST_TREES` 内），未改 README、run.json、矩阵或产品代码。

### 1. 独立命令与结果

| # | 命令/核对项 | 结果 |
|---|---|---|
| 1 | 用独立重算实现（等价 `scripts/verify_release_candidate.py` 的 `tree_digest`，不加载脚本、不运行完整验证）对 `DIGEST_TREES + DIGEST_FILES` 计算当前 `release_input_digest`，并与 `docs/evidence/release-candidate-run.json` 的 `source.release_input_digest` 比对 | **一致（True）**：`sha256:53ce0fdb96689f65e1135f872c94eb5dfb3efae8a7b72d25d945dd27cec8a8b0`；run.json 中 `generated_at=2026-12-16T08:03:51.838239+00:00`、`verdict=pass`、`offline=true`、`temp_workspace_cleaned=true`、`checks=37/37 passed`、`failed_checks=[]`、`clean_copy.file_count=279` |
| 2 | 逐棵重算 10 棵 DIGEST 树并与 run.json `source.tree_digests` 对比 | 全部一致：app `e7abc3ed…`、architectures `01f4be26…`、catalogs `8e1b2662…`、cases `e34e0c5a…`、contracts `68ab75ea…`、examples `3feb974a…`、rules `ae31238c…`、scripts `c0b63829…`、tests `22572c74…`、tools `663ad05f…`；与 t13/t16 记录一致（t17–t19 未改 scripts/tests） |
| 3 | 核对 README 冻结 | 当前 `README.md` sha256 `e76b11d63ebea348da8dc6e80f84a609f7b36c56e007983fc526f8f68a9959e7`（1150 行、168428 字节、mtime 2026-12-16 16:03:32），与 t17 记录的冻结哈希一致；早于 t18 运行 `generated_at`（本地 16:03:51）且之后未再变更；该哈希作为 `DIGEST_FILES` 输入参与得到的 53ce0fdb… 与 run.json 一致——README 新哈希已在 run.json 摘要中体现 |
| 4 | 核对 DIGEST_FILES 其余文件与 README 内是否仍有易变内嵌值 | `.gitignore`/`pyproject.toml`/`requirements-dev.txt`/`requirements.txt` 时间戳均早于阶段 8 文档修订；README 中检索 `53ce0fdb`/`5b7e259f`/`48abe4a7`/`e76b11d6`/`167.66`/`183.33`/`188.87`/`279`/`278`/`271`/`v1.1.0`/`54 passed`/`55 passed`/`5 pending`/`2 blocked`/`61 项`/`22 条`/`58 条`/`OBS-DIGEST-01`/`t14`/`16`/`20` 均为 **0 命中**（仅稳定事实：安全测试“54 项通过”与档位测试“档位 22”，非矩阵/发布状态计数） |
| 5 | README 围栏与相对链接 | 代码围栏标记 68 个（成对、闭合）；Markdown 链接 68 个，相对链接目标缺失 **0** |
| 6 | 扫描 docs（不含本复核记录）中旧值 `5b7e259f`/`48abe4a7`/`183.33`/`188.87`/`278`/`271` 是否被当作当前值 | 均为历史语境（带“历史/此前/旧/t13/t6/旧记录/仅作/§10”等限定）。仅有 3 行因摘要十六进制串本身含 `278`/`271` 子串而被字符串扫描误报（`docs/evidence/release-candidate.md:47,119,224`），非文件数/时点旧值；`docs/acceptance-matrix.yaml` 与 `docs/acceptance-matrix.summary.json` 中旧值均标明历史 |
| 7 | 检索“待返工复核”在 README/docs/*.md/*.yaml/*.json 的残留 | **0 命中**；三处 IR-06 位置均已改为“待第 3 轮独立复核（t20）通过后由 t14 收口”（`docs/acceptance-report.md:5,64,111,310,403,404` 等处、`docs/acceptance-matrix.yaml:2242,2249,2250` 附近、`docs/next-iteration-backlog.md:29,142,143,150` 附近；运维/试点/清单文档同步一致） |
| 8 | `.\.venv\Scripts\python.exe -X utf8 scripts\validate_acceptance_matrix.py`（只读，无 `--write-summary`；`--help` 确认不存在只读专用开关，默认不写文件） | 退出码 0；`items: 61  candidates: 6`；`by_status: {'passed': 54, 'pending': 5, 'blocked': 2}`；`by_acceptance_type: {'automated_test': 53, 'human_confirmation': 4, 'manual_check': 4}`；9 类全覆盖；`[OK] 验收矩阵校验通过` |
| 9 | 独立解析 `docs/acceptance-matrix.yaml` 与 `docs/acceptance-matrix.summary.json`（PyYAML/json） | YAML 61 项、`matrix_version=1.1.0`（与 summary 一致）；状态 54/5/2 与 summary `by_status` 一致；9 类；4 项 `human_confirmation`（ACC-INPUT-007、ACC-COMP-001/002/003）均 `pending`；6 项 NA 候选均 `pending_user_confirmation` 且 `user_confirmed` 均为非 true（false/缺省）；`ACC-OPS-002` blocked（follow_up RC-BLOCK-01/02）、`ACC-OPS-005` blocked（follow_up DOC-BLOCK-01）；issue_register 22 条、YAML 与 summary 的 id 列表一致；`RC-BLOCK-01/02` kind=blocked、`DOC-BLOCK-01` kind=blocked、`OBS-DIGEST-01` kind=follow_up 且 `status=closed`（YAML；summary 文本同步写明已关闭）；矩阵 notes 保留 t10 与 t16 两轮 `needs_revision` 历史记录，未把 failed 改为 not_applicable，未代签人工确认 |
| 10 | 核对 t10/t16 复核记录与历史 | 本文件 §1–§13 原样保留（t10 首轮与 t16 第二轮记录均未改写）；`docs/acceptance-report.md` §2.5/§7.4 等保留“t10、t16 两轮 verdict=needs_revision → t15 修订 → t17/t18/t19 修复 → 待 t20 复核”完整链路；`docs/pilot-operation-guide.md:348`、`docs/deployment-operations.md:128,266,284`、`docs/human-acceptance-checklist.md:24,91,110,113` 同步为 t18 新值与 t20 收口径 |
| 11 | 核对 t17–t19 未改产品/测试/契约/脚本/工具有关文件 | 10 棵 DIGEST 树逐棵与 t13/t16 记录一致（见 #2）；工作区 app/tests/contracts/scripts/tools/rules/catalogs/examples/cases/architectures 下最新文件 mtime ≤ 2026-12-16 15:44:59（早于 t17 的 16:03）；t17–t19 仅改 README（t17）与 docs/（t18/t19） |

### 2. IR-05 / IR-06 关闭判定

- **IR-05（high，阻断收口）— 已关闭**：
  - README 已由 t17 移除全部易变内嵌值（精确 `release_input_digest`/运行耗时/干净副本文件数/矩阵状态计数与具体条目状态/任务与复核轮次/OBS-DIGEST-01 等），改为指向 `docs/evidence/release-candidate-run.json`、`docs/release-candidate.md`、`docs/acceptance-matrix.summary.json`、`docs/acceptance-matrix.yaml`、`docs/evidence/independent-review.md` 等证据文件（§1 #4 复核为 0 命中）；
  - README 冻结后 t18 重跑 `scripts/verify_release_candidate.py --output docs/evidence/release-candidate-run.json`：退出码 0、`verdict=pass`、37/37、`failed_checks=[]`、`offline=true`、`temp_workspace_cleaned=true`、`generated_at=2026-12-16T08:03:51.838239+00:00`、新摘要 `sha256:53ce0fdb…`、干净副本 279 文件、全量 pytest 2118 passed/167.66s（记录于 run.json）；文档中所有“当前”摘要/文件数/耗时均为 t18 新值，5b7e259f…/278/183.33s 与 48abe4a7…/271/188.87s 仅作历史；
  - 本轮独立重算当前 `release_input_digest` 与 run.json **逐位一致**（§1 #1），自引用闭环已解除：README 只引用指向机读记录的路径，不再内嵌可变摘要；`docs/` 不属于 `DIGEST_TREES/DIGEST_FILES`，因此 t14 后续修改 docs（含本记录追加）不会改变摘要，也不会使 t18 摘要失效；
  - `OBS-DIGEST-01` 保持 closed（矩阵 YAML `status=closed`，summary 与各文档同步）；`ACC-OPS-005`/`DOC-BLOCK-01` 在 t20 复核前保持 blocked，符合“待复核通过后由 t14 收口”的要求。
- **IR-06（low）— 已关闭**：`docs/acceptance-report.md`、`docs/acceptance-matrix.yaml`、`docs/next-iteration-backlog.md` 中的“待返工复核（t14）”已全部改为“待第 3 轮独立复核（t20）通过后由 t14 收口”；运维/试点/清单文档同步；全仓（README、docs 的 md/yaml/json）已无“待返工复核”残留（§1 #7）；t10/t16 两轮 `needs_revision` 历史表述保留。

### 3. 本轮非阻断观察（保留，无需本轮修订）

- **OB-06（仍为观察）**：`docs/evidence/release-candidate-run.json` 的 `known_limitations` 与 `scripts/verify_release_candidate.py` 仍含 `"Optional LLM interpreter is not implemented (not_applicable / pending confirmation)."`。run.json 为 t18 机读记录不改动；脚本属于 `DIGEST_TREES`，改动会再次改变摘要。文档已说明 NA-001 候选保持 `pending_user_confirmation`、未标 `not_applicable`（`docs/release-candidate.md` §6 第 9 条、`docs/acceptance-report.md:124` 已修正）；该字串仅指“候选待确认”，不影响任何状态判定。建议后续版本若修改脚本，随下一次发布验证重跑一并更新文案。
- **OB-07（已满足）**：矩阵与 summary 已保留 t10 首轮 `needs_revision` 历史记录，并新增 t16 第二轮 `needs_revision` 与 t17–t19 修复、待 t20 收口的事实；未改写历史。
- **OB-08（矩阵摘要派生字段）**：`docs/acceptance-matrix.summary.json` 的 issue_register 条目省略了状态字段（YAML 中 `OBS-DIGEST-01` 有 `status: closed`，summary 通过 `summary` 文本与 `kind: follow_up` 表达已关闭；其余 blocked 条目以 `kind: blocked` 表达）。这是既有 summary 生成格式，不影响校验与状态判定；t14 收口时按现有生成器重写 summary 即可。

### 4. 给 t14 的收口指引（基于本轮 verdict=pass）

1. 可依据本轮结论将 `ACC-OPS-005` 改为 `passed`、把 `DOC-BLOCK-01` 从 blocked 关闭（issue_register 更新为已关闭/closed 语义并保留历史），同步重生成 `docs/acceptance-matrix.summary.json` 并运行 `scripts/validate_acceptance_matrix.py`（rc=0）；矩阵统计更新为 **55 passed / 5 pending / 1 blocked（ACC-OPS-002，RC-BLOCK-01/02）/ 0 failed / 0 not_applicable**。
2. 在 `docs/acceptance-report.md` 写完整历史：t10 `needs_revision`（IR-01/02/03）→ t15 修订 → t16 `needs_revision`（IR-05/06）→ t17–t19 修复 → t20 `pass`（本轮）。保留 t10/t16 历史记录与 `OBS-DIGEST-01` 的 closed 历史。
3. **不得修改 `README.md`**（已冻结，sha256 `e76b11d6…`；README 已指向 `docs/acceptance-matrix.summary.json`）；t14 只改 `docs/` 与不属 README 的文档，不改 `app/`、`architectures/`、`catalogs/`、`cases/`、`contracts/`、`examples/`、`rules/`、`scripts/`、`tests/`、`tools/` 及 `.gitignore`/`pyproject.toml`/`requirements*`，否则 `release_input_digest`（t18：`sha256:53ce0fdb…`）会再次失配并需重跑发布验证。改 `docs/`（含本文件后续记录）不改变摘要；注意若再重跑发布验证，干净副本文件数会因 docs 新增而高于 279（279 为 t18 运行时点值，已在文档标注）。
4. 保持不变：4 项人工确认（ACC-INPUT-007、ACC-COMP-001/002/003）`pending`、6 项 NA 候选 `pending_user_confirmation`/`user_confirmed=false`、`RC-BLOCK-01/02` 保持 blocked、`not_applicable` 保持 0；不得代签或伪造企业试点/人工确认。

### 5. 复现命令

- 摘要重算与 run.json 比对：见 §1 #1 所用独立脚本（等价 `tree_digest(DIGEST_TREES + DIGEST_FILES)`，输出 `sha256:53ce0fdb…` 与 run.json 一致）。
- `\.\.venv\Scripts\python.exe -X utf8 scripts\validate_acceptance_matrix.py`（rc=0）。
- README：`Get-FileHash README.md -Algorithm SHA256`（`e76b11d6…`）；围栏/链接扫描（68 围栏成对、68 链接 0 缺失）。
- 旧值/可变值扫描：`Select-String -Path README.md,docs\*.md,docs\evidence\*.md,docs\acceptance-matrix.yaml,docs\acceptance-matrix.summary.json -Pattern '53ce0fdb|5b7e259f|48abe4a7|167\.66|183\.33|188\.87|279|278|271'`（README 0 命中；docs 仅历史语境与 3 处十六进制子串误报）；`Select-String -Path README.md,docs\*.md,docs\*.yaml,docs\*.json -Pattern '待返工复核'`（0 命中）。

— reviewer，2026-12-16（复核第 3 轮，t20，verdict=pass）
