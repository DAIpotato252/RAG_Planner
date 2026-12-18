# RAG_Planner 阶段 8 首版验收报告

- 报告日期：2026-12-16
- 对象：RAG_Planner `0.1.0` 试点首版发布候选（阶段 1–7 已有闭环 + 阶段 8 安全测试与试点验收增量）
- 编制：docs（验收矩阵与交付文档工程师）；本报告汇总各任务成员提交并经本报告交叉核对的证据，**独立复核：t10、t16 两轮 verdict=needs_revision（证据 `docs/evidence/independent-review.md`）：产品行为/测试/安全/发布数据通过；IR-01/02/03 文档一致性已由 t15 修订，IR-05/06 已由 t17/t18/t19 修复；t20 第三轮独立复核 verdict=pass（IR-05、IR-06 关闭），t14 已收口（ACC-OPS-005 passed、DOC-BLOCK-01 关闭）**
- 范围：离线、脱敏、零外部服务；未使用真实企业数据，未访问外部网络；不修改既有需求口径
- 结论性质：**系统验证事实的汇总与试点条件判断，不代替企业安全/法务/业务/技术人工确认，不构成正式验收签字或生产批准**

配套文档：

- [验收矩阵](acceptance-matrix.yaml) / [JSON 摘要](acceptance-matrix.summary.json) / 校验脚本 [scripts/validate_acceptance_matrix.py](../scripts/validate_acceptance_matrix.py)
- [发布候选说明](release-candidate.md) / [发布候选证据](evidence/release-candidate.md)
- 安全与可靠性证据：[privacy-boundary.md](evidence/privacy-boundary.md)、[injection-file-api.md](evidence/injection-file-api.md)、[reliability.md](evidence/reliability.md)、[e2e-drills.md](evidence/e2e-drills.md)、[独立复核记录（t10/t16/t20）](evidence/independent-review.md)
- [人工确认清单](human-acceptance-checklist.md)、[下一轮迭代清单](next-iteration-backlog.md)
- [部署与运维说明](deployment-operations.md)、[试点操作指南](pilot-operation-guide.md)、[README](../README.md)

---

## 0. 结论摘要

| 维度 | 结论 | 依据 |
|---|---|---|
| 系统离线验证 | **通过（限定于已执行的离线测试、故障注入、静态审计与脱敏演练）** | 全量 2118 passed / 0 failed / 1 第三方 warning（t18 在 README 冻结后干净副本 279 文件，167.66s；t13 干净副本 278 文件、183.33s，t10 独立复核连续两次全量 2118 passed（162.50s / 159.15s），t6 首轮 188.87s 与 t8 定向重跑新增 103 项全过 28.61s 为历史节点；README 已由 t17 定稿冻结，docs/ 不计入发布摘要） |
| 验收矩阵 | **61 项：55 passed、0 failed、1 blocked、5 pending、0 not_applicable**（1 blocked 为 `ACC-OPS-002`；`ACC-OPS-005` 已由 t14 在 t20 verdict=pass 后收口） | [acceptance-matrix.summary.json](acceptance-matrix.summary.json)（v1.1.0） |
| 发布候选 | **条件放行**：离线门禁 37/37 通过（t18 在 README 冻结后刷新：`generated_at 2026-12-16T08:03:51.838239+00:00`、`release_input_digest sha256:53ce0fdb…`、干净副本 279 文件、全量 167.66s）；`RC-BLOCK-01/02` 待批准 | [release-candidate.md](release-candidate.md) §7、[release-candidate.md（证据）](evidence/release-candidate.md) |
| 硬约束与数据边界 | 10 案例 11 变体硬断言全部通过（279 passed）；硬约束违规数 **0**；已测路径未授权外发 **0**（外调尝试记录 0 次） | [reliability.md](evidence/reliability.md) §6、[privacy-boundary.md](evidence/privacy-boundary.md)、[e2e-drills.md](evidence/e2e-drills.md) |
| 可复现性 | 相同输入/规则/目录/价格/公式/协议快照下核心结论可复现，固定 CLI 复算 `matched`（3300 字段、0 差异，仅忽略 `$.created_at`） | [release-candidate.md](evidence/release-candidate.md) §4.3、§5 |
| 人工确认 | **4 项人工确认均 pending，无任何签认/批准记录** | [human-acceptance-checklist.md](human-acceptance-checklist.md) |
| `not_applicable` 候选 | **6 项均为 `pending_user_confirmation`，未擅自标记**；矩阵中 `not_applicable` 条目为 0 | [acceptance-matrix.yaml](acceptance-matrix.yaml) `not_applicable_candidates` |
| 试点判断 | **有条件适合“限定范围的离线脱敏试点准备”**；**不是正式验收通过、不是生产批准**；正式企业试点 blocked | 见 §8 |

> **关键限制**：本报告的 55 项 passed 是系统在离线条件下对“系统自身行为”的验证（含 t20 独立复核后收口的交付文档项 `ACC-OPS-005`）。真实企业试点、外部服务真实对接、真实浏览器 DOM/CSP 执行、真实 ENOSPC、真实 GPU/PoC 实测、正式目录数据均未完成或有条件待批准；详见 §2、§8。

---

## 1. 证据分层：严格区分事实类型

| 类别 | 本次是否具备 | 含义与边界 | 在本次验收中的体现 |
|---|---|---|---|
| 系统验证事实 | **有（主要支撑）** | 在离线、脱敏环境中实际运行的测试、负控、故障注入、静态审计、子进程复算与脱敏演练结果 | 2118 项测试、54+29 安全用例、5 条演练、37 项发布检查、REL-01/02/03 修复与负控 |
| 企业声明 | **无** | 真实企业提供的业务范围、数据边界、样本代表性、授权与合规立场 | 本次未接触真实企业；`ACC-INPUT-007` 保持 pending，需企业业务/数据负责人确认 |
| 估算 | **有（系统输出）** | 负载、成本区间、存储与评分等条件性估算，带区间/来源/公式/假设/置信度 | 估算不是实测；生产代码与目录未变；正式目录为空时成本保持 `unknown`（不写 0、不编造金额），示例流程为保守 `no_suitable_solution` |
| 样本实测 | **无真实企业样本** | 真实企业脱敏样本上的分析/成本/PoC 测量 | 仅测试合成/脱敏样本与 `test_only: true` 目录夹具；夹具不得进入正式库，不代表真实报价或真实业务负载 |
| PoC 实测 | **无真实外部 PoC 实测** | 真实 LLM/OCR/监控/GPU 服务上的性能、延迟、成本或质量数据 | 演练 4 使用**合成观测数据**验证“合格实测导入→校准→新报告→复算”闭环；真实外部 PoC/GPU 压测为 `EXT-BLOCK-01` 与 `NA-006` 候选，未执行、未宣称任何真实数值 |
| 人工审核结论 | **无** | 企业业务/数据/安全/法务/技术专家与试点用户的签认结论 | 全部 pending；本报告不代签、不伪造批准记录 |

补充说明：

- 本次“未发生未授权外发”仅指**已测试的离线路径**：Python 源静态审计未发现网络客户端/子进程导入，`offline_guard` 全流程录制到非回环外调尝试 0 次，外部适配器默认拒绝且无内置传输，CLI 需显式完整授权门槛；`offline_guard` 仅放行本机回环 IPC（Windows/asyncio 需要，仅存在于测试夹具，不进入产品代码）。该事实不覆盖真实外部服务、真实网络环境或生产部署。
- “合规表述不越界”的系统侧检查（`ACC-COMP-001` 相关口径、`ACC-COMP-004`）通过，不等于企业安全/法务已确认合规或适用性；合规与适用性结论只能由企业人工确认。

---

## 2. 验收矩阵汇总

矩阵版本 `1.1.0`，需求来源覆盖开发计划 §2、§5、§6、§7、§8、§10 阶段 8、§11、§12、§13、§15 与附录 A，以及 README §1–§12。

### 2.1 状态

| 状态 | 数量 | 说明 |
|---|---:|---|
| passed | 55 | 有离线自动化测试/演练/发布检查/独立复核证据；人工项不在此列 |
| failed | 0 | 无失败条目；首轮瞬时失败单列为观察项，见 §3.4 |
| blocked | 1 | 仅 `ACC-OPS-002`（`RC-BLOCK-01`、`RC-BLOCK-02` 保持 blocked）；`ACC-OPS-005` 已由 t14 在 t20 第三轮独立复核 verdict=pass 后收口为 passed（`DOC-BLOCK-01` 关闭，见 §2.5、§8.2） |
| pending | 5 | 4 项人工确认 + 1 项真机浏览器检查 |
| not_applicable | **0** | 6 项候选保持 `pending_user_confirmation`，未擅自标记 |
| **合计** | **61** | 9 类全覆盖 |

### 2.2 按验收类型

| 类型 | 数量 | 状态 |
|---|---:|---|
| automated_test（自动测试） | 53 | 53 passed / 0 pending / 0 blocked |
| manual_check（真机/人工走查） | 4 | 2 passed（`ACC-OPS-003`、`ACC-OPS-005`）/ 1 pending（`ACC-REPORT-006`）/ 1 blocked（`ACC-OPS-002`） |
| human_confirmation（人工确认） | 4 | 0 passed / 4 pending：`ACC-INPUT-007`、`ACC-COMP-001`、`ACC-COMP-002`、`ACC-COMP-003` |

（合计 53+4+4 = 61；状态合计 55 passed / 5 pending / 1 blocked。与 [acceptance-matrix.summary.json](acceptance-matrix.summary.json) 的 `by_acceptance_type`、`by_status` 及逐条 `items` 一致。）

### 2.3 按类别

| 类别 | 条目数 | passed | pending | blocked |
|---|---:|---:|---:|---:|
| 企业输入、八步向导与不可变快照（input_wizard_snapshot） | 7 | 6 | 1（`ACC-INPUT-007`） | 0 |
| 硬约束与 unknown（constraints_unknown） | 8 | 8 | 0 | 0 |
| 三档方案及无合适方案（tiers_no_solution） | 4 | 4 | 0 | 0 |
| 负载、文档分析、成本与评分（workload_document_cost_scoring） | 9 | 9 | 0 | 0 |
| HTML/JSON 报告（report_export） | 6 | 5 | 1（`ACC-REPORT-006`） | 0 |
| PoC 与校准（poc_calibration） | 5 | 5 | 0 | 0 |
| 权限/隐私/安全/异常（privacy_security_abnormal） | 12 | 12 | 0 | 0 |
| 可复现性、安装部署与操作说明（reproducibility_ops） | 5 | 4 | 0 | 1（`ACC-OPS-002`） |
| 合规边界与人工确认（compliance_human_confirmation） | 5 | 2 | 3 | 0 |
| **合计** | **61** | **55** | **5** | **1** |

按 `evidence_class`（条目声明的证据层级）：system_verified 52、poc_measured 3、human_review 3、enterprise_declaration 2、estimate 1。

### 2.4 pending 条目（5）

| 矩阵项 | 类型 | 所需角色 | 未完成原因 | 解除条件 |
|---|---|---|---|---|
| `ACC-INPUT-007` | human_confirmation | 试点企业业务/数据负责人 | 无真实企业输入与样本代表性确认（`PILOT-BLOCK-01`） | 企业提供授权人员与脱敏样本，确认试点输入口径、样本代表性与数据范围 |
| `ACC-COMP-001` | human_confirmation | 企业安全/法务负责人 | 合规表述适用性未经人工确认 | 企业安全/法务审阅报告与证据，对合规/适用性表述作出书面确认或保留意见 |
| `ACC-COMP-002` | human_confirmation | 企业业务/数据/安全/法务 + 试点负责人 | 人工确认清单未签署 | 按 [human-acceptance-checklist.md](human-acceptance-checklist.md) 逐项填写并签认；系统不代填 |
| `ACC-COMP-003` | human_confirmation | 试点企业 + 产品/专家 | 真实试点与专家修改/用户反馈未开展（`PILOT-BLOCK-01`） | 获得真实试点授权后开展试点并收集修改/反馈，纳入迭代清单 |
| `ACC-REPORT-006` | manual_check | 端到端/测试工程师 | 无真实浏览器 DOM/CSP 执行验证（`BROWSER-BLOCK-01`） | 在离线真实浏览器中打开 HTML 报告，确认无脚本执行、无外部资源请求，并记录证据 |

### 2.5 blocked 条目（1）

| 矩阵项 | 类型 | 关联问题 | 阻断原因 | 解除条件 |
|---|---|---|---|---|
| `ACC-OPS-002` | manual_check | `RC-BLOCK-01`、`RC-BLOCK-02` | 未执行从零联网安装与哈希锁验证；本机无对应 wheel，仅完成 site-packages 离线重定位到新 venv 的等价验证 | 用户/captain 批准一次性 PyPI 访问或提供离线 wheelhouse；生成带哈希完整锁并重跑干净环境验证 |

（已收口：`ACC-OPS-005` 在 t20 第三轮独立复核 verdict=pass 后由 t14 置为 passed；`DOC-BLOCK-01` 关闭；t10/t16 两轮 `needs_revision` 与 IR-01~IR-06 处置保留在 `issue_register` 与 [independent-review.md](evidence/independent-review.md)。）

### 2.6 `not_applicable` 候选（6，全部 `pending_user_confirmation`）

| 候选 | 事项 | 建议理由（候选，未生效） | 关联矩阵项 | 用户确认状态 |
|---|---|---|---|---|
| `NA-001` | 可选大模型解释器（超时/不可用降级、解释生成） | 当前未实现 LLM 解释器（README §11 未实现项）；核心流程无大模型仍可完成；仅适合验证“无隐藏调用” | `ACC-COMP-005`、`ACC-SEC-010` | `pending_user_confirmation`；`user_confirmed=false` |
| `NA-002` | 外部 OCR 组件及授权边界 | 架构目录中仅有模型服务外部组件，无外部 OCR 组件；文档分析器本地运行 | `ACC-SEC-005`、`ACC-CALC-003` | `pending_user_confirmation`；`user_confirmed=false` |
| `NA-003` | 外部监控/审计服务外发组件 | 架构中无外部监控/审计外发组件；“模型输出出域”字段仅先期规划，无发送通路 | `ACC-SEC-012`、`ACC-SEC-001`、`ACC-SEC-002` | `pending_user_confirmation`；`user_confirmed=false` |
| `NA-004` | 生产 ACL 实时同步、在线持续评估平台、自治 Agent、跨系统写操作 | 开发计划 §2.4 / §15.4 明确不进入 MVP，留待 V2.0 路线 | `ACC-COMP-004` | `pending_user_confirmation`；`user_confirmed=false` |
| `NA-005` | 真实外部 PoC 探针（`ExternalRealAdapter` 对接真实服务） | 阶段 8 全程离线、默认零外调；适配器无内置传输并 fail-closed；需企业授权后才能验证真实外发 | `ACC-POC-004`、`ACC-SEC-001` | `pending_user_confirmation`；`user_confirmed=false` |
| `NA-006` | 真实压测 / GPU 吞吐基准 | 阶段 8 不实施真实压测/GPU 实测；PoC 目前为模拟协议与外部数据导入 | `ACC-POC-001`、`ACC-COMP-004` | `pending_user_confirmation`；`user_confirmed=false` |

> **口径说明**：[release-candidate.md](release-candidate.md) §6 第 9 条已由 t13 修正为候选 `NA-001` 保持 `pending_user_confirmation`（与 `release-candidate.md:153` 一致）。按验收矩阵与阶段 8 约束，当前**没有任何条目被标为 `not_applicable`**；该项只能作为 `NA-001` 候选等待用户确认。此前的不一致已按 `NB-DEF-06` 关闭。

### 2.7 问题台账汇总

矩阵 `issue_register` 共 **22** 条：blocked 5、observation 15、follow_up 2（`DOC-BLOCK-01` 已由 t14 在 t20 verdict=pass 后关闭；`OBS-DIGEST-01` 已由 t13 刷新关闭并在 t18 重跑后保持关闭）。逐条定义、影响与解除条件见矩阵 `issue_register` 与 [next-iteration-backlog.md](next-iteration-backlog.md)。

- blocked：`RC-BLOCK-01`、`RC-BLOCK-02`、`PILOT-BLOCK-01`、`EXT-BLOCK-01`、`BROWSER-BLOCK-01`
- observation：`OBS-WIZ-01`、`OBS-WIZ-02`、`OBS-SEC-01`~`OBS-SEC-07`、`OBS-E2E-01`、`OBS-E2E-02`、`OBS-BROWSER-01`、`OBS-REL-01`~`OBS-REL-03`
- follow_up：`DOC-BLOCK-01`（已关闭：t10/t16 两轮 `needs_revision` → t15/t17/t18/t19 修订 → t20 第三轮独立复核 `verdict=pass`（IR-05、IR-06 关闭）→ t14 收口，ACC-OPS-005 passed）、`OBS-DIGEST-01`（t6 发布输入摘要过期，已由 t13 刷新关闭并在 t18 在 README 冻结后重跑后保持关闭；旧摘要 48abe4a7…/271 文件/188.87s 与 t13 5b7e259f…/278 文件/183.33s 仅作历史）

---

## 3. 测试命令、数量与结果

### 3.1 最终基线（t18 在 README 冻结后干净副本，权威全量结果；t13/t6 为历史节点）

验证方式：干净副本（t18 在 README 冻结后为 279 文件；t13 的 278 文件 / 183.33s 与 t6 首轮 271 文件 / 188.87s 仅作历史节点；不含 `.venv`、`data/`、`.git`、缓存）+ 全新虚拟环境 + 剥离未声明环境变量；README 已由 t17 定稿冻结（sha256 e76b11d6…，1150 行），docs/ 不计入 release_input_digest 但随干净副本复制并计入文件数；离线以已安装 site-packages 重定位到新 venv 替代联网安装（`pip check` 干净，`pip freeze` 与实测 `.venv` 一致）。详见 [release-candidate.md（证据）](evidence/release-candidate.md) §1–§4、§10–§11。

| 项目 | 命令 / 方式 | 结果 |
|---|---|---|
| 全量回归 | `python -m pytest -q` | **2118 passed, 1 warning, 167.66s**（t18 在 README 冻结后干净副本 279 文件）；0 failed / 0 skipped / 0 error；退出码 0；t13 干净副本 183.33s / 278 文件、t6 首轮 188.87s / 271 文件与 t10 独立复核两次 162.50s / 159.15s 均为历史/复核节点 |
| 测试分布（`pytest --collect-only -q`） | 当前工作区核对 | unit 1125、contracts 529、cases 279、e2e 97、security 83、drills 5 = 2118 |
| 契约检查 | `python scripts/export_contracts.py --check` | 退出码 0（运行态模型/接口与 `contracts/` 一致） |
| 演示脚本 | `python -X utf8 docs/demo_stage6.py`、`docs/demo_stage7.py` | 退出码均 0（6.75s / 2.80s） |
| 数据库初始化 | `python -m app.db.init_db` 执行两次 | 输出默认绝对路径；12 表全 0 行；schema 摘要一致 `sha256:2332f977d7d4f495316d3544cb8c55749319064a6fda2f871aa37f2b65ee946a`；幂等 |
| 发布验证脚本 | `python -X utf8 scripts/verify_release_candidate.py --output docs/evidence/release-candidate-run.json` | **37/37 项检查通过，verdict=pass**（t18 在 README 冻结后刷新：`generated_at 2026-12-16T08:03:51.838239+00:00`、`release_input_digest sha256:53ce0fdb…`、干净副本 279 文件、全量 167.66s） |

唯一 warning 为第三方 starlette/anyio（`anyio.abc.BlockingPortal`）`DeprecationWarning`，非产品失败。

### 3.2 阶段 8 新增测试（定向重跑，t8）

| 范围 | 用例数 | 结果 |
|---|---:|---|
| `tests/security/`（t2 54 + t3 29） | 83 | passed |
| `tests/drills/`（t5 演练） | 5 | passed（10.89s，`offline_guard` 记录全为 `[]`） |
| `tests/unit/test_reliability.py`（t4） | 6 | passed |
| `tests/unit/test_report_store_failclosed.py`（t11 5 + t12 4） | 9 | passed |
| **阶段 8 新增合计** | **103** | t8 定向重跑：`103 passed, 1 warning in 28.61s`；退出码 0 |

全量基线演进（不同时点、不同工作树，非回归）：阶段 7 README 基线 **2015** → t4 **2050** → t3 **2055** → t11 **2055** → t12 **2059** → t2 **2113** → t6 干净副本 **2118**（271 文件 / 188.87s）→ t10 独立复核连续两次全量 **2118**（162.50s / 159.15s，未复现瞬时失败）→ t13 文档定稿后干净副本 **2118**（278 文件 / 183.33s）→ t18 在 README 冻结后干净副本 **2118**（279 文件 / 167.66s）→ t20 第三轮独立复核 verdict=pass（IR-05/06 关闭，不改变测试节点）。`2015 + 103 = 2118`。所有节点 0 failed；没有删除测试或放宽断言。

### 3.3 标准案例与关键专项

- 标准案例回归：`tests/cases` **279 passed**（10 个标准案例、11 个变体；硬断言与软偏好分开；硬约束违规数 0）。见 [reliability.md](evidence/reliability.md) §6。
- 安全证据：`tests/security` 83 passed（隐私/数据边界 54；注入/文件/API 29，其中含 3 项辨别力负控）。见 [privacy-boundary.md](evidence/privacy-boundary.md)、[injection-file-api.md](evidence/injection-file-api.md)。
- 端到端演练：`tests/drills` 5 passed。见 [e2e-drills.md](evidence/e2e-drills.md)。
- 复算 CLI：两轮固定命令子进程输出逐字节一致、`status: matched`；发布流程中比较 3300 字段、0 差异，仅忽略 `$.created_at`（报告契约内的生成墙钟时间）。见 [release-candidate.md（证据）](evidence/release-candidate.md) §4.4、§5。

### 3.4 瞬时失败记录（不掩盖，列入复核）

- t3 首轮全量运行曾出现 **3 个 `recommendation_engine` 相关测试瞬时失败**；随后单独重跑 **60 passed，连续 3 次**，t3 全量重跑 2055 passed，此后 t11（2055）、t12（2059）、t2（2113）、t6 干净副本（2118）全量均绿；t10 独立复核连续两次全量均 2118 passed（162.50s / 159.15s）。
- 复核结论（截至目前）：**不可复现**，与 t3 当时改动（仅安全测试与 `office_parser.py`）无因果证据；未删除/放宽任何测试。已登记为 `OBS-REL-03`，列入下一轮稳定性观察；t10 独立复核连续两次全量均 2118 passed、未复现（OB-04），保留观察；若再次出现须保留失败用例输出并按缺陷处理。

---

## 4. 端到端脱敏演练证据（t5，5 条路径）

环境：离线 TestClient + `offline_guard` 零外调守卫；输入案例版本 v1.0.0；文档分析走真实本地子进程；复算以真实子进程执行。证据：[e2e-drills.md](evidence/e2e-drills.md)。

| 演练 | 路径 | 关键结果 | 关键 trace / ID |
|---|---|---|---|
| 1 | 正常路径：草稿→保存/恢复→八步→不可变快照→本地脱敏文档分析→新输入版本→成本/评分/三档→HTML/JSON 报告→固定复算 | 全程通过；2 个失败文件显式 `partial_failure`（不按 0）；报告/manifest digest 校验通过；复算 `matched`；`offline_guard=[]` | `wizd_4661400fa72a542d7eee55b70c8d7992`、`wiz_4661400fa72a542d7eee55b70c8d7992_r3`、`report_73dc48c5749c62a1e413ef5006a57969` |
| 2 | 保守分支：出域 `unknown`→待确认→公共 API 不视为可用→补充明确边界生成 v2→旧报告保留并 stale | 旧报告 `stale=newer_input_snapshot_available`；默认下载/manifest 409，`allow_stale` 可读；列表默认隐藏；`offline_guard=[]` | `wizd_b0c1e0efa11308d541cc7822dcfc7fb8`、`report_e23c83d168f47771067597ceea6f8844`、`report_12d035e6f511cd1900e0dd68d4762eea` |
| 3 | 无合适方案：`case_10 hard_budget_no_candidate` | `no_suitable_solution`；三档 `not_generated` 带解除条件；`excluded_options`（`budget_exceeded`/`zero_hard_budget_cap`）；偏好重排仍不出方案；报告 `no_solution` | `wizd_b2b93b20f5610e4fa1020a8a9ba8ef47`、`report_59d6b62caa4fa3a7cfdbba64a914e9c0`、重排快照 `wiz_40a53d75f0f986d569e0b5d567293d17_r3` |
| 4 | PoC 校准：模拟 run 不校准→导入合格实测 run（合成观测）→条件校验→新推荐/新报告→provenance→复算 | 模拟 run 仅 `needs_new_test`/`simulated_origin`；`run-cal-1` 校验 `cond-hardware satisfied`；`calver-1` 生成新推荐/报告；provenance 追溯 `run-cal-1`/`trace-import-1`；API+CLI 复算 `matched` | `calver-1`、`run-cal-1`、`trace-import-1`、`report_40102d96fa2fdd1d7016e91a637012ea`、`report_d9287168a83f43424f9f68160879` |
| 5 | 安全负控：注入、路径穿越/输出越界、恶意语料、未授权外发 | 页面/报告注入转义 + CSP 无 script；越界/输出落输入目录/覆盖输入均退出码 2 且不泄露越界文件；恶意语料隔离且语料树不变；禁止外发+不可满足部署要求→validate blocked、submit 409 `wizard_draft_blocked`、无推荐/报告；`offline_guard=[]` | `wizd_a90d4e93b4e0929a9b7ba8195f7d3c79` 及 `docs/evidence/e2e-drills.md` §3.5 |

确定性片段：`analysis-fe4e77035912`、`trace-fe4e77035912dcf1`、`calver-1`、`run-cal-1`、`trace-import-1`、`rep-d9287168a83f43424f9f68160879`。

演练边界：演练数据为合成/脱敏数据；演练 4 的“实测”为合成观测数据，链路验证不构成真实 PoC 实测；真实企业试点与外部服务对接 blocked（`PILOT-BLOCK-01`、`EXT-BLOCK-01`）。

---

## 5. 安全负控与辨别力证据

### 5.1 默认零外调与 fail-closed

- Python 源静态审计：产品代码与脚本无网络客户端库导入（无 `requests`/`httpx`/`urllib`/socket 网络调用等）、无遥测/隐式更新标记；仅 `tests` 使用 `httpx`/TestClient。
- 全流程守卫：profile→recommendation→report→export 全流程 `offline_guard` 录制到非回环外调尝试 **0**；本地文档分析在配置远程链接时仍 **0** 外调；5 条演练均为 `[]`。
- 外部适配器：`ExternalRealAdapter` 默认拒绝且不调用 transport；仅 enabled 授权被拒；已授权但无 transport 为 fail-closed `adapter_not_configured`；CLI `_build_adapter` 需显式完整授权门槛。
- 数据出域：原始文档/检索片段/问题提示词/模型输出 4 字段分别授权；显式 `false` 与 `unknown` 均不视为允许；区域限制不覆盖出域禁令；本地处理授权不外推外部分析授权；`not_allowed` 外部权限排除外部组件。
- 权限/风险硬约束：ACL 检索前过滤、高风险三保障、实时业务工具、成本/高风险偏好不能抵消硬约束；`blocked` profile API 409 且不生成推荐；`unknown` 分支只生成可确认本地方案。54 项隐私/边界用例见 [privacy-boundary.md](evidence/privacy-boundary.md)。

### 5.2 日志与数据最小化

- 请求/访问日志仅记录 HTTP 方法、URL path、状态码、耗时、trace id 等元数据；不记录请求体、查询串、请求头、Authorization、项目名称、敏感原文。
- 422 仅字段级错误；404 不回显路径中任意敏感片段；500 为统一通用错误体、无堆栈/路径；数据库与报告导出不含请求秘密/路径；`source_label` 拒绝路径与密钥且不回显。
- 已知边界：404 `company_profile_not_found` 按既有契约在 `details` 回显调用方传入的 `profile_trace_id`（资源定位元数据）；请求日志记录 URL path（含路径参数 id）。两项均记为观察项 `OBS-SEC-03/04`，改变需共享错误/日志契约评审。

### 5.3 注入与负控辨别力

安全测试不只“在安全实现上跑绿”，还验证了**故意破坏防护后断言会变红**：

| 负控 | 故意破坏（仅测试内 monkeypatch） | 红（辨别力） | 绿（恢复后） | 证据 |
|---|---|---|---|---|
| HTML 转义 | 报告导出内部转义函数 `report_export._e` 替换为恒等函数 | 渲染结果出现原始 `<script>`，安全断言失败 | 恢复后转义，无原始标记，CSP `default-src 'none'` | [injection-file-api.md](evidence/injection-file-api.md) §3 |
| UTF-16/32 DTD 绕过 | `office_parser._Package.xml` 的 DTD 预检替换为修复前的仅原始字节扫描 | UTF-16 docx 不再失败，实体展开出现 `HELLO_ENTITY` | 恢复后失败 `ooxml_dtd_rejected`，哨兵不出现 | 同上 |
| 输出目录包含 | `analyzer_config._same_or_inside` 替换为恒 `False` | 输出目录位于输入目录内被接受 | 恢复后拒绝输出落在输入目录内 | 同上 |
| 报告存储读取失败静默回退（t11） | 恢复旧版 `report_store.py` 宽泛 `except Exception` | 旧代码负控 **4 failed / 1 passed** | 修复后 5 用例全过 | [reliability.md](evidence/reliability.md) §11.3 |
| 新鲜度/过期静默降级（t12） | 恢复旧版 `_db_row_to_record` 吞异常逻辑 | 旧代码负控 **3 failed / 1 passed**；随后源码已还原（sha256 一致） | 修复后新增 4 用例全过 | [reliability.md](evidence/reliability.md) §12.4 |

`tests/security/test_negative_controls.py` 3 项负控通过。注入面还覆盖：`<script>`、事件属性、`javascript:`、外部链接/远程资源、恶意 Office/压缩包（XXE/DTD、ZIP 穿越、压缩炸弹、宏）、SVG、路径遍历、符号链接/junction、越权读取、只读文件、资源上限。API 侧：统一错误结构、错误不回显输入、`/docs` 等文档端点关闭、JSON 大小/嵌套深度/schema 校验。

### 5.4 负控与证据的局限（不可外推）

- 无真实浏览器 DOM/CSP 执行验证：HTML/页面注入防线为转义 + `textContent` + CSP 的 HTTP/静态 JS 汇审计/单测验证；`ACC-REPORT-006` 保持 pending，`BROWSER-BLOCK-01` blocked。
- 非向导 API 未加全局 413 请求体上限：既有契约测试只覆盖向导写路径；5MB 请求最终被 Schema 校验拒绝（422）、响应受限且错误结构统一。是否新增全局 413 属契约变更，须评审（`OBS-SEC-07`）。
- 真实磁盘写满（ENOSPC）未复现：以 SQLite 触发器写失败 + 不可打开/损坏 DB 文件等价覆盖同一失败关闭与回滚路径（`OBS-REL-02`）。
- 外部服务真实对接未测：`ExternalRealAdapter` 无内置传输；无真实外部 LLM/OCR/监控调用（`EXT-BLOCK-01`）。
- `offline_guard` 仅放行本机回环 IPC（测试夹具，非产品行为）；外部服务授权边界仅覆盖架构目录现有组件（仅模型服务，无外部 OCR/监控组件）。

---

## 6. 已修复问题与新增回归测试

阶段 8 产品/CLI 代码增量仅 4 处最小兼容修复，均不改变对外契约、Schema、规则、估算、评分、校准、报告闭环；未改任何既有测试断言、案例期望、规则或目录数据。

| 编号 | 问题 | 最小修复 | 回归测试 / 负控 | 证据 |
|---|---|---|---|---|
| `REL-01` | 复算 CLI 在 DB 不可用/损坏时抛未捕获 traceback、退出码 1，与“数据库不可用”约定冲突且与“mismatched”退出码混淆 | `app/cli/recompute.py` 捕获 `sqlite3.Error`/`OSError`，返回显式 `storage_error`/`io_error`、退出码 2、stderr JSON、stdout 为空 | `tests/unit/test_reliability.py` 6 项（含复算 CLI 失败路径与零外调/无隐藏 LLM） | [reliability.md](evidence/reliability.md) §2、§8 |
| `REL-02` | 报告存储 `_load_saved_workload`/`_lineage_for_connection` 两处 `except Exception` 吞异常，读取失败时静默降级工作负载/血缘 | `app/services/report_store.py` 收窄为仅“查询正常无行”时保留 `None`/trace 回退；异常显式传播 | `tests/unit/test_report_store_failclosed.py` 新增 5 项；旧代码负控 4 failed / 1 passed | [reliability.md](evidence/reliability.md) §11 |
| `REL-03` | 报告新鲜度/过期判定 `_db_row_to_record` 两处 `except Exception` 把读取失败当作 fresh | `app/services/report_store.py` 移除吞异常，仅查询正常无行保留既有回退；异常走 API 统一 500 `internal_error` 可 trace | 同文件新增 4 项（共 9 项）；旧代码负控 3 failed / 1 passed，源码已还原（sha256 一致） | [reliability.md](evidence/reliability.md) §12 |
| 注入修复 | `office_parser` DTD 预检可被 UTF-16/32 编码绕过，实体展开风险 | `tools/document_analyzer/office_parser.py:112` 拒绝 UTF-16/32 编码的 DTD 文档 | 多种编码参数化回归 + UTF-16 负控；`ooxml_dtd_rejected` | [injection-file-api.md](evidence/injection-file-api.md) §2–§3 |

新增回归测试合计 **103**：安全 83（t2 54 + t3 29，含 3 项负控）、可靠性 6、报告存储 fail-closed 9、端到端演练 5。无既有测试被删除；无断言被放宽；`tests/cases` 仍为 279 passed。

残余观察（不阻断本任务，已入下一轮清单）：

- `wizard_store.py:1025-1037` `_release_reservation` 捕获 `sqlite3.Error` 后 `pass`，提交失败清理时 draft 可能滞留 `submitting`（`OBS-WIZ-01`）。
- `web/pages.py:37-48` 首页最近草稿 best-effort 兜底（`OBS-WIZ-02`）。
- API 存储错误统一 500 `internal_error`，与 CLI 显式 `storage_error`/`io_error` 粒度不同（`OBS-REL-01`）。
- 报告 `created_at` 为墙钟时间，原始字节含生成时间（§7.2 已说明规范化判定）；向导在未挂载已知价格目录时软评分/成本为显式 `unknown`（`OBS-E2E-01`）；`case_09` 部署要求下未授权外发负控直接 blocked（`OBS-E2E-02`）。

---

## 7. 发布候选与干净环境结果

### 7.1 离线验证结果（t18 在 README 冻结后刷新；t13/t6 为历史节点）

- **37/37 项检查通过**（`verdict: pass`；t18 在 README 冻结后刷新：`generated_at 2026-12-16T08:03:51.838239+00:00`、`release_input_digest sha256:53ce0fdb…`、干净副本 279 文件、全量 167.66s；t13 的 `5b7e259f…`/278 文件/183.33s 与 t6 的 `48abe4a7…`/271 文件/188.87s 仅作历史）；验证脚本 [scripts/verify_release_candidate.py](../scripts/verify_release_candidate.py)；机读记录 [release-candidate-run.json](evidence/release-candidate-run.json)；证据说明 [release-candidate.md（证据）](evidence/release-candidate.md) §10–§11。
- 干净副本（t18 在 README 冻结后为 279 文件；t13 的 278 文件与 t6 首轮 271 文件仅作历史）+ 全新 venv（site-packages 离线重定位，`pip check` 干净）+ 剥离环境变量：
  - 全量 pytest **2118 passed, 1 warning, 167.66s**（t18 在 README 冻结后干净副本 279 文件）；
  - 契约 `--check` 退出码 0；`demo_stage6/7` 退出码 0；
  - `init_db` 两次幂等，12 表 0 行，schema 摘要一致；
  - 两轮独立临时库 + 独立 uvicorn（仅 `127.0.0.1`）流程：example 画像 201 → 推荐 `rec_79e2b0eafcd1de0c2e91475fceabe8ef`（`no_suitable_solution`，正式目录为空导致三档 `not_generated`）→ 报告 `report_3f0a94055026c56113540e8f030956aa`（`no_solution`，13 章节）→ JSON/HTML 导出与清单一致 → 固定 CLI 复算 `matched`；
  - 两轮推荐 id/正文/追溯、报告 id、去掉 `created_at` 的报告正文摘要（`a4ccecf23738f4e8bf75c14874054121ed1558aa88679e14caf6376f0bc89adb`）与 HTML 规范化摘要一致；JSON/HTML 原始导出与 `report_digest` 的唯一差异为契约内嵌的报告生成墙钟时间 `created_at`（`app/services/report_engine.py:716`）；
  - 全程后默认库 12 表全 0 行、`data/` 仅 `.gitkeep` + 空库、无游离日志/sqlite、源目录摘要不变；静态审计：无网络客户端导入、无通配监听、仅 3 个已声明 `RAG_PLANNER_*` 变量、日志仅 stderr。

### 7.2 可复现性判定

- 相同输入、规则、目录、价格与公式快照下，核心结论（推荐 ID/正文/追溯/排除与解除条件、报告 ID、规范化报告正文摘要、复算结果）可复现；固定复算比较 3300 字段、0 差异，忽略字段仅 `$.created_at`。
- 报告原始字节内含生成墙钟时间，两次全新生成的原始 `report_digest`/导出字节不同；这是既有产品契约，不是本次验证掩盖差异：判定改为“规范化 `created_at` 后的正文摘要 + 相同 report_id + 固定复算 matched”，并在证据中如实说明。未修改产品契约。
- 正式目录为空时示例流程得到保守的 `no_suitable_solution`/`no_solution`（成本未知→不生成方案）；生成具体方案的路径由 `tests/cases`（10 案例 11 变体）与 `tests/drills`（仅测试目录夹具 `test_only`）覆盖。**试点需要生成方案时，必须由业务方加载经批准的正式目录数据**；测试夹具不得进入正式库。

### 7.3 发布阻断项（待批准，未执行）

| 编号 | 事项 | 状态 | 数据边界 / 影响 / 费用 / 回滚 | 解除条件 |
|---|---|---|---|---|
| `RC-BLOCK-01` | 从零 `pip install -r requirements-dev.txt` | **blocked**（离线策略） | 联网仅访问公共包索引下载 8 个直接依赖及传递依赖的公开 wheel/元数据，不发送企业/用户数据或仓库内容；补齐“从零安装”门禁，不改变代码与离线运行行为；无付费 API，仅带宽与数分钟机器时间；失败仅删除新增锁/wheelhouse，不触碰产品代码与数据库。详见 [release-candidate.md](release-candidate.md) §2 | 用户/captain 批准一次性 PyPI 访问，或提供离线 wheelhouse |
| `RC-BLOCK-02` | 带哈希的完整传递依赖锁 / wheelhouse | **blocked**（离线策略） | 同上；当前仅直接依赖固定 + 19 个传递包无哈希 freeze 快照 | 同上；生成哈希锁并验证全新 venv 安装，重跑发布验证 |

### 7.4 发布证据刷新记录（`OBS-DIGEST-01`，已由 t13 关闭，t18 重跑后保持关闭）

- t6 首轮记录的 `release_input_digest` 为 `sha256:48abe4a726061df662cc34c2f0f46b65619be58032140c2dc2b942bc26b60e71`、干净副本 271 文件、188.87s，仅作为历史值保留。`DIGEST_FILES` 包含 `README.md`；`docs/` 不在 `release_input_digest` 的摘要目录集合内，但会随干净副本复制并影响文件计数证据。
- t18 在 README 冻结（t17，sha256 e76b11d6…）后重跑 `scripts/verify_release_candidate.py` 并刷新发布候选与证据：`generated_at 2026-12-16T08:03:51.838239+00:00`、`verdict=pass`、37/37、`release_input_digest sha256:53ce0fdb96689f65e1135f872c94eb5dfb3efae8a7b72d25d945dd27cec8a8b0`、干净副本 279 文件、全量 pytest 2118 passed / 167.66s；`OBS-DIGEST-01` 保持关闭；详见 [release-candidate.md（证据）](evidence/release-candidate.md) §10–§11。t13 的 `generated_at 2026-12-16T07:37:24Z`、`sha256:5b7e259f69405917ea1e4194749394b45fdf51f3a2015a45eb061761bc780fa8`、278 文件、183.33s 为历史记录。
- 时点说明：279 为 t18 在 README 冻结后运行时刻的文件数（含 `docs/evidence/independent-review.md`；docs/ 不计入发布摘要但计入干净副本文件数）；任何被测输入（含 `README.md`、`scripts/`、`tests/` 等）变更后仍须重跑验证脚本刷新证据；t6 与 t13 的旧值不再作为当前值引用。

---

## 8. 未通过/blocked 项、阻断试点问题与限定范围试点判断

### 8.1 未通过项

- **failed：0**。
- **pending：5**（4 项人工确认 + 1 项真机浏览器检查，见 §2.4）。
- **blocked：1**（`ACC-OPS-002` 发布安装门禁，`RC-BLOCK-01/02` 保持 blocked，见 §2.5）。
- **已收口**：`ACC-OPS-005` 交付文档项在 t20 第三轮独立复核 verdict=pass 后由 t14 改为 passed（`DOC-BLOCK-01` 关闭，见 §2.5、§8.2）。
- 6 项 `not_applicable` 候选未生效；矩阵 `not_applicable` 为 0。

### 8.2 阻断试点的问题

| 编号 | 事项 | 状态 | 影响 / 解除条件 |
|---|---|---|---|
| `PILOT-BLOCK-01` | 真实企业试点（人员、真实业务数据、许可/授权） | **blocked** | 当前仅离线脱敏内部演练；需企业提供授权人员、脱敏或合规数据与许可后按正式试点流程另行验收。**不得以内部演练冒充企业验收** |
| `EXT-BLOCK-01` | 外部服务与真实 LLM/OCR/监控对接 | **blocked** | 阶段 8 要求离线；已以零外调守卫与 fail-closed 负控覆盖；真实对接需企业授权后另行验证，不得宣称已实测 |
| `RC-BLOCK-01` / `RC-BLOCK-02` | 从零联网安装、哈希锁/wheelhouse | **blocked** | 影响发布可复现性门禁；需批准 PyPI 访问或提供离线 wheelhouse；离线运行结论不受影响，但正式发布需补齐 |
| `BROWSER-BLOCK-01` | 真实浏览器 DOM/CSP 执行验证 | **blocked** | 当前仅 HTTP/静态/JS 汇审计/单测；正式试点前应做离线真实浏览器检查并记录（`ACC-REPORT-006`） |
| `DOC-BLOCK-01` | 独立复核后的文档一致性收口 | **已关闭**（t20 后 t14 收口） | t9 三份文档已产出；t10/t16 两轮 `needs_revision`（IR-01/02/03、IR-05/06）→ t15/t17/t18/t19 修订；t20 第三轮独立复核 `verdict=pass`（IR-05/06 关闭）；t14 收口：`ACC-OPS-005` passed、`DOC-BLOCK-01` 关闭；发布证据已刷新（`OBS-DIGEST-01` 保持关闭） |
| 正式目录为空 | 硬件/模型/价格正式目录无条目 | **业务前置** | 真实方案生成与成本估算需业务方提供经批准的正式目录数据（`NB-COST-01`）；测试夹具 `test_only` 不得用于正式库 |
| 人工确认 4 项 | 业务/数据/安全/法务/试点确认 | **pending** | 见 §2.4 与 [human-acceptance-checklist.md](human-acceptance-checklist.md)；未确认前不得对外作合规或生产适用承诺 |
| 用户确认 6 项 NA 候选 | `NA-001`~`NA-006` | **pending_user_confirmation** | 未确认前保持 pending，不得改为 `not_applicable` |

另有非阻断观察项（`OBS-*` 15 条）见 §5.4、§6 与下一轮清单；follow_up 两条（`DOC-BLOCK-01` 已由 t14 关闭、`OBS-DIGEST-01` 已由 t13 刷新关闭并在 t18 重跑后保持关闭）均保留历史记录。

### 8.3 是否适合试点及理由

**结论：有条件适合“限定范围的离线脱敏试点准备/内部受控验证”；不适合直接进入正式企业验收或生产使用。**

支持开展限定范围试点的系统事实：

1. 端到端闭环离线通过：八步向导→不可变快照→负载/文档分析→成本/评分→三档/无合适方案→HTML/JSON 报告→固定复算，5 条脱敏演练与 2118 项全量回归通过；
2. 硬约束与边界：10 案例 11 变体硬断言通过（279 passed），硬约束违规数 0；`unknown` 走保守分支，无“未知即允许”；无合适方案与排除原因/解除条件明确；
3. 默认零外调与失败关闭：已测路径外调尝试 0；日志/错误/报告最小化与注入/文件/API 安全负控通过且具备辨别力；
4. 可复现与可追溯：相同快照核心结论可复现，固定 CLI 复算 `matched`；问题台账、trace/evidence 可追踪；数据库 Schema 未变更，回滚与备份路径清晰；
5. 文档与边界透明：验收矩阵、发布候选、部署运维、试点操作、人工确认清单与下一轮清单齐备；不宣称合规/认证/数据一定安全/性能一定满足生产/推荐即采购决策。

必须满足的前提条件（缺一不可）：

1. 试点范围严格限定为**本机单用户、`127.0.0.1`、离线/隔离网络、脱敏或合成数据**；不得暴露公网、不得多人共享、不得直接接入真实企业敏感数据；
2. 业务方提供并批准正式硬件/模型/价格目录（版本化），明确数据来源与适用性；否则只能做无方案/保守分支演练；
3. 企业业务/数据、安全、法务、技术专家与试点用户按 [human-acceptance-checklist.md](human-acceptance-checklist.md) 完成确认并签署（当前全部 pending）；**未签认前不得对外宣称验收通过、合规或可上线**；
4. 若宣称发布候选可“从零联网安装/可复现依赖”，须先解除 `RC-BLOCK-01/02`（或由用户明确书面豁免并记录）；发布证据已由 t18 在 README 冻结后刷新（`OBS-DIGEST-01` 保持关闭），任何被测输入变更后须重跑；
5. 正式试点前完成真实浏览器 DOM/CSP 检查（`BROWSER-BLOCK-01`/`ACC-REPORT-006`）；真实企业试点须解除 `PILOT-BLOCK-01`，需要外部服务时须另行授权与验证（`EXT-BLOCK-01`），不得以模拟或演练冒充；
6. 接受当前非目标与已知限制：无认证/授权/HTTPS/限流/CSRF、SQLite 单文件、无真实 ENOSPC 复现、非向导 API 无全局 413、报告含墙钟 `created_at`、无真实外部 PoC/GPU 实测。

不建议开展的情形：公网或多人环境、真实企业敏感数据无授权、需要外部模型/OCR/监控、将系统结论作为采购或合规决定、要求实时生产级性能/安全保证。

### 8.4 首版验收结论（系统侧建议）

- **系统离线验证：通过**（61 项：55 passed / 0 failed；5 pending 为 4 项人工确认 + 1 项真机浏览器检查；1 blocked 为发布安装门禁 `ACC-OPS-002`（`RC-BLOCK-01/02`）；交付文档项 `ACC-OPS-005` 已由 t14 在 t20 独立复核 `verdict=pass` 后收口为 passed）。
- **发布候选：条件放行**（离线门禁 37/37，t18 在 README 冻结后刷新：`generated_at 2026-12-16T08:03:51.838239+00:00`、摘要 `sha256:53ce0fdb…`、干净副本 279 文件、全量 167.66s；`OBS-DIGEST-01` 保持关闭），`RC-BLOCK-01/02` 待批准；独立复核 t20 已 `verdict=pass`，t14 已完成文档项收口（`ACC-OPS-005` passed、`DOC-BLOCK-01` 关闭）。
- **试点建议：有条件进入“限定范围离线脱敏试点准备/受控验证”**，条件见 §8.3；**不宣告正式验收通过，不建议直接进入正式企业试点或生产**。
- **正式验收通过的前置**：4 项人工确认签署、`PILOT-BLOCK-01` 解除、真实浏览器检查（`ACC-REPORT-006`/`BROWSER-BLOCK-01`）、视对外口径解除 `RC-BLOCK-01/02`（`ACC-OPS-002`）与 `EXT-BLOCK-01`；独立复核与文档一致性项已完成收口（t20 verdict=pass、t14），但系统仍不宣告正式验收通过。

---

## 9. 合规边界与人工确认

- 本系统只验证自身行为、边界判断与可追溯性；**不自行宣称合规、认证、数据一定安全、性能一定满足生产或“推荐即采购决策”**。合规/适用性表述必须可追溯到企业确认或版本化来源；当前无企业声明，故合规相关表述均为待确认事项。
- 系统不得伪造签名/批准记录；本报告、矩阵与发布候选文档均不包含任何人工签字；`ACC-COMP-001`、`ACC-COMP-002`、`ACC-COMP-003`、`ACC-INPUT-007` 保持 pending。
- 需企业确认的事项、角色与清单见 [human-acceptance-checklist.md](human-acceptance-checklist.md)；在该清单取得真实签认前，本报告的“通过”仅指系统离线验证结果。
- `not_applicable` 候选 6 项（`NA-001`~`NA-006`）须由用户/产品负责人确认；未经确认不得改为 `not_applicable`。未确认前相应矩阵项保持 pending，候选状态为 `pending_user_confirmation`、`user_confirmed=false`。
- 数据与隐私：本次验证未使用真实企业数据、未连接外部服务；报告与数据库可能包含试点输入的结构化数据与脱敏文本，试点中应按企业数据分级与文件权限制度保护，日志/备份/导出报告按 [deployment-operations.md](deployment-operations.md) 管理。

---

## 10. 主要变更文件与交付文档

### 10.1 阶段 8 产品/CLI 代码（最小修复）

| 文件 | 变更 | 证据 |
|---|---|---|
| `tools/document_analyzer/office_parser.py` | 拒绝 UTF-16/32 编码 DTD 绕过 | [injection-file-api.md](evidence/injection-file-api.md) |
| `app/services/report_store.py` | 收窄报告存储静默异常回退；移除新鲜度/过期判定的 `except Exception` | [reliability.md](evidence/reliability.md) §11–§12 |
| `app/cli/recompute.py` | DB 不可用/损坏返回 `storage_error`/`io_error`、退出码 2、stderr JSON、stdout 为空 | [reliability.md](evidence/reliability.md) §2 |

未修改：需求文档、`contracts/`、Schema、规则/架构/目录数据、估算/评分/校准/报告契约逻辑、既有测试断言、案例期望。

### 10.2 阶段 8 新增测试

| 文件/目录 | 新增用例 |
|---|---:|
| `tests/security/`（10 个测试文件 + `conftest.py`） | 83（t2 54 + t3 29，含 3 项负控） |
| `tests/unit/test_reliability.py` | 6 |
| `tests/unit/test_report_store_failclosed.py` | 9（t11 5 + t12 4） |
| `tests/drills/test_pilot_drills.py`（+ `conftest.py`） | 5 |
| **合计** | **103** |

### 10.3 交付与证据文档

| 文档 | 作用 |
|---|---|
| [README.md](../README.md) | 更新测试/发布/矩阵/阶段 8 边界与交付文档入口（t7；t9 同步文档状态；t15 按 t10 复核 IR-01/02/03 统一文档事实；t17 定稿冻结：移除易变内嵌值并指向证据文件，sha256 e76b11d6…，1150 行） |
| [acceptance-matrix.yaml](acceptance-matrix.yaml) + [acceptance-matrix.summary.json](acceptance-matrix.summary.json) + [scripts/validate_acceptance_matrix.py](../scripts/validate_acceptance_matrix.py) | 61 项需求追溯矩阵、状态/证据/问题台账与机器校验 |
| [acceptance-report.md](acceptance-report.md)（本文件） | 首版验收结论汇总与试点判断 |
| [human-acceptance-checklist.md](human-acceptance-checklist.md) | 企业安全/法务/业务/技术人工确认清单（当前无签认） |
| [next-iteration-backlog.md](next-iteration-backlog.md) | 下一轮迭代清单（缺陷/安全/可用性/性能/成本/企业反馈） |
| [deployment-operations.md](deployment-operations.md) | 部署、备份/恢复、监控、故障处理与安全边界 |
| [pilot-operation-guide.md](pilot-operation-guide.md) | 试点准备、执行、数据边界、问题记录与人工确认流程 |
| [release-candidate.md](release-candidate.md) + [evidence/release-candidate.md](evidence/release-candidate.md) + [release-candidate-run.json](evidence/release-candidate-run.json) + [requirements.lock.txt](evidence/release-candidate-requirements.lock.txt) + [scripts/verify_release_candidate.py](../scripts/verify_release_candidate.py) | 发布候选冻结清单、依赖快照与干净环境验证证据（t6 首轮 + t13 文档定稿后刷新 + t18 在 README 冻结后刷新） |
| [evidence/privacy-boundary.md](evidence/privacy-boundary.md) | 权限/隐私/数据边界/日志最小化证据（54 用例） |
| [evidence/injection-file-api.md](evidence/injection-file-api.md) | HTML/报告注入、文件/API 安全与负控证据（29 用例 + 3 负控） |
| [evidence/reliability.md](evidence/reliability.md) | 可靠性/异常/故障注入/全量回归及 REL-01/02/03 修复证据 |
| [evidence/e2e-drills.md](evidence/e2e-drills.md) | 5 条端到端脱敏演练证据与 blocked 项 |

---

## 11. 声明与签认栏

- 本报告由 docs 依据仓库内测试与演练证据编制，**不构成企业人工确认、正式验收签字或发布批准**。任何签认必须由真实授权人员在 [human-acceptance-checklist.md](human-acceptance-checklist.md) 中填写；系统不代签、不预填、不伪造。
- 独立复核：t10、t16 两轮 `verdict=needs_revision` → t15/t17/t18/t19 修订 → t20 第三轮 `verdict=pass`（IR-05、IR-06 关闭；证据 [independent-review.md](evidence/independent-review.md)）；t14 已收口 `ACC-OPS-005`/`DOC-BLOCK-01`（passed/closed）。其余人工确认与 `ACC-OPS-002`/`RC-BLOCK-01/02` 等仍按各自状态保持。
- 报告版本：v1.0（2026-12-16，阶段 8 / t9；t15 按 t10 复核修订；t19 同步 t18 发布事实；t20 第三轮独立复核 pass 后 t14 收口更新）。

| 角色 | 姓名/单位 | 日期 | 结论（待填） | 签字（待填） |
|---|---|---|---|---|
| 企业业务负责人 | 待填写 | 待填写 | 待填写 | 待填写 |
| 企业数据负责人 | 待填写 | 待填写 | 待填写 | 待填写 |
| 企业安全负责人 | 待填写 | 待填写 | 待填写 | 待填写 |
| 企业法务/合规负责人 | 待填写 | 待填写 | 待填写 | 待填写 |
| 企业技术/IT 负责人 | 待填写 | 待填写 | 待填写 | 待填写 |
| 试点项目负责人（产品） | 待填写 | 待填写 | 待填写 | 待填写 |

---

## 附录 A：t10 / t16 复核门禁闭环索引（历史 `needs_revision`，非未完成开发任务）

> 说明：AgentTeams 的质量复核任务以 `verdict=pass/needs_revision/reject` 作为结果；`needs_revision` 按门禁语义必须将复核任务记为 `failed`。因此 t10、t16 在任务看板中显示为 failed/未通过，**不是遗留缺陷或未完成功能**，其发现均已在后续修复并由 t20 复核 `verdict=pass` 关闭。历史结论按原样保留，不改写、不把 failed 改标为 passed/not_applicable。

| 复核轮次 | 结论 | 发现 | 修复与关闭证据 | 最终状态 |
|---|---|---|---|---|
| t10（第 1 轮独立复核） | `needs_revision` | IR-01：多份最终文档仍把旧发布摘要（`48abe4a7…`/271 文件/188.87s）作为当前值；IR-02：矩阵/摘要仍称 t9 文档“尚未生成”、`ACC-OPS-005` 的 blocked 依据过期；IR-03：验收报告 §6.9 关于 NA-001 的口径提示过期；IR-04：根目录遗留 4 个未跟踪探针输出文件 | IR-04 由 captain 删除 4 个临时文件；IR-01/02/03 由 t15 修订文档并重建矩阵摘要（`scripts/validate_acceptance_matrix.py --write-summary`） | 已关闭（t16 复核确认 IR-02/03/04 关闭，IR-01 文本修订完成） |
| t16（第 2 轮返工复核） | `needs_revision` | IR-05（high，阻断收口）：t15 修改了属于 `DIGEST_FILES` 的 `README.md` 但未重跑发布验证，导致当前 `release_input_digest`（`sha256:212be3d2…`）与 run.json/文档宣称的 `sha256:5b7e259f…` 不一致；IR-06（low）：文档把复核任务编号误写为 t14（应为 t16，t14 是复核通过后的收口任务） | IR-05：t17 定稿 README 并移除易变内嵌摘要/耗时/文件数/矩阵状态，t18 在 README 冻结后重跑 `scripts/verify_release_candidate.py`（37/37、`verdict=pass`、新摘要 `sha256:53ce0fdb…`、干净副本 279 文件、2118 passed/167.66s），t19 将 docs 同步为新事实且不动 README；IR-06：t19 统一改为“t16 复核 / 待 t20 复核通过后由 t14 收口” | 已关闭（t20 复核确认 IR-05/06 关闭） |
| t20（第 3 轮独立复核） | `pass` | 无阻断项；独立重算摘要 `sha256:53ce0fdb…` 与 run.json 一致，10 棵 DIGEST 树与 t13/t16 记录一致，README 冻结 sha256 `e76b11d6…` 未变；保留 OB-06（run.json/脚本中 NA-001 措辞）与 OB-08（summary issue_register 派生格式）为非阻断观察 | t20 记录见 `docs/evidence/independent-review.md`（§复核第 3 轮）；t14 据此将 `ACC-OPS-005` 置为 passed、关闭 `DOC-BLOCK-01`，矩阵统计为 55 passed / 5 pending / 1 blocked / 0 failed / 0 not_applicable | 复核通过；t14 收口完成 |

- **范围声明**：上述问题均属文档/发布摘要一致性（t15–t19 已修复），t10 同时确认产品行为、测试、安全与发布数据本身通过（两次全量 2118 passed、变异负控红→恢复绿、矩阵状态未被伪造）。本轮未触及产品代码/测试/契约/脚本，`README.md` 冻结未改，本附录仅追加在 `docs/` 下（`docs/` 不计入 `release_input_digest`）。
- **未变更事项**：`RC-BLOCK-01/02`、`ACC-OPS-002` 保持 blocked；4 项人工确认保持 pending；6 项 `not_applicable` 候选保持 `pending_user_confirmation`（`user_confirmed=false`）；真实企业试点 `PILOT-BLOCK-01` 保持 blocked。
