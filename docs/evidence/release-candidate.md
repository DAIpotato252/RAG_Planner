# 发布候选与可复现性验证证据（阶段 8 · t6；含 t13 文档定稿后刷新、t18 README 冻结后刷新）

- 对应交付：[docs/release-candidate.md](../release-candidate.md)
- 验证脚本：[scripts/verify_release_candidate.py](../../scripts/verify_release_candidate.py)
- 机读运行记录：[docs/evidence/release-candidate-run.json](release-candidate-run.json)
- 依赖实测快照：[docs/evidence/release-candidate-requirements.lock.txt](release-candidate-requirements.lock.txt)
- 执行时间：2026-12-16（Asia/Shanghai；t6 首轮 15:16–15:19，t13 文档定稿后于 15:37 刷新，见 §10；t18 README 冻结后于 16:04–16:07 刷新，见 §11）；环境：Windows 11 10.0.22631、CPython 3.12.1
- 约束：全程离线、脱敏；未访问 PyPI/外部服务；未使用真实企业数据；未修改产品代码（本任务只新增本证据、发布说明、验证脚本与依赖快照）；未伪造人工确认。

## 1. 验证脚本做什么

`scripts/verify_release_candidate.py`（仅用标准库 + 已安装依赖）在一次运行内完成以下阶段，全部写入 `--output` 指定的 JSON：

1. **声明依赖核对**：解析 `requirements.txt` / `requirements-dev.txt`，与本机 `.venv` 已安装版本逐一比对；读 `.venv` 的 `pip freeze` 存入运行记录。`docs/evidence/release-candidate-requirements.lock.txt` 是同一 `.venv` 的 `pip freeze` 离线归档快照（手工生成，脚本不写该文件）。
2. **干净副本**：复制候选输入（`app/`、`architectures/`、`catalogs/`、`cases/`、`contracts/`、`docs/`、`examples/`、`rules/`、`scripts/`、`tests/`、`tools/`，以及 `.gitattributes`、`.gitignore`、`README.md`、`RAG_Planner开发计划.md`、`pyproject.toml`、`requirements.txt`、`requirements-dev.txt`）到系统临时目录，剔除 `.venv`、`data/` 内容、`.git`、`__pycache__`、`.pytest_cache`、`*.sqlite` 及任何本机缓存/开发者文件；复制前断言不存在禁止项；记录源码目录树摘要与候选总摘要 `release_input_digest`（覆盖 app/architectures/catalogs/cases/contracts/examples/rules/scripts/tests/tools 与 .gitignore/README/pyproject/requirements*，不含 docs/）。
3. **全新虚拟环境**：`venv.EnvBuilder(with_pip=True)` 新建 venv；因离线且本机无 wheel，不执行 `pip install`，改为把测试过的 `.venv` 的 site-packages 条目离线重定位到新 venv（记录为 `offline transplant`，并明确标注 `pip_install_from_index: false`）；在新 venv 执行 `pip check`、导入探针（8 个直接依赖版本）、`pip freeze` 比对。
4. **剥离环境变量**：构造最小环境运行子进程。保留：`SYSTEMROOT`、`COMSPEC`、`PATHEXT`、`WINDIR`、`OS`、`NUMBER_OF_PROCESSORS`、`PROCESSOR_ARCHITECTURE`、`SYSTEMDRIVE`、`COMPUTERNAME`、`USERDOMAIN`、`USERNAME`、`USERPROFILE`、`APPDATA`、`LOCALAPPDATA`、`HOMEDRIVE`、`HOMEPATH`、`TEMP`、`TMP`、`PATH`（仅新 venv Scripts + System32 + Windows）、`PYTHONUTF8`、`PYTHONIOENCODING`、`PYTHONNOUSERSITE`，以及用例显式指定的 `RAG_PLANNER_DB_PATH`。**不**传：`PYTHONPATH`、`VIRTUAL_ENV`、`PIP_*`、代理变量、`RAG_PLANNER_ENV`、`RAG_PLANNER_LOG_LEVEL`、工作区路径。保留 `USERPROFILE`/`HOME` 的原因：产品契约支持用户传入 `~` 展开的数据库路径，用户级测试需操作系统用户目录（首次运行曾因剥离 `USERPROFILE`/`HOME` 导致 `test_db_path_supports_home_expansion` 假失败，见 §8）。
5. **数据库初始化**：在干净副本中执行 `python -m app.db.init_db` 两次，断言 stdout 为解析后的默认绝对路径（`<clean copy>/data/rag_planner.sqlite3`）、两次 schema 摘要一致、12 张表均 0 行。
6. **契约检查**：`python scripts/export_contracts.py --check` 退出码 0。
7. **全量 pytest**：在新 venv + 剥离环境 + 干净副本中执行全量测试；记录结果行、耗时与 pytest 缓存外的副作用。
8. **演示脚本**：在干净副本中执行 `docs/demo_stage6.py`、`docs/demo_stage7.py`，断言退出码 0；之后检查默认数据库仍全零、`data/` 无多余文件、源目录摘要不变。
9. **两轮端到端 API 流程**：每轮各建一个临时数据库 + 一个全新 uvicorn 进程（`--host 127.0.0.1 --port <空闲端口> --no-access-log`，显式 `RAG_PLANNER_DB_PATH`）：
   - `GET /healthz` 断言应用版本 0.1.0 / Schema 1.0.0；
   - `GET /docs` 断言 404 统一 JSON 错误；`GET /wizard` 断言 200 text/html；
   - 提交 README 示例公司画像（`POST /api/v1/company-profiles`）断言 201 且 `status=ready`；
   - 生成推荐（重复调用断言幂等）；
   - 生成报告（重复调用断言幂等且 `created_at` 不变）；
   - 读取报告并断言新鲜（`x-report-stale: false`）；
   - 下载 JSON 导出、HTML 导出、两个清单，断言字节数/摘要/清单字段一致、JSON 导出与报告视图一致、HTML 无脚本且含 CSP 元信息；
   - 对未知报告断言 404 统一 JSON 错误体；
   - 在临时 DB 上执行固定复算 CLI（`scripts` 内复算入口 `app.cli.recompute`），断言 `status=matched`、字段数、0 差异、忽略字段仅 `$.created_at`；
   - 检查服务日志：包含回环绑定行、不含项目名称/profile trace id/Authorization；
   - 检查该轮数据库各表行数；
   - 终止服务；两轮结果比较（见下）。
10. **可复现比较**：两轮比较推荐 id、推荐正文摘要、推荐追溯摘要、报告 id、**去除 `created_at` 后的报告正文摘要**（`report_core_sha256`）、JSON 导出正文摘要、以及将 HTML 中 `created_at` 的两种 ISO 形式替换为占位符后的规范摘要（`html_export_normalized_sha256`）与出现次数；原始 `report_digest` 与原始导出哈希仅记录不要求相等（原因见 §5）。`all_equal` 必须为 true。
11. **隔离与静态审计**：默认数据库全零；干净副本无游离 sqlite/日志；源目录最终摘要等于初始；静态扫描产品代码与脚本：环境变量读取仅允许 `app/core/config.py` 声明的入口、无网络客户端导入、无通配监听引用。
12. **判定**：所有检查通过才 `verdict: pass`，否则 `fail` 并列出 `failed_checks`；脚本退出码 0/1。

脚本不修改工作区源码与 `data/`；只在结束时写 `--output` 文件（默认不允许写到工作区外的关键目录；本次输出到 `docs/evidence/release-candidate-run.json`）。

## 2. 环境与依赖

| 项 | 结果 |
|---|---|
| 候选源码状态 | git HEAD `521e548d53f7534feff1dd6735c9807420f2b3b2`（初始提交，阶段 1–8 增量均在工作树，`git status` 116 项变更/新增，`dirty: true`） |
| 候选总摘要 | `release_input_digest sha256:53ce0fdb96689f65e1135f872c94eb5dfb3efae8a7b72d25d945dd27cec8a8b0`（t18 README 定稿冻结后刷新；历史：t13 为 `sha256:5b7e259f69405917ea1e4194749394b45fdf51f3a2015a45eb061761bc780fa8`，t6 首轮为 `sha256:48abe4a726061df662cc34c2f0f46b65619be58032140c2dc2b942bc26b60e71`） |
| 目录树摘要 | app `sha256:e7abc3ed9f490b6094d286bba256882cc02358a594c98844109acfe0968da332`；architectures `sha256:01f4be2671e78f1de67cb45045347438dbfa9dc4e96867ae8c8c278f16c2cde7`；catalogs `sha256:8e1b26625ebecbb445f659fcab12bfef2d6daa83fe217e8be39cc2011c27c8ec`；cases `sha256:e34e0c5a55c1ef9614bde8664e2308de8a59979415641583580adffe72cfa406`；contracts `sha256:68ab75ea3c5106b5855505139e0e6d6c83413826bb5f35b3a2ab6d9b3478af07`；examples `sha256:3feb974a4522d814b760bf40a7eb840439f225b2523143ef8b77563067423a79`；rules `sha256:ae31238cfd4a53d0deaf70e4f8f8c390474dc7d693247ca93dcdbef5fdaff477`；scripts `sha256:c0b63829a33cf10f3c23227b7905690150a68f08c6f830bb0768b834e6b59453`；tests `sha256:22572c7420fd609f8544c4219e66698b9d226e9a3fb9ef0420f071d6aa83723f`；tools `sha256:663ad05fca7983875651d0004944f1c96295e5fd5d6b2f3ab9f2b5612abf191f` |
| 干净副本 | 279 个文件（较 t13 的 278 增加 `docs/evidence/independent-review.md`；`docs/` 参与复制但不参与候选摘要）；禁止项（`.venv`、`.git`、本地缓存、开发库、`.env` 等）均不存在；`data/` 初始仅 `.gitkeep` |
| 新 venv | `venv_created: true`；`pip_install_from_index: false`；方式：离线重定位已安装 site-packages（60 条目） |
| 新 venv `pip check` | 退出码 0，`No broken requirements found.` |
| 新 venv 导入探针 | `fastapi 0.115.6 / uvicorn 0.34.0 / pydantic 2.10.4 / PyYAML 6.0.2 / jsonschema 4.23.0 / Jinja2 3.1.4 / pytest 8.3.4 / httpx 0.28.1` |
| 新 venv 与 `.venv` 的 `pip freeze` | 完全一致 |
| 直接依赖固定 | `requirements.txt`/`requirements-dev.txt` 8 个固定版本与已安装全部一致（`all_pins_match_installed: true`） |
| 传递依赖快照 | 19 个传递包（无哈希）记录于 `release-candidate-requirements.lock.txt`（由同一 `.venv` 的 `pip freeze` 归档；运行记录中 `venv.pip_freeze` 共 27 个包含直接与传递依赖）；pip 23.2.1；未生成哈希锁（RC-BLOCK-02） |

`release-candidate-requirements.lock.txt` 头部注明：离线实测快照、直接依赖以 `requirements*.txt` 为源、无哈希与 wheelhouse（RC-BLOCK-02）。

## 3. 37 项检查清单（全部 PASS）

| # | 检查 | 结果 |
|---|---|---|
| 1 | 声明的直接依赖固定与已安装版本一致 | PASS |
| 2 | 干净副本不含本机/隐藏文件 | PASS |
| 3 | 新 venv：`pip check` 干净且包可导入 | PASS |
| 4 | 新 venv：包集合与实测 `.venv` 一致 | PASS |
| 5 | `init_db` 在文档化的根目录相对路径创建默认数据库 | PASS |
| 6 | `init_db` 幂等（重复执行 schema 与行数不变） | PASS |
| 7 | 导出契约与运行态模型一致（`--check`） | PASS |
| 8 | 干净副本 + 新 venv + 剥离环境全量 pytest 通过 | PASS |
| 9 | `demo_stage6` 在干净副本退出码 0 | PASS |
| 10 | `demo_stage7` 在干净副本退出码 0 | PASS |
| 11 | 测试与演示不写入项目默认数据库 | PASS |
| 12 | 测试与演示后干净副本源码/配置/夹具摘要不变 | PASS |
| 13–22 | 第 1 轮：healthz 版本；`/docs` 关闭且 `/wizard` 可达；示例画像 201 ready；推荐生成且幂等；报告生成/幂等/新鲜/JSON+HTML+清单一致；固定 CLI 复算 matched；未知报告统一 JSON 404；仅绑定 127.0.0.1；请求日志不含项目名/trace id；该轮数据库行数符合预期 | 10 项全 PASS |
| 23–32 | 第 2 轮：同上 10 项 | 10 项全 PASS |
| 33 | 两轮独立运行产出一致的推荐与报告产物（规范化 `created_at` 后） | PASS |
| 34 | 测试、演示与 API 流程后默认项目数据库仍为空 | PASS |
| 35 | 干净副本无游离 sqlite/日志文件 | PASS |
| 36 | 产品代码只读取已声明的 `RAG_PLANNER_*` 环境变量 | PASS |
| 37 | 产品代码不导入网络客户端、不绑定通配地址 | PASS |

失败清单：`failed_checks: []`。

## 4. 关键结果

### 4.1 测试与脚本

| 步骤 | 结果 |
|---|---|
| 全量 pytest（干净副本 + 新 venv + 剥离环境） | **2118 passed, 1 warning in 167.66s (0:02:47)**；0 failed；warning 为第三方 starlette TestClient 的 anyio `DeprecationWarning`（t13 的 183.33s 为历史记录） |
| `scripts/export_contracts.py --check` | 退出码 0（0.76s） |
| `docs/demo_stage6.py` | 退出码 0（6.31s） |
| `docs/demo_stage7.py` | 退出码 0（2.40s） |
| 静态审计 | 产品/脚本中网络客户端导入：无；通配监听引用：无；`app`/`tools` 中 subprocess 导入：无；环境变量读取仅 `app/core/config.py:119`（docstring）与 `app/core/config.py:124`（`source: Mapping[str, str] = os.environ if environ is None else environ`，由 settings 加载器统一白名单解析）；已声明变量：`RAG_PLANNER_DB_PATH`、`RAG_PLANNER_ENV`、`RAG_PLANNER_LOG_LEVEL`；日志：stdlib `StreamHandler` 到 stderr，无 `FileHandler`；产品代码显式写文件调用点仅 `app/db/init_db.py:173`（创建 data 目录）与 `app/services/catalog_loader.py:433-434`（目录快照导出） |

### 4.2 数据库初始化

- 默认库解析为 `<干净副本>/data/rag_planner.sqlite3`；两次执行 stdout 均为该绝对路径，退出码 0。
- `schema_digest`（两次相同）：`sha256:2332f977d7d4f495316d3544cb8c55749319064a6fda2f871aa37f2b65ee946a`
- 12 张表均 0 行：`benchmark_invalid_samples`、`benchmark_observations`、`benchmark_run_aggregates`、`benchmark_run_events`、`benchmark_runs`、`company_profiles`、`document_analysis_records`、`recommendations`、`report_snapshots`、`reports`、`wizard_drafts`、`wizard_snapshots`。
- 幂等：第二次执行后 schema 摘要与行数不变。

### 4.3 两轮端到端流程（独立临时库、独立 uvicorn 进程）

启动命令：`<新 venv>/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port <空闲端口> --no-access-log`；服务日志为 UTF-8 文本，21 行。

| 观测项 | 第 1 轮 | 第 2 轮 |
|---|---|---|
| `/healthz` | `{"status":"ok","app_version":"0.1.0","schema_version":"1.0.0"}` | 相同 |
| `/docs` / `/wizard` | 404 统一 JSON / 200 text/html | 相同 |
| 示例画像 | 201，`ready` | 201，`ready` |
| 推荐 id | `rec_79e2b0eafcd1de0c2e91475fceabe8ef` | 相同 |
| 推荐状态 | `no_suitable_solution`；balanced/high_quality/economic 均 `not_generated` | 相同 |
| 推荐正文摘要 | `4e8c74b47e8e7711fb5fe0ffa4420ba846ac7568770073252c40713ee634cfc0` | 相同 |
| 推荐追溯摘要 | `0a325a13e149b55131023552d71f753d91b0072b3574031da94fbedde3cd4065` | 相同 |
| 报告 id | `report_3f0a94055026c56113540e8f030956aa` | 相同 |
| 报告状态 / 章节数 | `no_solution` / 13 | 相同 |
| 报告 `created_at` | `2026-12-16T08:06:57Z` | `2026-12-16T08:07:01Z` |
| 原始 `report_digest` | `sha256:3c4a9b018eb7aa2e282bd1d2ea29ac2a93e84c89bb741d467cf050d1ba00a915` | `sha256:2a87bc6019851b2b346f14c9f5845bbf9e483c12271889537ff3e6814b8fc634` |
| 规范化报告正文摘要（去 `created_at`） | `a4ccecf23738f4e8bf75c14874054121ed1558aa88679e14caf6376f0bc89adb` | 相同 |
| JSON 导出 | 186884 字节；sha256 等于该轮 `report_digest`；与报告视图一致 | 同结构；正文摘要相同 |
| HTML 导出 | 258754 字节；原始 sha256 `b2d232136c3e193e6e1123317409ab857b9b08fa5c89e4eab128090a0b408311`；规范化 sha256 `d542b9937f4d6fe2f82f6b1af4bd31888594a54f0481a7aa1e9193be88e08ebb`；`created_at` 出现 2 处 | 原始 sha256 `c24f54ac811e1b00a97c76dd9dc3b287d2d7223a600ab4af97f9965fb590063e`；规范化 sha256 相同 |
| 清单（JSON/HTML） | 与导出产物一致：`artifact_digest`、`report_digest`、`byte_size`、`test_only: false` | 相同 |
| 报告新鲜度 | `x-report-stale: false`；缓存 `no-store` | 相同 |
| 未知报告 | 404 统一 JSON（`report_not_found`） | 相同 |
| 固定 CLI 复算 | `status: matched`；比较 3300 字段；0 差异；仅忽略 `$.created_at` | 相同 |
| 该轮数据库行数 | company_profiles 1、recommendations 1、reports 1、report_snapshots 6，其余 0 | 相同 |
| 服务日志 | 含 `Uvicorn running on http://127.0.0.1:<port>` 回环绑定行；不含项目名称、profile trace id、Authorization 值 | 相同 |

补充：

- 复算命令在临时库上执行 `python -m app.cli.recompute --report-id <report_id> --db-path <临时库>` 形式，两轮耗时 1.18s / 0.97s；忽略字段说明原文：`报告生成时间戳；复算沿用原报告的 created_at 作为输入，不重新读取当前时钟，该字段不参与字段比较并在摘要中以钉住值参与，故不会掩盖其他差异。`（`$.created_at`）。
- 正式目录（hardware/models/pricing）`items: []`，成本未知，因此示例流程给出保守的 `no_suitable_solution` → `no_solution`；这不是错误路径，报告导出、清单、新鲜度、复算全链路均执行并通过。生成具体方案的分支（三档方案、评分、报告闭环）由全量回归用例覆盖：`tests/cases`（10 案例 11 变体）与 `tests/drills`（使用 `test_only: true` 的测试目录夹具）。发布候选未把测试夹具带入正式目录或正式库。

### 4.4 隔离与污染检查

| 项 | 结果 |
|---|---|
| 全流程后默认库 `data/rag_planner.sqlite3` | 12 张表全 0 行（`all_zero: true`） |
| 干净副本 `data/` 内容 | `.gitkeep`、`rag_planner.sqlite3`（测试/演示后存在但为空库） |
| 游离文件 | 无多余 sqlite/日志（`unexpected_sqlite_or_log_files: []`） |
| 源目录摘要 | 测试与演示前后不变；全部结束后 `source_digest_unchanged: true` |
| 工作区 | 验证脚本未写入工作区 `app/`、`tests/`、`data/`；仅写 `docs/evidence/release-candidate-run.json`（与 lock 快照，若未存在）；本机既有开发库 `data/rag_planner.sqlite3` 未被触碰 |

### 4.5 静态审计明细

- `env_var_reads_in_product_and_scripts`：仅 `app/core/config.py:119`（docstring）与 `app/core/config.py:124`。
- `declared_env_vars`：`RAG_PLANNER_DB_PATH`、`RAG_PLANNER_ENV`、`RAG_PLANNER_LOG_LEVEL`。
- `network_imports_in_product_and_scripts`：`<none>`（扫描 `app`、`tools`、`scripts` 中的 HTTP 客户端/模型 SDK 导入）。
- `wildcard_bind_references`：`<none>`。
- `subprocess_imports_in_app_and_tools`：`<none>`。
- `app_file_write_call_sites`：`app/db/init_db.py:173`（`path.parent.mkdir`）、`app/services/catalog_loader.py:433`（`target.parent.mkdir`）、`app/services/catalog_loader.py:434`（`snapshot_to_json` 写入指定目标，显式快照导出）。

## 5. 可复现性判定与 `created_at` 规范化说明

- 两轮独立运行（不同临时库、不同服务进程、同一候选源码/规则/目录/公式/协议快照）产出的推荐与报告**除报告生成时间戳外完全一致**：`reproducibility.all_equal: true`；参与比较的 7 个字段（推荐 id、推荐正文摘要、推荐追溯摘要、报告 id、规范化报告正文摘要、JSON 导出正文摘要、HTML 规范化摘要）全部相等。
- 唯一跨轮差异来源：`app/services/report_engine.py:716` `effective_created_at = created_at if created_at is not None else _utc_now()`；调用方未指定 `created_at` 时使用墙钟时间，该字段按契约写入报告摘要（`app/services/report_export.py:90-92` 对完整报告做规范化 sha256）与 JSON/HTML 导出（`report_export.py:242/597/717`）。因此原始 `report_digest` 与原始导出字节在不同秒生成时必然不同（本次刷新运行两轮分别为 `08:06:57Z` 与 `08:07:01Z`；t13 轮为 `07:40:49Z` 与 `07:40:53Z`）。
- 处理原则：**不更改产品契约**，跨轮比较采用"去除 `created_at` 的报告正文规范化摘要"+"相同 report_id"+"固定复算 matched"。固定复算沿用原报告 `created_at` 作为输入（不读当前时钟），并把 `$.created_at` 作为唯一忽略字段；其余 3300 个字段逐一比较，0 差异，故不会掩盖其他差异。
- 结论：相同输入/规则/目录/价格/公式/协议快照下，推荐与报告语义结果可复现；需要逐字节一致时，固定输入 `created_at`（复算/重导出场景）即可复现，该行为与阶段 7 契约一致。

## 6. 阻塞项（联网，未执行，待批准）

| 编号 | 事项 | 证据 |
|---|---|---|
| RC-BLOCK-01 | 从零 `pip install -r requirements-dev.txt`：新建 venv 成功，但安装固定依赖需访问 PyPI；本机无对应 wheel，pip HTTP 缓存中只有 46 个无关 wheel | `blocked_items[0]`；已用"site-packages 离线重定位到新 venv"作为等价替代完成运行验证 |
| RC-BLOCK-02 | 生成/提交带哈希的完整传递依赖锁文件或 wheelhouse：需包索引访问；当前仅直接依赖固定，传递依赖以实测 freeze 快照记录 | `blocked_items[1]`；`release-candidate-requirements.lock.txt` 为无哈希快照 |

所需批准：一次性允许访问 PyPI（或提供经批准的离线 wheelhouse）以生成锁文件并复跑"从零安装"验证。数据边界、影响、费用与回滚见 `docs/release-candidate.md` §2。批准前，离线运行与试点验证不受影响；"从零联网安装"门禁标记为 blocked，而非伪造通过。

## 7. 失败尝试与排查记录（如实保留）

1. **首轮：脚本缺陷 + 环境剥离过度**。首轮 `verdict: fail`，两项失败：
   - 脚本 `NameError: name 'example_bytes' is not defined`（`perform_flow` 未接收示例画像字节）——修正脚本传参，无产品影响。
   - 干净环境 pytest `1 failed, 2112 passed`：`tests/unit/test_config.py::test_db_path_supports_home_expansion` 报 `RuntimeError: Could not determine home directory.`，原因是剥离环境变量时移除了 `USERPROFILE`/`HOME`，而该用户级测试依赖操作系统用户目录（产品支持 `~` 展开的数据库路径，属既有契约）。处理：干净环境保留操作系统/用户身份基础变量（`USERPROFILE`/`HOME`/`HOMEDRIVE`/`HOMEPATH`/`USERNAME`/`APPDATA`/`LOCALAPPDATA`），并在证据中明示；仍不传 `PYTHONPATH`、`VIRTUAL_ENV`、`PIP_*`、代理、`RAG_PLANNER_*`（除显式设置的 DB 路径）。非产品缺陷。
2. **次轮：干净副本捕获时与并发队友改动竞态**。次轮 `verdict: fail`：`tests/drills/test_pilot_drills.py::test_drill1_normal_path_from_draft_to_recomputed_report` 失败（`1 failed, 2117 passed`）。原因是验证脚本取干净副本的时间约为 15:10:40，而队友 t5 在 15:12:11 仍在完成该测试文件（新增 `tests/drills/conftest.py`、`tests/drills/test_pilot_drills.py` 等）。待 t5 完成后在候选工作区单跑该用例 `1 passed`。处理：待并发任务收口后重新取干净副本、完整重跑；最终轮 2118 passed、37/37 通过（t13、t18 两次刷新轮亦均为 2118 passed、37/37 通过）。说明：发布验证应在所有代码/测试增量冻结后执行，`release_input_digest` 用于确认副本对应同一冻结状态。
3. **可复现性调查**：首次对比两轮原始摘要不一致时，逐字段定位到唯一差异 `created_at`（见 §5），修正脚本的比较口径并保留原始哈希记录；未改动产品代码。

以上过程未修改产品代码；只修改了 `scripts/verify_release_candidate.py`（本次任务新增的验证脚本）。

## 8. 已知限制与残留风险

- 本候选的"全新环境"为离线重定位已安装包，不是从包索引安装；带哈希完整锁文件缺失（RC-BLOCK-01/02）。
- 正式目录为空：真实成本估算与方案生成需先由业务方导入经批准的正式目录；示例流程为保守 `no_solution`。
- 报告 `created_at` 为墙钟时间，原始字节摘要跨轮不可比；语义可复现（§5）。
- 报告快照 `cost_snapshot_digest` 为 null（无成本快照时按契约置空）。
- 无认证、单用户、仅本机 127.0.0.1 定位；SQLite 单文件，无内置备份；可选 LLM 解释器未实现（无 llm/explainer 模块、无隐藏 LLM 调用）；"是否标为不适用"为候选 NA-001，保持 `pending_user_confirmation` 待用户确认，未标记为 `not_applicable`，也未标为已实现。
- 界面验证为 HTTP 层，未做真实浏览器 DOM 验证；磁盘写满（ENOSPC）未真实复现（以 SQLite 写失败注入与不可打开数据库等价覆盖）。
- `release_input_digest` 覆盖 app/architectures/catalogs/cases/contracts/examples/rules/scripts/tests/tools 与 .gitignore/README/pyproject/requirements*（**不含 `docs/`**；`docs/` 中的 demo 与文档被复制进干净副本供测试/演示使用，但不参与总摘要）；候选冻结后修改任何被测目录或 README/依赖声明都会改变摘要，需重跑验证。`docs/` 下纯文档更新不影响摘要，但应在文档定稿后刷新运行记录（见 §10）。

## 9. 结论

- 离线发布候选验证：**通过**（37/37 检查，`verdict: pass`；全量 2118 passed；两轮端到端推荐/报告可复现；固定复算 matched；默认库零污染；仅监听 127.0.0.1）。t13 文档定稿后刷新与 t18 README 冻结后刷新结论相同；当前候选摘要 `sha256:53ce0fdb96689f65e1135f872c94eb5dfb3efae8a7b72d25d945dd27cec8a8b0`（t18，见 §11；t13 的 `sha256:5b7e259f…` 与 t6 的 `sha256:48abe4a7…` 为历史记录）。
- 发布门禁：**条件放行**——用于离线脱敏试点与首版验收准备；RC-BLOCK-01/02 待批准后补做从零安装与哈希锁验证。
- 本证据不构成人工验收签字；阶段 8 的验收结论与下一轮迭代清单由验收矩阵/结论文档与 captain 汇总。

## 10. 文档定稿后刷新记录（t13，关闭 OBS-DIGEST-01）

- **背景**：t6 首轮运行记录生成于 `2026-12-16T07:16:01Z`（候选摘要 `sha256:48abe4a7…`，干净副本 271 个文件）；其后 t7 更新 `README.md`、t8 更新 `scripts/validate_acceptance_matrix.py` 并回填验收矩阵、t9 新增验收报告/人工确认清单/下一轮迭代清单等文档。`README.md` 属于 `DIGEST_FILES`，因此 t6 摘要过期（`OBS-DIGEST-01`）。
- **刷新命令**（离线；脚本与 t6 相同，未改动）：

  ```
  .\.venv\Scripts\python.exe -X utf8 scripts\verify_release_candidate.py --output docs\evidence\release-candidate-run.json
  ```

- **刷新结果**：退出码 0；`verdict: pass`；37/37 项检查通过，`failed_checks: []`；`generated_at 2026-12-16T07:37:24Z`；新候选摘要 `release_input_digest sha256:5b7e259f69405917ea1e4194749394b45fdf51f3a2015a45eb061761bc780fa8`；干净副本 278 个文件（较 t6 的 271 增加 7 个；此间 `docs/` 新增 t7 的 `deployment-operations.md`、`pilot-operation-guide.md` 与 t9 的 `acceptance-report.md`、`human-acceptance-checklist.md`、`next-iteration-backlog.md`；`docs/` 参与干净副本复制但不参与候选摘要）；临时工作区已清理。
- **关键结果与 t6 一致**：全量 pytest **2118 passed**（183.33s）；契约检查退出码 0；两个 demo 退出码 0；两轮独立端到端流程推荐 `rec_79e2b0eafcd1de0c2e91475fceabe8ef`、报告 `report_3f0a94055026c56113540e8f030956aa`、规范化正文摘要 `a4ccecf23738f4e8bf75c14874054121ed1558aa88679e14caf6376f0bc89adb` 与 HTML 规范化摘要 `d542b9937f4d6fe2f82f6b1af4bd31888594a54f0481a7aa1e9193be88e08ebb` 全部不变；两轮复算均 `matched`（比较 3300 字段、0 差异、仅忽略 `$.created_at`）；默认库 12 张表全零；`data/` 仅 `.gitkeep` 与空库；无游离 sqlite/日志；仅监听 `127.0.0.1`；工作区既有 `data/rag_planner.sqlite3` 未被触碰。
- **时间相关哈希**：本轮两轮 `created_at` 为 `2026-12-16T07:40:49Z` / `2026-12-16T07:40:53Z`，原始 `report_digest` 为 `sha256:1527d6b748d592afbcec78461d1ae002fb0b5673d6fe2cfc85a940277113254a` / `sha256:a03399fa23acdbf1544c0c8a3890785cd423a576a914bab8722c9a3146ca1c4e`；原始字节随墙钟时间变化属于 §5 已说明的既有契约口径。
- **摘要变化归因**：与 t6 记录比较，app/architectures/catalogs/cases/contracts/examples/rules/tools 的目录树摘要不变；`scripts` 目录树因 t8 更新 `scripts/validate_acceptance_matrix.py` 变化（`b4a7e619…` → `c0b63829…`）；`README.md` 因 t7 更新（在 `DIGEST_FILES` 内）。`tests` 目录树摘要由 `afad20f2…` 变为 `22572c74…`：经核对 `tests/` 下没有源文件在本轮刷新前后被修改（最新 mtime 为 `2026-12-16 15:12:11`，早于 t6 最终运行），且新一轮全量 2118 项全部通过；该差异原因未进一步定位，作为观察项记录，不影响本轮 37/37 通过结论。（注：t6 运行记录已被本轮覆盖，无法从旧 JSON 逐文件比对。）
- **阻塞项不变**：`RC-BLOCK-01`、`RC-BLOCK-02` 仍为 `blocked_by_offline_policy`（未联网、未生成哈希锁文件、未执行从零 `pip install`）；本任务未修改产品代码、契约、测试与验收矩阵，仅更新 `docs/release-candidate.md`、本证据与 `docs/evidence/release-candidate-run.json`。
- **结论**：`OBS-DIGEST-01`（t6 摘要过期）已由本轮刷新关闭——发布说明与本证据中的候选摘要、干净副本文件数、检查结果与运行时间均已更新为文档定稿后的最终状态。

## 11. README 冻结后刷新记录（t18，IR-05 修复第 2 步）

- **背景**：独立复核记录 [docs/evidence/independent-review.md](independent-review.md) 的 IR-05 指出：`README.md` 属于 `scripts/verify_release_candidate.py` 的 `DIGEST_FILES`，t15 修订 README 后发布输入摘要已变化，而 t13 记录（`sha256:5b7e259f…`、278 文件、183.33s）仍是文档宣称的“当前”值，导致摘要失配并阻断收口。修复第一步（t17）已定稿并冻结 `README.md`（移除内嵌的易变摘要/耗时/文件数/矩阵状态，sha256 `e76b11d63ebea348da8dc6e80f84a609f7b36c56e007983fc526f8f68a9959e7`，1150 行）；本记录是第二步：README 冻结后重跑验证并刷新两份发布文档。本证据只陈述运行事实；IR-05 是否关闭、收口是否解除以独立复核（第 3 轮）结论为准，本文不自行宣告。
- **刷新命令**（离线；脚本与 t6 相同，未改动；未改动 README/产品代码/测试/契约/脚本）：

  ```
  .\.venv\Scripts\python.exe -X utf8 scripts\verify_release_candidate.py --output docs\evidence\release-candidate-run.json
  ```

- **刷新结果**：退出码 0；`verdict: pass`；37/37 项检查通过，`failed_checks: []`；`generated_at 2026-12-16T08:03:51Z`；`offline: true`；`temp_workspace_cleaned: true`；新候选摘要 `release_input_digest sha256:53ce0fdb96689f65e1135f872c94eb5dfb3efae8a7b72d25d945dd27cec8a8b0`；干净副本 279 个文件；`git_status_entries: 116`。
- **与 t13 旧记录的关系**：候选摘要由 `sha256:5b7e259f…` 变为 `sha256:53ce0fdb…`，原因是 `README.md` 在 `DIGEST_FILES` 内且被 t17 定稿修改；干净副本文件数由 278 变为 279，原因是 `docs/evidence/independent-review.md` 新增（`docs/` 参与复制但不参与候选摘要）；除 docs 外的目录树摘要（app `e7abc3ed…`、architectures `01f4be26…`、catalogs `8e1b2662…`、cases `e34e0c5a…`、contracts `68ab75ea…`、examples `3feb974a…`、rules `ae31238c…`、scripts `c0b63829…`、tests `22572c74…`、tools `663ad05f…`）均与 t13 相同。旧记录中的 5b7e259f…、278 文件、183.33s 自此仅作历史值（见 §10）。
- **关键结果与 t13/t6 一致**：全量 pytest **2118 passed, 1 warning in 167.66s**；契约检查退出码 0（0.76s）；`demo_stage6`/`demo_stage7` 退出码 0（6.31s / 2.40s）；两轮独立端到端流程推荐 `rec_79e2b0eafcd1de0c2e91475fceabe8ef`、报告 `report_3f0a94055026c56113540e8f030956aa`、规范化正文摘要 `a4ccecf23738f4e8bf75c14874054121ed1558aa88679e14caf6376f0bc89adb` 与 HTML 规范化摘要 `d542b9937f4d6fe2f82f6b1af4bd31888594a54f0481a7aa1e9193be88e08ebb` 全部不变；两轮复算均 `matched`（比较 3300 字段、0 差异、仅忽略 `$.created_at`）；默认库 12 张表全零；`data/` 仅 `.gitkeep` 与空库；无游离 sqlite/日志；源目录摘要不变；仅监听 `127.0.0.1`；工作区既有 `data/rag_planner.sqlite3` 未被触碰（运行后 mtime 仍为 `2026-12-15 15:41:06`）。
- **时间相关哈希（属 §5 既有契约口径）**：本轮两轮 `created_at` 为 `2026-12-16T08:06:57Z` / `2026-12-16T08:07:01Z`；原始 `report_digest` 为 `sha256:3c4a9b018eb7aa2e282bd1d2ea29ac2a93e84c89bb741d467cf050d1ba00a915` / `sha256:2a87bc6019851b2b346f14c9f5845bbf9e483c12271889537ff3e6814b8fc634`；原始 HTML 导出 sha256 为 `b2d232136c3e193e6e1123317409ab857b9b08fa5c89e4eab128090a0b408311` / `c24f54ac811e1b00a97c76dd9dc3b287d2d7223a600ab4af97f9965fb590063e`；规范化摘要与 `report_id` 两轮相同。
- **机读记录文案说明（对应复核观察项 OB-06）**：`scripts/verify_release_candidate.py` 的 `known_limitations` 与新运行记录中仍有 `"Optional LLM interpreter is not implemented (not_applicable / pending confirmation)."` 字串；按候选 NA-001 的口径，它表示“可选 LLM 解释器未实现，是否标记不适用为候选 NA-001，保持 `pending_user_confirmation`”，不代表已标记 `not_applicable`。脚本未改动（属于 `DIGEST_TREES`，改动会再次改变摘要）。
- **阻塞项不变**：`RC-BLOCK-01`、`RC-BLOCK-02` 仍为 `blocked_by_offline_policy`（未联网、未生成哈希锁文件、未执行从零 `pip install`）；本任务未修改 README、产品代码、契约、测试、脚本、验收矩阵或其他成员文档，仅更新 `docs/release-candidate.md`、本证据与 `docs/evidence/release-candidate-run.json`。
- **结论**：发布候选在离线策略下仍为**离线门禁通过 37/37、条件放行**；当前候选摘要为 `sha256:53ce0fdb…`（279 个文件的干净副本）。IR-05 所述摘要失配的事实已由本次重跑消除；IR-05/IR-06 的关闭与后续收口以 `docs/evidence/independent-review.md` 第 3 轮独立复核结论为准。
