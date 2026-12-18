# 阶段 8 发布候选说明（Release Candidate）

- 候选标识：**RAG_Planner 0.1.0（试点首版发布候选）**
- 状态：**离线验证通过 —— 条件放行**（见 §7；2 项联网门禁待批准，未伪造人工确认）
- 验证日期：2026-12-16（README 冻结后于当日 16:04 刷新运行记录；见 §5 与证据 §11）
- 验证方式：离线、脱敏、可复现；未访问外部网络/外部服务，未使用真实企业数据
- 配套文档：
  - 证据：[docs/evidence/release-candidate.md](evidence/release-candidate.md)
  - 机读运行记录：[docs/evidence/release-candidate-run.json](evidence/release-candidate-run.json)
  - 实测依赖清单：[docs/evidence/release-candidate-requirements.lock.txt](evidence/release-candidate-requirements.lock.txt)
  - 验证脚本：[scripts/verify_release_candidate.py](../scripts/verify_release_candidate.py)
  - 验收矩阵：[docs/acceptance-matrix.yaml](acceptance-matrix.yaml)
  - 安全/可靠性证据：[privacy-boundary.md](evidence/privacy-boundary.md)、[injection-file-api.md](evidence/injection-file-api.md)、[reliability.md](evidence/reliability.md)、[e2e-drills.md](evidence/e2e-drills.md)

> 本文件说明"发布候选是什么、怎么装、怎么初始化、怎么回滚、验证到什么程度"。它不代替产品/业务方的人工验收签字；阶段 8 的正式验收结论由验收矩阵与验收结论文档给出。

## 1. 版本与冻结清单

| 组件 | 版本 | 来源 / 说明 |
|---|---|---|
| 应用版本 | `0.1.0` | `app/core/config.py:30`（`APP_VERSION`）、`pyproject.toml` |
| 契约 / 报告输出 Schema | `1.0.0` | `app/schemas/common.py:93`（`CONTRACT_VERSION`）；`contracts/*.json` |
| 数据库 Schema | `1.0.0` | `app/core/config.py:31`（`DB_SCHEMA_VERSION`）；`app/db/init_db.py` |
| 规则目录（constraints/policies/recommendations） | `schema_version 1.0.0` / `catalog_version 1.0.0` | `rules/*.yaml` |
| 架构模板（4 个：private_single_node / lightweight_api / hybrid / distributed） | `schema 1.0.0` / `version 1.0.0` | `architectures/*.yaml` |
| 目录（hardware/models/pricing） | `schema 1.0.0` / `catalog 1.0.0` | `catalogs/*.yaml`；正式条目为空（`items: []`） |
| 目录快照 | `catalog-snapshot-initial` | `content_digest sha256:d9288421fe4a10674e548f8b358545a83e9d084db3dbf2afd95a450665f47eaa`；`file_sha256 f851bc7f7f36a57724b4eb11e5dfde1e490ce7b8e2400e7fc87700af093c9f40` |
| 估算 / 评分公式 | 公式注册表 `1.0.0`、成本快照 `1.0.0`、工作负载公式 `1.0.0`、文档分析公式 `1.1.0`；评分 `1.0.0`、权重方案 `1.0.0` | `app/schemas/scoring.py:54-58`、`app/services/workload_profiling.py:192` |
| 报告导出 / 复算协议 | `1.0.0` / `1.0.0` | `app/schemas/report_export.py:65-67` |
| 基准（benchmark）版本组 | schema / protocol / eval-set / run / calibration 均 `1.0.0` | `app/schemas/benchmark.py:151-155` |
| 溯源 / 审计追踪 | provenance `1.0.0`、trace `1.0.0` | `app/schemas/` |
| 依赖锁定 | 直接依赖见 `requirements.txt` + `requirements-dev.txt`（精确版本）；实测传递依赖见证据目录 lock 文件 | 无哈希、无完整传递锁文件（RC-BLOCK-02） |
| 运行环境 | Windows 11（10.0.22631）、CPython 3.12.1 | 验证环境；未声明其他系统服务/中间件 |
| 源码状态 | git HEAD `521e548d53f7534feff1dd6735c9807420f2b3b2`；工作树含阶段 1–8 增量（未提交）；`release_input_digest sha256:53ce0fdb96689f65e1135f872c94eb5dfb3efae8a7b72d25d945dd27cec8a8b0` | 摘要覆盖 app/architectures/catalogs/cases/contracts/examples/rules/scripts/tests/tools 与 .gitignore/README/pyproject/requirements*；任何一处变更都会改变摘要，须重跑验证脚本刷新。该摘要为 `README.md` 定稿冻结（t17，sha256 `e76b11d6…`）后重跑所得；此前 t13 记录 `sha256:5b7e259f…`、t6 首轮记录 `sha256:48abe4a7…` 均为历史（见证据 §11） |

说明：`release_input_digest` 包含验证脚本自身；候选冻结后若修改脚本或任何被测目录，本候选的摘要即失效，应重新执行 §9 的命令生成新的运行记录。

阶段 8 相对阶段 7 的产品/CLI 代码增量（安全与可靠性加固，均有独立证据文档，不改变对外契约/口径）：

- `tools/document_analyzer/office_parser.py:112` 拒绝 UTF-16/32 编码的 DTD 绕过（见 `docs/evidence/injection-file-api.md`）
- `app/services/report_store.py` 收窄报告存储层静默异常回退、移除报告新鲜度/过期判定的 `except Exception` 降级（见 `docs/evidence/reliability.md` 第 11、12 节）
- `app/cli/recompute.py` 在数据库不可用/损坏时返回显式 `storage_error`/`io_error`、退出码 2、stdout 为空（见 `docs/evidence/reliability.md`）

## 2. 依赖与环境

- 直接依赖精确固定（`requirements.txt`）：fastapi 0.115.6、uvicorn 0.34.0、pydantic 2.10.4、PyYAML 6.0.2、jsonschema 4.23.0、Jinja2 3.1.4；开发/测试（`requirements-dev.txt`）：pytest 8.3.4、httpx 0.28.1。验证时 8 个直接固定版本与已安装版本全部一致。
- 传递依赖没有提交进仓库的哈希锁文件；本次把实测 `.venv` 的完整 `pip freeze` 记录到 `docs/evidence/release-candidate-requirements.lock.txt` 作为**实测快照**（19 个传递包，无哈希）。
- 离线条件下已完成的"新环境"验证（见证据 §2）：
  1. 从仓库文件（干净副本，不含 `.venv`、`data/` 内容、`.git`、缓存）新建**全新虚拟环境**；
  2. 因无外网且本机无对应 wheel，未执行 `pip install -r requirements-dev.txt`，改为把已安装的 60 个 site-packages 条目离线重定位进新 venv；
  3. 新 venv：`pip check` 干净（`No broken requirements found.`）、8 个包可导入且版本正确、`pip freeze` 与实测 `.venv` 完全一致；
  4. 在该新 venv + 干净副本中跑完全部验证（见 §5）。
- 未发现隐藏环境依赖：产品代码只读取已声明的 3 个环境变量（`RAG_PLANNER_DB_PATH`、`RAG_PLANNER_ENV`、`RAG_PLANNER_LOG_LEVEL`），不读取 `PYTHONPATH`、代理、`PIP_*`、`VIRTUAL_ENV` 等；无网络客户端库导入；不依赖未声明的系统服务、缓存或开发者机器上的文件。验证时已剥离这些变量（仅保留操作系统运行必需的用户目录/临时目录/路径项，见证据 §2）。

### 待批准项（联网，未执行）

| 编号 | 事项 | 状态 | 说明 |
|---|---|---|---|
| RC-BLOCK-01 | 从零 `pip install -r requirements-dev.txt`（需访问包索引） | **blocked**（离线策略） | 本机无 8 个固定版本的 wheel，pip HTTP 缓存只有 46 个无关 wheel；已用"site-packages 离线重定位到新 venv"作为等价替代。需用户/captain 批准一次性 PyPI 访问或提供离线 wheelhouse |
| RC-BLOCK-02 | 提交带哈希的完整传递依赖锁文件 / wheelhouse | **blocked**（离线策略） | 生成与校验哈希锁需包索引访问；当前仅直接依赖固定 + 实测 freeze 快照 |

批准前的影响评估（按要求列出）：

- **数据边界**：联网仅用于访问公共包索引下载 8 个直接依赖及 19 个传递依赖的公开 wheel/元数据；不发送任何企业数据、用户数据或仓库内容；出站目的地为 PyPI / files.pythonhosted.org（或经批准的离线 wheelhouse 来源）。
- **影响**：生成带哈希的锁文件并验证"从零安装"路径，补齐发布可复现性门禁；不改变产品代码与运行行为，离线运行验证已通过，故该阻塞不影响当前离线试点的运行结论。
- **费用**：无付费 API；仅带宽与数分钟机器时间，无直接货币成本。
- **回滚**：仅新增 `requirements.lock` / wheelhouse 目录与证据章节；失败时删除新增文件即可，不触碰产品代码与数据库；如需回退运行环境，恢复原 `.venv` 与 `release_input_digest` 对应的源码状态。

## 3. 数据库初始化与迁移

- 默认数据库路径：项目根目录相对 `data/rag_planner.sqlite3`（`RAG_PLANNER_DB_PATH` 可覆盖，支持 `~` 展开与相对根目录解析）。`data/` 下仅保留 `.gitkeep` 与运行时的 SQLite 文件；数据库文件、日志均被 `.gitignore` 忽略，不进入交付包。
- 初始化命令（在项目根目录、激活 venv 后）：

  ```
  python -m app.db.init_db
  ```

  - 输出解析后的数据库绝对路径（stdout 即路径）；不存在时创建 `data/` 目录与数据库文件。
  - 幂等：全部表使用 `CREATE TABLE IF NOT EXISTS`，不删表、不丢数据；重复执行 schema 摘要与行数不变（实测两次 `schema_digest sha256:2332f977d7d4f495316d3544cb8c55749319064a6fda2f871aa37f2b65ee946a`，12 张表均 0 行：`benchmark_invalid_samples`、`benchmark_observations`、`benchmark_run_aggregates`、`benchmark_run_events`、`benchmark_runs`、`company_profiles`、`document_analysis_records`、`recommendations`、`report_snapshots`、`reports`、`wizard_drafts`、`wizard_snapshots`）。
  - 不清空已有数据；不会写入示例数据。
- 迁移说明：
  - 本候选为数据库 Schema `1.0.0` 初始版，**阶段 8 未变更数据库 Schema**，阶段 7 的数据库可直接复用，无需迁移步骤。
  - 目前没有版本化迁移框架。既有开发库升级到本候选：停止服务 → 备份数据库文件 → 执行 `python -m app.db.init_db`（补齐缺失表，幂等，不删除列/表）。
  - 若未来 Schema 版本不兼容：不做破坏性自动迁移；按"备份 → 新建数据库 → 导出/导入必要数据"处理，并在下一轮迭代补充显式迁移工具。
- 备份/重置/回滚：
  - 备份：停止服务后复制 `data/rag_planner.sqlite3`（SQLite 单文件）。
  - 重置：停止服务 → 备份或改名数据库文件 → 重新执行 `python -m app.db.init_db`；或通过 `RAG_PLANNER_DB_PATH` 指向新的数据库路径。
  - 恢复：停止服务 → 用备份文件覆盖回原路径 → 启动服务。
- 污染检查（实测）：干净副本中初始化 → 跑全量测试与两个演示脚本 → 跑两轮端到端 API 流程 → 默认 `data/rag_planner.sqlite3` 12 张表仍全为 0 行；`data/` 内无多余文件、无游离 sqlite/日志文件；测试与演示只使用临时数据库。
- 注意：本机工作区 `data/rag_planner.sqlite3` 是既有开发库（含开发数据，已被 `.gitignore` 忽略），不属于发布候选内容，本次验证未修改/删除它；验证仅在临时干净副本中进行。

## 4. 服务启动与运行边界

- 启动命令（README）：激活 venv 后在项目根目录执行

  ```
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
  ```

  - 默认仅监听 `127.0.0.1:8000`（本机回环）；产品代码与脚本中无 `0.0.0.0`/通配地址绑定引用，监听地址只来自显式 CLI 参数（uvicorn）；uvicorn 负责启动，应用本身不内嵌绑定。
  - 业务 API 访问日志默认关闭（`--no-access-log` 等价于 `RAG_PLANNER_ENV`/访问日志配置）；如开启请求日志，仅记录 HTTP 方法、URL path、状态码、耗时、trace id 等元数据，不含请求体、项目名称、Authorization 值（实测服务日志 21 行，不含项目名、profile trace id、Authorization；见 `docs/evidence/privacy-boundary.md`）。
  - API 文档页关闭（`/docs` 返回统一 JSON 404）；`/wizard` 静态向导页正常提供（实测 200 text/html）。
  - 无隐藏启动依赖：不需要 Redis/消息队列/外部模型服务/外部数据库；无后台任务进程；无未声明的系统服务。
- 目录与产物行为：

  | 目录/位置 | 内容 | 行为 |
  |---|---|---|
  | `data/` | `rag_planner.sqlite3`（运行时生成）、`.gitkeep` | 默认数据库位置（`RAG_PLANNER_DB_PATH` 可覆盖）；被 `.gitignore` 忽略；初始化幂等 |
  | 报告导出（JSON/HTML/清单） | 通过 HTTP 响应返回（`Content-Disposition: attachment` / `application/json`），**不落盘**到项目目录 | 由调用方保存；应用只在内存生成 |
  | 日志 | 标准输出/错误（stdlib `StreamHandler` 到 stderr），无 `FileHandler` | 不写日志文件到项目目录（实测无游离日志） |
  | `docs/demo_stage6.py`、`demo_stage7.py` | 演示输出写入操作系统临时目录，不写项目 `data/` | 实测后默认数据库仍 0 行 |
  | 目录快照导出 | 仅在显式调用导出功能时写入指定目标路径（`app/services/catalog_loader.py:433-434`） | 本次验证流程未触发写项目目录 |

- 示例数据不污染正式库：示例请求仅通过 API 写入临时验证库（每轮 1 个公司画像、1 条推荐、1 份报告、6 个报告快照，其余表 0 行）；测试/演示/验证脚本均使用临时 DB，不触碰默认库；仓库内无预置数据文件。

## 5. 验证结果摘要（本次离线验证）

完整结果见 [docs/evidence/release-candidate.md](evidence/release-candidate.md) 与机读文件 [release-candidate-run.json](evidence/release-candidate-run.json)。

本次运行记录在 `README.md` 定稿冻结（t17 移除易变内嵌摘要/耗时/计数；README 的 sha256 为 `e76b11d63ebea348da8dc6e80f84a609f7b36c56e007983fc526f8f68a9959e7`）后重新生成：`generated_at 2026-12-16T08:03:51Z`，候选总摘要 `sha256:53ce0fdb96689f65e1135f872c94eb5dfb3efae8a7b72d25d945dd27cec8a8b0`，干净副本 279 个文件，全部 37 项检查通过（`offline: true`、`temp_workspace_cleaned: true`）。与上一轮（t13：`sha256:5b7e259f…`、278 个文件、pytest 183.33s）及 t6 首轮相比：摘要因 README 属于 `DIGEST_FILES` 且被定稿修改而变化；干净副本文件数因 `docs/evidence/independent-review.md` 新增而 +1（`docs/` 参与复制但不参与候选摘要）；除 `docs/` 外的目录树摘要（app/architectures/catalogs/cases/contracts/examples/rules/scripts/tests/tools）均与 t13 相同。推荐/报告标识与规范化正文摘要不变，关键验证结果一致（详见证据 §11）。本次刷新是针对复核记录 [docs/evidence/independent-review.md](evidence/independent-review.md) 中 IR-05（README 修订导致发布摘要失配）的修复第二步；是否关闭以独立复核结论为准，本文不自行宣告 IR-05 已关闭。

| 项目 | 结果 |
|---|---|
| 干净副本 + 全新 venv + 剥离环境变量 | 37/37 项检查通过（`verdict: pass`） |
| 全量 pytest（干净副本、新 venv、剥离环境） | **2118 passed, 1 warning in 167.66s**（1 个第三方 starlette/anyio DeprecationWarning；0 failed；上轮 183.33s 为历史记录） |
| 契约检查 `scripts/export_contracts.py --check` | 退出码 0（0.76s；运行态模型/接口与 `contracts/` 一致） |
| 演示 `demo_stage6.py` / `demo_stage7.py` | 退出码均 0（6.31s / 2.40s） |
| 数据库初始化（两次） | 输出默认绝对路径；schema 摘要一致；12 表全 0 行；幂等 |
| 端到端最小流程（两轮独立进程/独立新库） | 建画像 201 → 推荐 → 报告（JSON+HTML+清单）→ 固定 CLI 复算 `status: matched` |
| 关键结果可复现 | 两轮：推荐 id/正文/追溯摘要相同；报告 id 相同；除 `created_at` 外的报告正文规范化摘要相同；JSON/HTML 导出一致（HTML 仅时间戳差异） |
| 复算 | 两轮均 `matched`，比较 3300 个字段，0 差异，忽略字段仅 `$.created_at`（报告生成时间戳，按契约钉定） |
| 数据隔离 | 全流程后默认库仍全零；`data/` 仅 `.gitkeep` + 空库；无游离 sqlite/日志；源目录摘要不变 |
| 静态审计 | 产品/脚本无网络客户端导入；无通配监听；仅读取 3 个已声明 `RAG_PLANNER_*` 变量；日志仅 stderr |

关键流程的可复现标识（两轮相同）：

- 推荐：`rec_79e2b0eafcd1de0c2e91475fceabe8ef`，`status: no_suitable_solution`，三个档位均 `not_generated`，正文摘要 `4e8c74b47e8e7711fb5fe0ffa4420ba846ac7568770073252c40713ee634cfc0`，追溯摘要 `0a325a13e149b55131023552d71f753d91b0072b3574031da94fbedde3cd4065`
- 报告：`report_3f0a94055026c56113540e8f030956aa`，`status: no_solution`，13 个章节，规范化正文摘要（去除 `created_at`）`a4ccecf23738f4e8bf75c14874054121ed1558aa88679e14caf6376f0bc89adb`
- 目录快照：`catalog-snapshot-initial`，`content_digest sha256:d9288421fe4a10674e548f8b358545a83e9d084db3dbf2afd95a450665f47eaa`

**关于示例流程的结论**：仓库内正式目录（hardware/models/pricing）为空，因此 README 示例画像经完整流程得到的是**保守结论** `no_suitable_solution` / `no_solution`（成本未知 → 不生成方案，而非报错）；报告闭环、导出、复算仍全部执行并通过。生成具体方案的路径（含三档方案、评分、报告闭环）由全量回归中的 `tests/cases`（10 案例 11 变体）与 `tests/drills`（仅测试目录夹具 `test_only`）覆盖并通过。试点若需要生成方案，必须由业务方加载经批准的正式目录数据；本候选不携带任何测试目录或示例目录到正式库。

## 6. 已知限制与未决项

1. **RC-BLOCK-01/02**：从零联网安装与哈希锁文件待批准（见 §2）。
2. **正式目录为空**：当前正式目录无硬件/模型/价格条目，真实流程给出 `no_suitable_solution`/`no_solution` 属预期；真实成本与方案生成需先导入经批准的正式目录。测试夹具（`test_only: true`）不得用于正式库。
3. **无认证/单用户本机定位**：API 无鉴权，按离线单用户本机（127.0.0.1）部署设计；不得暴露到公网或多人共享环境。
4. **SQLite 单文件**：无内置备份/并发写扩展；需按 §3 手工备份；适用单机单进程试点规模。
5. **报告 `created_at` 为墙钟时间**：报告摘要（report_digest）、原始 JSON/HTML 导出与清单按契约内含生成时间，因此"两次全新生成"的原始字节摘要不同；跨轮次一致性以"仅规范化 `created_at` 的正文摘要 + 相同 report_id + 固定复算 matched"判定。固定复算复用原报告 `created_at`，忽略字段仅 `$.created_at`，不掩盖其他差异。
6. **报告快照 `cost_snapshot_digest` 为 null**：按既有契约，无成本快照时字段为空；复算与报告校验仍完整执行。
7. **浏览器 DOM 未做真实浏览器验证**：界面验证为 HTTP 层（页面可达、HTML 转义、无脚本），无真实浏览器 DOM 断言（见注入/隐私证据）。
8. **报告存储层故障注入**：真实磁盘写满（ENOSPC）未复现，以 SQLite 写失败注入与不可打开数据库等价覆盖（见可靠性证据）。
9. **可选 LLM 解释器未实现**：当前实现无 llm/explainer 模块、无隐藏 LLM 调用（已由静态审计与零外调测试核验）；"是否将该功能验收标为不适用"是候选 **NA-001**，保持 `pending_user_confirmation` 待用户确认，**未**标记为 `not_applicable`，也未标为已实现（与验收矩阵 NA-001..NA-006 一致）。运行记录 `known_limitations` 中的 `not_applicable / pending confirmation` 字串是对候选 NA-001 待确认的简写（见证据 §11 对 OB-06 的说明），不代表已标记为 `not_applicable`。

## 7. 发布候选结论与门禁

- **离线发布门禁：通过（37/37 项检查）**。候选在干净副本 + 全新 venv + 剥离环境变量下，按 README 流程完成：初始化数据库、启动服务、全量测试、最小推荐、导出报告、固定复算；默认只监听 127.0.0.1；示例数据不污染正式库；数据/日志/输出目录行为清晰；相同输入/规则/目录/公式/协议快照下关键结果可复现。
- **发布判定：条件放行**，用于离线脱敏试点与首版验收准备；**两项联网可复现性门禁（RC-BLOCK-01/02）待用户/captain 批准**，批准后按 §9 补做"从零安装 + 哈希锁"验证并刷新证据。
- **不代签**：本结论不构成产品/业务/人工验收签字；验收结论以验收矩阵与人工签认为准。
- 批准后可执行的下一步：批准 PyPI 访问（或提供离线 wheelhouse）→ 生成带哈希锁文件 → 全新 venv `pip install -r requirements.lock` → 重跑 `scripts/verify_release_candidate.py` 并更新本文件与证据 → 业务方提供经批准的正式目录 → 试点验收。

## 8. 回滚方式

1. **停止服务**：结束 uvicorn 进程（`Ctrl+C` 或结束对应 PID）。
2. **代码回滚**：
   - 回退到本候选基线：`git checkout 521e548d53f7534feff1dd6735c9807420f2b3b2 -- .`（或恢复候选冻结时的源码归档；注意会丢弃工作树中阶段 1–8 的未提交增量，按需另行备份）。
   - 仅回退阶段 8 加固补丁（不推荐，会重新暴露已修复风险：UTF-16/32 DTD 绕过、报告存储层静默降级、复算 CLI 未捕获数据库异常）：分别还原 `tools/document_analyzer/office_parser.py`、`app/services/report_store.py`、`app/cli/recompute.py` 到阶段 7 版本，并同步还原对应新增测试（否则回归失败）。
3. **数据库回滚**：阶段 8 无 Schema 变更；如需回退数据，用 §3 备份文件覆盖回 `data/rag_planner.sqlite3`（或 `RAG_PLANNER_DB_PATH` 指向的路径），再执行 `python -m app.db.init_db`（幂等）。回滚不删除已有表。
4. **依赖回滚**：本次未升级/未新增任何第三方依赖（直接固定与阶段 7 一致），无需回滚依赖；若批准后新增锁文件，删除新增锁文件/wheelhouse 即可。
5. **回滚后验证**：`python -m pytest -q` 全量通过；`python -m app.db.init_db` 输出路径正常；按 §9 的命令重跑验证脚本生成新的运行记录。

## 9. 复现步骤

在项目根目录（Windows PowerShell，联网被禁止时全程离线可执行）：

```powershell
# 0) 激活本项目已有虚拟环境（或任意具备 requirements-dev.txt 固定版本的 Python 3.12 环境）
.\.venv\Scripts\Activate.ps1

# 1) 离线一键复现验证：自动创建干净副本、全新 venv、剥离环境变量，
#    完成 init_db、契约检查、全量 pytest、两个 demo、两轮端到端 API 流程与固定复算
python -X utf8 scripts\verify_release_candidate.py --output docs\evidence\release-candidate-run.json

# 2) 人工按 README 走查（可选，使用独立数据库避免影响本机开发库）
$env:RAG_PLANNER_DB_PATH = "$env:TEMP\rag_planner_manual.sqlite3"
python -m app.db.init_db
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
# 另开终端：按 README 示例提交公司画像 → 生成推荐 → 生成报告 → 导出 → 用固定 CLI 复算
```

- 验证脚本不访问网络；所有临时文件写入系统临时目录并在结束时清理；不修改工作区 `app/`、`tests/`、`data/` 及本机开发库；只写 `--output` 指定的证据 JSON。
- 脚本退出码：0 表示全部检查通过；1 表示有检查失败（证据 JSON 中列出 `failed_checks` 与失败步骤）。
- 脚本中的标准/阈值（检查项、字段比较规则、允许保留的环境变量）见脚本顶部与 `docs/evidence/release-candidate.md` §1。

## 10. 关联证据与文档索引

| 文档 | 覆盖 |
|---|---|
| [docs/evidence/release-candidate.md](evidence/release-candidate.md) | 本次发布候选验证的方法、环境、37 项检查清单、关键结果、阻塞项与残留风险 |
| [docs/evidence/release-candidate-run.json](evidence/release-candidate-run.json) | 机读运行记录（每项检查、依赖快照、源码摘要、两轮流程与复算原始结果） |
| [docs/evidence/release-candidate-requirements.lock.txt](evidence/release-candidate-requirements.lock.txt) | 实测 `.venv` 的 `pip freeze` 快照（无哈希） |
| [docs/evidence/privacy-boundary.md](evidence/privacy-boundary.md) | 权限、隐私与数据边界安全测试（54 用例） |
| [docs/evidence/injection-file-api.md](evidence/injection-file-api.md) | HTML/报告注入、文件与 API 负控测试（29 用例 + 3 负控） |
| [docs/evidence/reliability.md](evidence/reliability.md) | 可靠性/异常/故障注入与全量回归及修复记录 |
| [docs/evidence/e2e-drills.md](evidence/e2e-drills.md) | 端到端脱敏演练 |
| [docs/evidence/independent-review.md](evidence/independent-review.md) | 独立复核记录（含 IR-05、IR-06 等发现与复核结论；是否关闭以复核结论为准） |
| [docs/acceptance-matrix.yaml](acceptance-matrix.yaml) | 验收矩阵（阶段 8 验收项与证据映射） |
