# RAG Planner 试点操作指南（阶段 8 · 离线脱敏演练与验收准备）

- 适用版本：RAG_Planner `0.1.0` 试点首版发布候选（契约/数据库 Schema `1.0.0`）
- 文档定位：指导试点参与者在**离线、脱敏、本机单用户**条件下完成"新建项目 → 八步向导 → 本地文档样本分析 → 快照/推荐 → 报告 → 固定复算 → PoC 模拟/导入 → 人工确认"的完整操作，并说明如何正确阅读估算、实测、置信度与"无合适方案"。
- 重要边界：本文档基于阶段 8 的离线测试与脱敏演练（`docs/evidence/`），**不是**真实企业试点报告，也不构成合规认证、数据"一定安全"的保证、生产性能承诺、采购建议或人工签字。真实企业试点当前处于 blocked（缺参与人员、真实脱敏数据与书面许可）；内部演练不得冒充企业验收（`docs/evidence/e2e-drills.md` §4.3）。
- 配套文档：[README](../README.md)、[部署与运维说明](deployment-operations.md)、[发布候选说明](release-candidate.md)、[验收矩阵](acceptance-matrix.yaml)、[人工确认清单](human-acceptance-checklist.md)、[验收报告](acceptance-report.md)、[下一轮迭代清单](next-iteration-backlog.md)

> **状态提醒（截至阶段 8 文档冻结）**：验收矩阵 61 项在初始基线为 `pending`；4 项人工确认（`ACC-INPUT-007`、`ACC-COMP-001/002/003`）保持 `pending`；6 项 `not_applicable` 候选（`NA-001`~`NA-006`）保持 `pending_user_confirmation`，未经你/企业明确确认不得由系统改为 `not_applicable`；`RC-BLOCK-01/02` 待批准；真实企业试点待企业参与。任何"通过/签认"都必须由有权限的人工角色依据真实证据填写。

---

## 1. 试点目标、角色与信息分类

### 1.1 本工具在试点中做什么、不做什么

- 做：把企业输入的结构化画像（规模、负载、数据边界、部署、预算偏好、样本统计）转成**确定性**的规则评估、可行候选、三档方案/无合适方案、成本与评分（未知保持未知）、可追溯 HTML/JSON 报告、固定 CLI 复算，以及可选的离线 PoC 结果导入与合格校准。
- 不做：不调用外部大模型/云服务/OCR/监控；不读取文档正文；不自动部署真实 RAG 集群；不做生产权限系统同步、在线持续评估、自治 Agent 或跨系统写操作；不保证合规/认证/数据一定安全/性能满足生产；推荐不是采购决策。
- 正式目录（`catalogs/pricing.yaml`、`hardware.yaml`）当前无价格/硬件条目，因此默认真实输入下成本与资源需求保持 `unknown`，很多流程会得到**保守的** `no_suitable_solution`；这符合"未知不能当 0/当允许"的口径，不是报错。需要生成具体方案时，必须由企业提供经批准的正式目录数据，不能改正式目录去凑 demo。

### 1.2 试点角色（均为人工角色，系统不代替）

| 角色 | 建议参与人 | 职责 |
|---|---|---|
| 试点负责人 | 企业业务负责人/项目负责人 | 确定试点范围与目标、组织人工确认、对真实试点结论负责 |
| 数据/知识库负责人 | 企业数据负责人、IT/知识库管理员 | 提供经批准的脱敏样本、确认真实数据规模与代表性、管理样本存储与访问权限 |
| 安全/法务负责人 | 信息安全、合规/法务 | 审核数据出域边界、外部服务授权、隐私与合规表述，确认报告适用性与免责声明 |
| 试点用户/领域专家 | 一线业务用户、检索/知识库专家 | 实际走查向导与报告、评审分析结果与推荐合理性、提供反馈与修改建议 |
| 平台运维/规划工程师 | 企业 IT 或规划人员 | 安装/启动/备份/健康检查、执行本地分析和 CLI、协助导出报告与复算 |
| 文档维护 | 产品/交付文档负责人 | 汇总证据、维护验收矩阵、清单与迭代清单；不代替人工签认 |

当前没有真实企业人员参与阶段 8 的验证，因此真实试点相关的 `ACC-INPUT-007`、`ACC-COMP-003` 等仍为 `pending`，不得代填姓名、日期或“同意”。

### 1.3 严格区分六类信息（请在试点记录与报告中保持同样区分）

| 类别 | 含义 | 在本工具中的表现 |
|---|---|---|
| 系统验证事实 | 离线测试/演练可重复观察到的系统行为 | 测试通过、`trace_id`/`report_id`/`run_id`、固定复算 `matched`、离线 0 外调；见 `docs/evidence/` |
| 企业声明 | 企业填写的输入与授权（可能不准确） | 向导/画像字段（数据边界、预算、样本代表性、授权说明）；`unknown` 保持待确认，不视为事实或允许 |
| 估算 | 由版本化公式、峰值系数/区间假设推导的规划数字 | `workload_profile`、`cost_estimate` 的 `lower..upper` 区间、`source=estimate`/`source=extrapolated`、公式与置信度 |
| 样本实测 | 对经批准样本在本机离线分析得到的统计量 | 文档画像 `DocumentProfile` 的 `read_status`/指标（`measured`/`inferred`/`unknown`）、`analysis_id`/`trace_id`、`source=extrapolated` 外推 |
| PoC 实测 | 外部真实环境运行并导入、通过合格判定的指标 | 仅 `external_real` + `complete` + `pass` 等满足条件的运行可校准；带 `run_id`/`benchmark_trace_ids`/`calibration_version_id` 与校准前后值；**本阶段未接入真实外部探针** |
| 人工审核结论 | 人基于证据作出的审核、接受或拒绝 | 人工确认清单签认、验收结论；系统不生成、不伪造，当前多为 `pending` |

> 特别注意：`docs/demo_stage7.md` 路径 B 的 `external_real` 运行是**合成测试夹具**，仅用于验证"导入→校准→重新推荐→复算"链路，不是真实模型或企业实测数据；模拟运行（`simulated`）只验证链路，永不参与正式校准与正式报告。

---

## 2. 试点前准备（环境、数据库与批准）

1. **准备离线环境**：Python 3.12；按 [部署与运维说明](deployment-operations.md) §1 安装依赖（当前离线环境用已固定版本环境；从零联网安装 `RC-BLOCK-01` 与哈希锁/wheelhouse `RC-BLOCK-02` 待批准，不要把它们当作已完成）。本机启动服务只绑定 `127.0.0.1`，无认证/HTTPS/限流，**不要暴露到公网或共享网络**。
2. **使用独立的试点数据库**（不要用开发库或测试夹具库）：

   ```powershell
   $env:RAG_PLANNER_DB_PATH = "D:\rag_planner_pilot\pilot.sqlite3"
   $env:RAG_PLANNER_LOG_LEVEL = "INFO"
   $env:RAG_PLANNER_ENV = "pilot"
   .\.venv\Scripts\python.exe -m app.db.init_db
   ```

   备份/恢复、目录权限与日志说明见 [部署与运维说明](deployment-operations.md) §2、§6、§7。`init_db` 只打印解析后的数据库绝对路径；不会写入示例数据。
3. **确认试点输入口径**：由企业业务/数据负责人确认单量/请求量/文档规模/预算的填写口径与区间；不明确时保留 `unknown`/区间，**不要猜一个精确值**。
4. **确认样本授权与数据边界**：确定哪些样本可被本机离线分析、是否允许任何外部分析（默认不允许）、授权范围与有效期；由企业安全/法务确认，不由系统代填。
5. **准备启动与健康检查**：

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
   curl.exe -sS http://127.0.0.1:8000/healthz
   ```

   预期：`{"status":"ok","app_version":"0.1.0","schema_version":"1.0.0"}`。浏览器打开 `http://127.0.0.1:8000/wizard`。
6. **约定记录标识**：试点过程中保留每次提交的 `trace_id`、`report_id`、`draft_id`/`snapshot_trace_id`、PoC `run_id`/`calibration_version_id`；报告中已给出主要标识。反馈/问题单中写标识与脱敏描述，**不要粘贴企业敏感原文、密钥、文件名/路径或样本正文**。

---

## 3. 样本准备、脱敏与本地文档画像

### 3.1 样本用于什么

本地文档分析器（`tools/analyze_documents.py`，纯标准库、只读、离线）用于产出**统计画像** `DocumentProfile`（格式/大小分布、抽样、试验分块、token/存储外推区间与失败分类），然后导入第 7 步影响负载/成本估算。它**不评估检索质量、不做 OCR、不解析 `.doc/.ppt/.xls`、不执行宏/脚本、不调用外部模型**；输出不是原文转录。

### 3.2 样本选择建议

- 与真实知识库结构相近的**经批准脱敏副本**：混合 PDF（文本型/扫描型/加密/损坏）、DOCX/PPTX/XLSX、TXT/MD/CSV、HTML、图片（PNG/JPG 等）；
- 覆盖主要语言（中文/英文/混合）与格式，便于分层抽样；样本代表性由企业确认并在向导第 7 步标明；
- 受支持的组合能让失败分类可观察：扫描型 PDF/图片会记为 `scanned`/`image_based` 且文字指标 `unknown`（不 OCR）；加密/损坏分别记录为失败，不按 0；旧版 Office/未知格式记录为 `unsupported_format`；
- 不要直接扫描整个磁盘、个人目录、系统目录或含未授权数据的共享盘；不要用符号链接/junction 目录作为输入（会被拒绝）；
- 分析器默认上限：扫描条目 10,000、选中文件 100、单文件 50 MiB、总量 500 MiB、深度 8（均可在命令行/配置中调整，调整属于试点决定并记录）；输出必须位于扫描目录之外、不能覆盖输入文件。

### 3.3 脱敏清单（分析前逐项检查）

- [ ] 删除或替换：个人姓名、身份证/手机号/邮箱、客户与供应商名称、合同金额、真实账号/密钥/Token/Cookie、内部 URL/主机名、精确地址等；
- [ ] 文件名与目录路径不会进入 `DocumentProfile`，但仍建议将样本目录与输出放在受控位置，避免目录名/文件名在其他地方泄露；
- [ ] `--source-label` 使用**脱敏标签**（如 `pilot_sample_batch_a`），不要写公司名、项目名、人名、路径或密钥（含路径形态/密钥样式的标签会被拒绝）；
- [ ] 样本与分析结果只在本机存储，按敏感级别管理访问权限；不要上传到外部网盘/服务；备份同样受控；
- [ ] 分析器只读、不改写/移动/删除源文件（测试对源目录内容与 mtime 做前后比对）；仍建议在样本副本上运行；
- [ ] 确认 `tests/fixtures/`、`docs/demo_stage7.md` 等测试夹具/合成数据不被当作真实企业样本或真实 PoC 结果。

### 3.4 运行分析并核对

在项目根目录执行（路径按实际替换）：

```powershell
.\.venv\Scripts\python.exe tools\analyze_documents.py `
  --directory E:\pilot_samples\batch_a --output D:\rag_planner_pilot\document_profile.json `
  --workdir . --strategy stratified --seed 20261216 `
  --source-label pilot_sample_batch_a `
  --max-selected-files 50 --max-file-size-bytes 52428800
```

- 退出码：`0` 成功；`2` 参数/配置/路径被拒绝（如 `path_traversal_rejected`、`symlink_directory_rejected`、`output_inside_input_directory`、`output_overlaps_input_file`、`invalid_setting`）；`3` 输出写入失败；`1` 内部错误。失败时 stdout 为空，stderr 一行 JSON（不含堆栈、正文、绝对路径）。
- 成功时 stdout 为小 JSON 摘要（`output` 只给输出文件名）；生成文件符合 `contracts/document_profile.schema.json`。用文本编辑器抽查：不含正文、脚本、文件名、绝对路径/配置路径/机器标识；`envelope.config_snapshot.config_version`、`seed`、上限与策略一致。
- 固定 `--seed`/`--created-at` 与输入后可逐字节复现输出。默认 `source_mode=directory`、`representativeness=partial_types`；显式列出文件时代表性为 `temporary_sample`。样本 <5 文件或失败率 >20% 会扩大区间并降低置信度；未提供 `full_file_count` 时全量总数保持 `unknown`（`null`）。
- 记录：`analysis_id`、`trace_id`、`counts`、`warnings`、`limitations` 与输出文件哈希，供导入与追溯。

更完整的格式边界与例子见 [README](../README.md) 4.7 节与 `tools/document_analyzer/README.md`。

---

## 4. 从新建项目到报告（八步向导操作）

### 4.1 新建草稿与填写八步

打开 `http://127.0.0.1:8000/wizard`，输入企业/项目名称创建草稿（或打开最近草稿），进入 `/wizard/{draft_id}`。左侧步骤条共 8 步（前 7 步填写，第 8 步确认与生成）：

| 步骤 | 界面标题 | 填写要点（结合企业确认） |
|---|---|---|
| 1 | 项目与场景 | 项目名称、行业、主要场景与查询类型；名称/说明只写脱敏测试名称亦可 |
| 2 | 文档规模与格式 | 文档总量（区间/自定义/不确定）、格式、语言、扫描件/表格占比、更新频率与规模、保留周期；不要用单个伪精确数替换未知 |
| 3 | 使用规模与时延 | 日活用户、人均日提问、活跃时段、请求集中度、可接受等待时间、时延指标（首字/完整响应）、回答长度、是否有脱敏访问日志；不确定选对应档位，不按 0 |
| 4 | 数据、安全与权限 | 数据敏感级；四个出域字段（原始文档/检索片段/用户问题/模型输出）分别填"允许/不允许/不确定"；外部服务许可、明确要求、个人信息、ACL 粒度、是否必须检索前 ACL 过滤、引用、审计、人工复核、可接受错误风险、是否需实时业务系统 |
| 5 | 部署方式与已有设备 | 部署模式；已有设备路径（已有/按预算新购/暂不确定）；多组设备与 GPU 按型号录入；已有设备不能当确定容量基线 |
| 6 | 预算、运维与偏好 | 币种与一次性/月度预算（区间/不确定）、是否硬上限、运维人员与能力、四项偏好排序（质量/成本/时延/运维简便）、可接受复杂度；偏好排序不得重复/遗漏 |
| 7 | 示例文件导入与本地分析 | 样本是否提供/代表性/来源/选择方法；本地处理确认；结构化分析结果 JSON 粘贴或选择 `.json`（≤1 MB）导入并校验；"文档画像"面板导入本地分析器产出的 `DocumentProfile` JSON（见 §4.2）；实测与手工估算分字段保留 |
| 8 | 输入确认与生成 | 按八步分组核对摘要；缺失/错误/硬冲突/设备风险/`unknown` 待确认置顶，可点击跳回修改；点击"校验并生成快照与推荐" |

操作规则：

- 每步可"校验本步"或"下一步"；输入自动保存（防抖）并可显式保存，刷新后从服务端草稿恢复；条件字段随选择显隐，隐藏字段值被清理。
- `unknown` 永远不会被默认为 `0`、`False` 或"允许"；保留到快照与推荐待确认项。数据出域边界为"不确定"时选公共模型 API 不会被视为可行；某些组合会直接是 `blocked` 硬冲突（如明确禁止出域却选公共 API），此时该画像可保存为追溯快照但不能生成推荐/报告。
- 并发/版本冲突（`409 wizard_revision_conflict`）时页面提示重新加载草稿，不要绕过服务端提交旧草稿。
- 第 7 步的"结构化分析结果"与"文档画像（DocumentProfile）"是两种不同输入：前者是 `CompanyProfile.sample` 的确认信息；后者是本地分析器的统计画像，导入后形成不可变分析记录、递增草稿 `revision`、使旧快照/旧推荐 `stale`。

### 4.2 导入文档画像（第 7 步）

1. 用 §3.4 生成 `document_profile.json`（确认退出码 0 与源目录未变）。
2. 在第 7 步"文档画像"面板选择本机文件（仅浏览器本机读取，不上传）或粘贴统计 JSON，点击导入并校验；或调用：

   ```powershell
   curl.exe -X POST "http://127.0.0.1:8000/api/v1/wizard/drafts/{draft_id}/document-profiles/import?expected_revision=1" `
     -H "Content-Type: application/json" --data-binary "@D:\rag_planner_pilot\document_profile.json"
   ```

3. 成功返回 `201`（`draft_id`、`revision`、`analysis_id`、`trace_id`、`status`、`confidence`、`measured`、`manual_estimate_preserved`、`analysis`、`draft`）；列表/详情接口可查看最新记录与原始 `profile`。
4. 核对：服务端只接受统计 JSON 请求体，**不读取本地目录/路径**；实测值写入 `measured`，手工估算保留在 `manual_estimate`；`workload_profile.document_analysis` 以 `source=extrapolated` 增量输出（公式 `doc_analysis_*_v1`、版本 `1.1.0`），与手工 `documents` 换算独立。
5. 常见错误：`422 document_profile_invalid`（契约/字段/版本不符；`details` 只含字段路径与固定消息，不回显正文/值/路径——确认是完整原始统计 JSON，不是裁剪片段）；`413 payload_too_large`（超过 1,000,000 字节）；`409 document_analysis_conflict`（同一 `analysis_id` 重复导入，重新运行分析器生成新版本）；`409 wizard_revision_conflict`（`expected_revision` 不匹配，刷新草稿后重试）。

### 4.3 提交生成不可变快照与推荐

- 第 8 步核对后点击"校验并生成快照与推荐"。提交时在同一事务内校验、生成不可变 `CompanyProfile` 快照、负载/文档换算并绑定推荐；`blocked` 返回 `409 wizard_draft_blocked`，不写入快照/推荐；缺失/待确认未完成返回 `409 wizard_draft_incomplete`；未修改的同一版本重复提交返回 `409 wizard_already_submitted`；再次修改后提交会生成**新**快照与新推荐，旧快照保持不变并被标记 `stale`（`stale_reason=draft_modified` 或 `document_analysis_imported`）。
- 提交后修改任意字段：下次读取会明确提示旧快照/旧推荐已过期；旧推荐读取为 `state=stale`，再次请求推荐返回 `409 wizard_recommendation_stale`；重新提交生成新快照/新推荐。旧报告也会在新输入出现后标记 `stale`（旧报告不覆盖、可读取）。

### 4.4 阅读结果页与生成报告

结果页展示（阶段 4/5/6/7 增量）：

- 三档（经济/均衡/高质量）方案对比、选择理由、未生成原因与解锁条件；候选被排除的原因、`rule_id`/版本；风险、`blocked` 硬冲突、`unknown` 待确认项与缺失信息；
- 成本明细、快照与预算判定（未知时显示"未估算/部分可计算/未知"并列缺失项，不显示 0/不称"免费"）；四维软评分依据与贡献（未知保持未知）；
- 版本与追溯：快照 `trace_id`、规则/架构/目录版本、`formula_registry_version`、`report_id`、成本快照/公式版本；PoC 校准后追加 `provenance`（`run_ids`、`benchmark_trace_ids`、`calibration_version_id`、`baseline_report_id`、`metric_changes`、`ranking_impact`）；
- HTML/JSON 报告下载入口；过期报告显示 `stale`，需显式确认 `allow_stale` 才能下载。

生成/下载报告（也可用页面按钮；以下为 API 方式，供运维/工程师复核）：

```powershell
# 用保存的画像 trace_id 生成并持久化报告（幂等；返回 report 视图，含 freshness 与 downloads）
$body = '{"trace_id":"<你的画像 trace_id>"}'
$body | curl.exe -sS -X POST http://127.0.0.1:8000/api/v1/reports -H "Content-Type: application/json" --data-binary "@-"

# 读取报告视图 / 下载 JSON、HTML / 读取 sidecar 清单
curl.exe -sS http://127.0.0.1:8000/api/v1/reports/<report_id>
curl.exe -sS -o report.json "http://127.0.0.1:8000/api/v1/reports/<report_id>/download?format=json"
curl.exe -sS -o report.html "http://127.0.0.1:8000/api/v1/reports/<report_id>/download?format=html"
curl.exe -sS "http://127.0.0.1:8000/api/v1/reports/<report_id>/manifest?format=html"
```

- 报告固定 13 节（企业需求摘要、推导参数、三档方案及差异、组件/资源与成本、不推荐方案及原因、假设与风险、缺失信息、PoC 验证步骤、版本与追溯、输入三态清单与待确认、成本口径与价格快照、估算/实测标识与置信度/复算方式、无合适方案时的结论与解除条件）。JSON 为纯 Report JSON；HTML 全转义、CSP 禁用外部资源、无脚本，明确区分估算/样本实测/PoC 实测，并声明不构成合规认证/报价承诺/上线保证。
- 报告/导出含企业输入与规划数据，导出后按敏感文件管理；不要上传外部。报告 API 响应带 `Cache-Control: no-store`。
- **过期**：新输入快照出现后旧报告 `stale`。`GET /api/v1/reports` 默认排除 stale（`include_stale=true` 才包含）；下载/清单默认 `409 report_stale`，确需归档旧版时显式 `allow_stale=true`，响应头仍声明 `X-Report-Stale: true`/`X-Report-Freshness: stale`；离线查看旧报告可用该显式参数，但不得把它当最新。
- **test-only**：若使用 `tests/fixtures/stage6/test_only_catalogs/` + `docs/demo_stage6.py` 查看带价格链路，导出会带 `test_only` 标记；这些不是正式报价，不得用于试点决策。

### 4.5 固定 CLI 复算

```powershell
.\.venv\Scripts\python.exe -m app.cli.recompute --report-id <report_id> --db-path "D:\rag_planner_pilot\pilot.sqlite3"
```

- 只用报告持久化的六类快照（`input`/`rule`/`catalog`/`price`/`formula`/`calculation`；校准报告另含校准快照）重算，不读当前目录/规则/价格，不读时钟，不重新请求 API；逐字段比较保存的报告与重算结果，差异以路径列出；`$.created_at` 在 `ignored_fields`，不掩盖其他差异。
- 退出码：`0` = `matched`；`1` = `mismatched`；`2` = 错误，stderr JSON，错误码含 `report_not_found`、`snapshot_missing`、`snapshot_invalid`、`recompute_failed`、`invalid_arguments`，以及数据库不可用/损坏时阶段 8 新增的 `storage_error`/`io_error`（stdout 为空）。快照缺失/篡改显式报错，不会静默改用当前目录/价格。
- 复算是验证报告可追溯、不可篡改的关键步骤；建议对每份纳入验收的报告至少执行一次并保存输出（脱敏后）与 `report_id`。

### 4.6 可选：直接使用画像 API

不使用向导时，也可按 README 示例通过 API 完成最小闭环：`POST /api/v1/company-profiles` 保存画像快照（示例 `examples/company_profile.example.json`）→ `POST /api/v1/recommendations`（请求体仅 `{"trace_id": "..."}`）→ `POST /api/v1/reports` → 下载/复算。注意：示例画像 `security` 四项出域均为 `false`、`sample.external_analysis_authorized=false`，且正式目录为空，因此得到保守的 `no_suitable_solution`/`no_solution` 属预期，不是故障；该流程用于验证闭环而非代表企业可生成方案。

---

## 5. 外部服务授权与数据出域

### 5.1 默认边界

- **默认零外调**：产品代码、向导/页面、离线文档分析器、默认 PoC `SimulatedAdapter` 均不访问外部网络或付费服务；测试/演练用 `offline_guard` 验证未授权外调尝试为 0。
- 数据出域由画像 `security` 四个字段分别表示：`raw_documents_egress_allowed`、`retrieval_chunks_egress_allowed`、`user_query_egress_allowed`、`model_output_egress_allowed`（三态）。四者都需按企业真实决定填写；**`unknown` 永不视为允许**。
  - 公共模型 API 需要相应数据出域允许；当数据出域为 `unknown` 时，即使策略给出方案前提，公共 API 也不会被视为"已允许"，必须保留待确认项（`required_confirmations`/`missing_information`），确认码如 `unknown_data_boundary_public_api_confirmation`、`unknown_data_boundary_confirmation` 等随推荐返回；由企业人工确认后再提交新输入版本，旧推荐保留但 `stale`。
  - 数据出域明确不允许（`false`/`not_allowed`）而选择公共模型 API 属于硬冲突：画像可保存为 `blocked` 追溯快照，但 `POST /api/v1/recommendations` 返回 `409 company_profile_blocked` 且不落库，不能生成推荐/报告；修复后必须用新 `trace_id` 重新提交。
  - 区域限制不会覆盖"禁止出域"；本地处理确认（`sample.local_processing_acknowledged`）不等于允许外部模型/外部分析；`sample.external_analysis_authorized=true` 时必须填写非敏感的 `external_analysis_authorization_details`（该字段为 true 时必填，否则必为 null），不得填写密钥或伪造授权编号。
- 外部 OCR、外部监控/审计组件目前**不在系统架构中**：文档分析不做 OCR，系统无外部监控/审计外发组件，日志只写本机 stderr；相关候选 `NA-002`/`NA-003` 保持 `pending_user_confirmation`，不要理解为"已支持外部 OCR/监控"。

### 5.2 外部服务授权记录（若企业批准）

当前版本**没有**可启用的外部真实服务调用路径：PoC `ExternalRealAdapter` 默认禁用，即使构造授权也需 CLI 不进行 transport 注入，最终 `adapter_not_configured` 失败关闭且不创建 run；真实外部探针未接入（`NA-005` 待确认）。因此试点期间的所有真实外部分析/PoC 探针均不应尝试启用。若后续版本获得批准并接入，企业应至少记录：

- 授权人（企业有权批准角色）、授权引用编号/文件、批准日期与有效期；
- 外部服务名称、端点/区域、数据处理目的、可出域字段（逐项对应四个出域字段）、不得出域内容（如原始文档/密钥/个人信息）；
- 安全评估与合同/数据处理协议依据；撤销方式与审计方式；
- 授权变更后，更新画像为新输入版本并重新提交（形成新快照/推荐/报告，旧记录保留 `stale`）。

导入外部实测结果（`python -m app.cli.benchmark import`）是**离线**读取文件并校验，不会把数据发送出去；但其文件应来自已获授权的外部实测环境。`external_measured` 运行的答案正文不会落库/输出；敏感材料、模拟冒充真实（`simulated_marked_as_real`）、重复键/NaN/超限、身份/版本不一致会被拒绝。不要为"让校准通过"而伪造 `external_real`、通过状态或授权记录。

---

## 6. PoC 模拟、导入与校准

PoC 用于把"估算"与"可追溯实测"分开：默认只运行本地确定性模拟探针验证链路；真实 PoC 需企业授权并在外部环境执行后离线导入；只有满足合格条件的真实实测才可校准新推荐/新报告。

### 6.1 本地库与协议

API 与页面只读加载本地文档库（仓库默认不预置文档，需自行放入或由脚本生成）：

- `benchmarks/protocols/<document_id>.json`（协议：候选/环境/参数/负载/时延/指标/评分方法/阈值/统计）
- `benchmarks/eval_sets/<document_id>.json`（评测集：题目、参考答案/关键点、期望文档/片段、人工复核状态、权限隔离/实时业务标记）
- `benchmarks/mappings/<document_id>.json`（指标到估算的映射与必要条件）

`document_id` 需匹配 `[A-Za-z0-9][A-Za-z0-9_.-]{0,127}`。`docs/demo_stage7.md` 与 `docs/stage7-cli.md` 给出可复现的构造与运行示例。

### 6.2 模拟运行（零风险但不可校准）

```powershell
python -m app.cli.benchmark validate-protocol --protocol protocol.json
python -m app.cli.benchmark validate-eval-set --eval-set eval_set.json --protocol protocol.json
python -m app.cli.benchmark run --protocol protocol.json --eval-set eval_set.json --db-path poc.sqlite --run-id run-sim-1
python -m app.cli.benchmark query-run --run-id run-sim-1 --db-path poc.sqlite
```

- `run` 默认只走 `SimulatedAdapter`：零网络、零付费；安全默认 `max_requests ≤ 25`、并发 `≤ 2`、时长 `≤ 60s`；超过需 `--allow-high-load` 且必须同时给 `--max-cost`；硬上限 200 请求/8 并发/600s。受限/失败会如实标为 `partial`/`failed` 并记录 `limit_reasons`，不会伪装成功。
- 模拟运行全部标记 `simulated`，**永不参与正式校准与正式报告**；用它校准会得到 `needs_new_test`（退出码 1），原估算不变（不归零）。这验证的是"模拟不能冒充真实"的边界，不是 PoC 失败。

### 6.3 真实实测导入与合格校准（仅限已授权外部实测）

先获得企业授权并在外部环境完成真实测量，再由离线文件导入：

```powershell
python -m app.cli.benchmark import --protocol protocol.json --eval-set eval_set.json `
  --document external_results.json --db-path poc.sqlite --run-id run-real-1 --price-snapshot price.json
python -m app.cli.benchmark compare --run-id-a run-sim-1 --run-id-b run-real-1 --db-path poc.sqlite
python -m app.cli.benchmark calibrate --mapping mapping.json --protocol protocol.json --run-id run-real-1 `
  --baseline-report-id <baseline_report_id> --baseline-estimates <estimates.json> --db-path poc.sqlite
```

- 导入要求文档自身声明 `origin=external_real`（`external_measured`）并通过严格校验；`simulated_marked_as_real`、敏感材料、身份/版本不一致、重复键/NaN/超限等被拒绝；完全不联网。
- `compare` 校验协议/评测集/候选（模型/组件/配置）/硬件与环境/负载条件一致；不同条件不可直接比较（返回结构化原因）。
- `calibrate` 仅接受：`origin=external_real`、`verdict=pass`、状态 `complete`、非 `simulated`/`partial`/`invalid`/`unknown`，原始观测与聚合摘要（sha256）、协议/评测集/价格快照可追溯一致，映射的候选/环境/硬件/模型/精度/上下文/并发条件、`required_conditions`、指标定义/单位/币种与当前估算匹配，且未被更新合格运行取代（stale 拒绝）。
- 通过时：写入只追加校准版本，生成**新**推荐/新报告并复算（score evidence 带 `run:`/`trace:`/`calibration:` 来源），旧画像/旧推荐/旧报告 ID、digest 与字节不变；报告/推荐带 `provenance`，可追溯 `run_ids`、`benchmark_trace_ids`、`calibration_version_id`、`baseline_report_id`、`metric_changes`、`ranking_impact`。
- 拒绝时：返回 `status=needs_new_test` 与结构化原因；**保留原估算、不归零、不生成新报告/推荐**；只替换映射显式字段，不发明新字段。校准结果只是按条件替换显式映射字段并重新走资源/负载校验、成本、评分、三档推荐、报告与复算，不代表对真实生产性能的认证。

---

## 7. 如何理解估算、实测、置信度与"无合适方案"

### 7.1 数字和标签

| 标签/字段 | 含义与读法 |
|---|---|
| `source=estimate`（或阶段 3 无价格时 `unknown`） | 由版本化公式、系数/假设与输入区间推导的规划估算，不是实测；只有上下限区间，不给"伪精确单值" |
| `source=extrapolated` / 文档画像 | 样本实测统计外推到全量的估算；带 `analysis_id`/`trace_id`、`coverage_ratio`、置信度；样本偏差/失败率高会放大区间、降低置信度 |
| `measured` / `source=document_sample` | 本地样本的实际统计（如解析出的字符/页数/分块/token 试验）；失败/加密/损坏/扫描无文本记 `unknown`/单独计数，不按 0 |
| `poc_measured` / `provenance` | 外部真实实测导入并满足条件后经校准进入的指标；带 `run_id`/`benchmark_trace_ids`/`calibration_version_id`；只有校准报告/推荐带 provenance；模拟与合成夹具不算 |
| `unknown` / `null` | 信息不足、缺价格/汇率/数量/证据或无法判断。**不是 0，不是免费，不是允许，也不是满足预算**；页面/报告显示"未估算/部分可计算/未知"并列出缺失项 |
| `confidence` | `low`/`medium`/`high` 等定性置信度（受样本代表性、覆盖率、失败率、输入不确定性影响），**不是**校准后的概率或性能保证 |
| `weighted_score=null` | 任一维度 `unknown`（如 `latency` 无目录证据）时不计算加权和；`贡献=unknown`，不按 0 参与排序；仅四维均已知时给出数值并展示贡献与相邻名次 margin |
| `test_only=true` | 使用测试价格/目录夹具，仅用于测试/演示，不是真实报价；禁止正式决策 |
| `stale` | 该快照/推荐/报告对应的输入已被更新版本取代或草稿已修改；旧结果可读取用于追溯，但不得冒充最新；报告下载默认 409，显式 `allow_stale=true` 才放行并标明 |

### 7.2 成本、预算与资源

- 正式价格目录为空时，成本估算 `status=unknown`，一次性/月度金额上下限为 `null`，**没有 `total` 字段**；资源需求同样可能保持 `unknown`。没有金额不是 0 元。
- 预算判定：硬上限仅在"成本上限 ≤ 预算下界"时 `within/satisfied=True`；成本下界 > 预算上限为 `exceeds`；区间跨预算为 `crosses`；成本或预算未知为 `cost_unknown`/`budget_unknown`；`crosses`/`cost_unknown`/`budget_unknown` 均**不算满足**且有超支风险。软上限仅提示超支风险、不排除候选。`budget_is_hard_cap=unknown` 时不做满足判定并保留待确认。
- 主链路目前不提供"每月成功任务量"，`unit_task=null`（未估算）；`unit_request` 缺少月请求量时为 `unknown`；两者都不按 0。
- 本地采购/既有资源机会成本/云 API/混合方案的分项、币种与汇率、不计入类别都在成本快照/报告中标明；不要跨币种直接比较或自行补汇率。

### 7.3 三档方案与"无合适方案"

- `recommended`：三档（经济/均衡/高质量）全部生成；`partial`：生成 1–2 档，其余档位给 `not_generated_reason` 与 `unlock_conditions`，不编造方案；`no_suitable_solution`：0 档，`no_solution` 列出原因（含 `rule_id`+`rule_version`）、未满足条件、解锁条件与缺失信息；`blocked_by_hard_conflict`：0 档，但 API 不会为 `blocked` 画像生成推荐（`409 company_profile_blocked`）。
- 三档方案来自同一输入/规则/目录/公式快照，不复制换名、不放松硬约束；软偏好排序不会把硬约束不可行的候选"投"成可行；同分按稳定 `template_id` 排序；价格/评分未知时可能回退阶段 3 的固定偏好与填充顺序（保守、可追溯）。
- 读到 `no_suitable_solution` 时：查看 `no_solution` 的原因/规则 id、`excluded_options`、`missing_information` 与 `required_confirmations`。常见原因：正式目录无价格/硬件导致成本未知而无法满足硬预算；数据边界未知或禁止导致的公共 API 排除；部署/设备路径未知；硬约束冲突；预算/偏好矛盾。**合法处理方式**是补充经确认的输入、经批准的正式目录数据或调整企业约束后重新提交（生成新快照/推荐/报告）；**不能**为了出方案而改测试价格、把 `unknown` 当允许、绕过 blocked 或放宽断言/规则。
- `blocked` 与 `unknown` 不同：`blocked` 是已确认的硬冲突（不能进入推荐）；`unknown` 是未确认（保留待确认、可能保守排除）。`stale` 是版本过期，不是无方案。

### 7.4 报告的阅读

报告 13 节按固定顺序组织；请重点看：推导参数与假设、不推荐方案及原因、缺失信息与输入三态清单、成本口径与价格快照、估算/实测标识与复算方式、无合适方案时的结论与解除条件，以及 PoC 步骤（仅是建议，不执行 PoC、不含 PoC 实测）。HTML 报告全转义、无脚本/外链；报告自身的声明（不构成合规认证/报价承诺/上线保证）是系统边界说明，不能替代企业法务/安全对具体业务的判断。

---

## 8. 人工确认与签认（不得伪造）

### 8.1 必须由人工确认的事项（当前均 `pending`）

| 矩阵 ID | 事项 | 所需人工角色 | 需要提供的证据/记录 |
|---|---|---|---|
| `ACC-INPUT-007` | 试点企业输入口径与样本代表性 | 试点企业业务/数据负责人 | 确认单量/规模/区间、样本来源与代表性、是否脱敏、可用于试点的授权范围；记录日期与依据 |
| `ACC-COMP-001` | 合规表述不越界与适用性 | 企业安全/法务负责人 | 确认系统未宣称合规/认证/数据一定安全/性能满足生产/推荐即采购；核对报告与对外材料的合规表述 |
| `ACC-COMP-002` | 人工确认清单逐项签认 | 试点企业业务/数据负责人、安全/法务负责人、试点用户 | 企业输入与数据边界、样本授权、预算/偏好、外部服务授权（如有）、报告适用性逐项确认；真实姓名/角色/日期/意见 |
| `ACC-COMP-003` | 真实试点验证、专家修改与用户反馈收束 | 试点企业用户/领域专家；产品负责人整理 | 真实（或经批准的）试点记录、专家修改意见、用户反馈、问题清单与下一轮迭代输入 |

- 以上四项与验收矩阵中初始 `pending` 的其他条目，必须由**有权限的人工角色**依据真实证据填写；系统/AI 不代签、不预填通过、不伪造签名/批准记录。阶段 8 的离线测试与内部演练只能支撑"系统验证事实"部分，不能替代企业确认。
- 人工确认清单文件：[`docs/human-acceptance-checklist.md`](human-acceptance-checklist.md)（已交付，当前未签认；按其中字段填写，并以验收矩阵中的状态与证据为准）。签认时应写清"基于哪一版输入/报告/证据、确认范围与保留意见"；有保留意见或未确认项不得写成"通过"。
- 合规、认证、数据安全、生产性能、采购决策等结论只能由企业相应角色在授权范围内作出；本工具不提供这些结论。

### 8.2 6 项 `not_applicable` 候选（保持待用户确认）

以下候选在验收矩阵中均标为 `pending_user_confirmation`、`user_confirmed=false`；**未经用户明确确认，不得改为 `not_applicable`**：

| 候选 | 内容 | 当前理由/事实 |
|---|---|---|
| `NA-001` | 可选大模型解释器（超时/不可用降级、解释文本生成） | 当前未实现 LLM 解释器；核心流程不调用任何 LLM；只验证"无隐藏 LLM/网络调用" |
| `NA-002` | 外部 OCR 服务授权边界与调用路径 | 架构中无外部 OCR 组件；分析器不做 OCR，扫描型 PDF/图片文字指标为 `unknown` |
| `NA-003` | 外部监控/审计服务外发组件 | 架构中无外发监控/审计组件；日志只写本机 stderr，模型输出出域保留在输入边界中 |
| `NA-004` | 生产权限系统实时同步、在线持续评估平台、自治 Agent、跨系统自动写操作 | 明确不在首版范围；只验证系统未实现/未越过这些边界 |
| `NA-005` | 接入真实外部服务的 PoC 真实探针（ExternalRealAdapter 实测） | 阶段 8 默认零外调，真实外部探针未接入；`ExternalRealAdapter` 默认禁用且 CLI 不注入 transport，属 fail-closed 等价验证 |
| `NA-006` | 真实 GPU / 生产负载压测与精确延迟、成本实测 | 未实施真实压测/GPU 实测；PoC 以本地模拟协议与外部导入验证链路，不承诺生产性能 |

如用户确认某项可标为 `not_applicable`，请在记录中写明确认人、理由与范围；在此之前所有相关验证仍按"未实现/未接入"如实描述。

### 8.3 当前 blocked 项（不得当作已完成）

- **真实企业试点**：缺企业参与人员、真实脱敏数据与许可，未开展；内部 5 条脱敏演练（`docs/evidence/e2e-drills.md`）不是企业验收。
- **真实外部 LLM/OCR/监控对接**：未做；系统默认零外调且无对应组件/授权。
- **RC-BLOCK-01**：从零 `pip install -r requirements-dev.txt` 未执行（离线无 wheel）；已用 site-packages 重定位等价比对，待用户批准一次性 PyPI 访问或离线 wheelhouse 后补做。
- **RC-BLOCK-02**：带哈希的完整传递依赖锁/wheelhouse 未生成，当前仅有直接依赖固定 + 19 包无哈希 freeze 快照，待批准后补做。
- 矩阵初始基线 61 项在 t8 回填前均为 `pending`；人工项与 NA 候选不得由执行者擅自改状态；独立复核：t10、t16 两轮 `verdict=needs_revision` → t15/t17/t18/t19 修复 → t20 第三轮 `verdict=pass`（IR-05、IR-06 关闭；证据 `docs/evidence/independent-review.md`）；t14 已收口（`ACC-OPS-005` passed、`DOC-BLOCK-01` 关闭）。矩阵最终 61 项 = 55 passed / 5 pending / 1 blocked（仅 `ACC-OPS-002`/`RC-BLOCK-01/02`）/ 0 failed / 0 not_applicable；4 项人工确认与 6 项 NA 候选仍待确认。验收报告以真实结论为准。

---

## 9. 反馈收集与下一轮迭代

试点过程中请按统一格式记录问题，便于进入 [`docs/next-iteration-backlog.md`](next-iteration-backlog.md)：

- 标识：`draft_id`/`trace_id`、`report_id`、`analysis_id`、PoC `run_id`/`calibration_version_id`；不要附敏感原文/路径/密钥。
- 类别：输入口径/样本代表性/界面体验/报告可读性/解释与置信度/规则与目录数据/性能与容量/异常与恢复/安全与权限/文档。
- 事实：复现步骤、期望与实际、证据文件/测试名/日志 `trace_id`、是否阻断业务、建议优先级与负责人角色。
- 来自真实试点的反馈需注明来源与授权；内部演练发现与真实反馈分开标注，不混为"企业已验证"。

阶段 8 的内部验证已建立：安全/隐私/注入/文件/API 用例（83）、可靠性/故障注入（含 REL-01/02/03 与 9 项 fail-closed 回归）、5 条端到端脱敏演练、37 项发布候选可复现性检查、验收矩阵校验脚本。已知残余风险（如向导失败清理的 best-effort、展示文案兜底、无真实浏览器 DOM/CSP 执行验证、非向导 API 无全局 413、真实 ENOSPC 未复现、无认证/限流、报告 `created_at` 影响原始摘要等）以证据文档与矩阵备注为准，纳入下一轮跟进。

---

## 10. 常见问题（试点向）

- **为什么示例画像/默认目录经常得到"无合适方案"？** 正式价格与硬件目录为空 → 成本/资源未知 → 三档无法生成；或数据边界未知/禁止 → 公共 API 被排除。这是设计的保守行为，不是系统错误。详见 §7.3 与 `release-candidate.md` §5、§6。
- **`unknown` 能不能点"允许"就变成方案？** 不可以由系统替你决定；必须由企业对应角色确认数据边界/授权并作为新输入重新提交，保留确认记录；`unknown` 在确认前不会被当允许，硬冲突也不能靠重排偏好/改预算绕过。
- **扫描版 PDF 为什么文字指标是未知/没有 OCR？** 本版本不执行 OCR；扫描件/图片被识别为 `scanned`/`image_based`，文字指标 `unknown`，不会伪造文本量；如企业需要 OCR，应作为后续授权能力单独评估（当前无外部 OCR 组件，`NA-002` 待确认）。
- **分析器会读我的整个目录/修改文件/上网吗？** 只读扫描指定目录/文件（忽略链接、拒绝越界），不联网、不写回源文件、输出不含正文/文件名/路径；输出在扫描目录外。仍需先做 §3.3 脱敏与授权。
- **为什么分析结果/报告与上次不一样？** 输入、分析版本、规则/目录/公式或草稿 `revision` 变化会生成新快照/推荐/报告并让旧结果 `stale`；用报告/推荐的 `trace_id`/版本摘要对照。固定快照复算用 §4.5；报告 `created_at` 为墙钟时间，跨轮原始字节摘要可能不同，以规范化摘要 + 同 `report_id` + 复算 `matched` 判断。
- **模拟 PoC 为什么不能校准？** `simulated` 只用于链路验证，永不进入校准/正式报告；需要真实外部实测（`external_real` + `complete` + `pass` + 映射条件满足）且由企业授权、在外部环境执行后导入。当前真实外部探针尚未接入（`NA-005` 待确认）。
- **校准被拒会把我原来的估算清零吗？** 不会。拒绝返回 `needs_new_test` 及原因，保留原估算与旧报告/推荐，不归零、不生成新报告。
- **报告下载 409 `report_stale` 怎么办？** 这是防冒充最新；基于新输入重新生成，或确需归档旧版时显式 `allow_stale=true` 并在记录中标明 stale。
- **我该找谁签字/谁确认合规？** 见 §8.1 角色表：企业业务/数据负责人、安全/法务负责人、试点用户/领域专家。系统不代替任何签字；当前 4 项人工确认与 6 项 NA 候选均待确认，真实企业试点 blocked。
- **更多技术故障**（端口、Python 路径、数据库位置、复算退出码、`500 internal_error`、验收矩阵校验、发布验证脚本）：见 [部署与运维说明 §9](deployment-operations.md) 与 [README](../README.md)。
