# RAG Planner 部署与运维说明（阶段 8 · 试点首版）

- 适用版本：应用 `0.1.0`（试点首版发布候选；见 [`release-candidate.md`](release-candidate.md)）
- 契约 / 报告输出 Schema：`1.0.0`；数据库 Schema `1.0.0`
- 验证依据：2026-12-16 离线发布候选验证（`docs/evidence/release-candidate.md`、`docs/evidence/release-candidate-run.json`，37/37 项检查通过，全量 2118 passed）
- 文档定位：说明**如何安装、初始化、启动、升级、回滚、备份、看日志与排查常见问题**。它不代替产品/业务/安全法务的人工验收签字，也不构成合规认证、数据安全保证、性能承诺或采购建议。
- 相关文档：[README](../README.md)、[试点操作指南](pilot-operation-guide.md)、[阶段 8 安全证据（隐私/边界）](evidence/privacy-boundary.md)、[注入/文件/API 证据](evidence/injection-file-api.md)、[可靠性与异常证据](evidence/reliability.md)、[端到端脱敏演练](evidence/e2e-drills.md)、[验收矩阵](acceptance-matrix.yaml)

> **当前发布门禁状态（必须如实告知部署方）**：离线验证通过，发布判定为**条件放行**。`RC-BLOCK-01`（从零 `pip install -r requirements-dev.txt`）与 `RC-BLOCK-02`（带哈希的完整传递依赖锁 / 离线 wheelhouse）因离线政策**未执行、状态 blocked**，需用户批准一次性 PyPI 访问或提供离线 wheelhouse 后补做。当前离线验收采用"已有 site-packages 离线重定位到全新 venv"作为等价替代，不等同于从零联网安装。详见 [`release-candidate.md`](release-candidate.md) §2、§7。

---

## 1. 环境要求

### 1.1 已验证环境

| 项目 | 要求 / 实测事实 |
|---|---|
| Python | **3.12**（实测 CPython 3.12.1）；标准库 `sqlite3`，无需数据库服务 |
| 操作系统 | 验证环境为 Windows 11（10.0.22631）；Linux/macOS 未在本阶段实测。README 命令以 PowerShell 为例，bash 等价用法见 README §2。未提供 Docker/容器/系统服务单元文件 |
| 依赖 | 直接依赖精确固定：fastapi 0.115.6、uvicorn 0.34.0、pydantic 2.10.4、PyYAML 6.0.2、jsonschema 4.23.0、Jinja2 3.1.4；开发/测试另需 pytest 8.3.4、httpx 0.28.1（`requirements-dev.txt`） |
| 传递依赖 | 无提交进仓库的哈希锁文件；实测 `.venv` 的 19 个传递包快照见 `docs/evidence/release-candidate-requirements.lock.txt`（**无哈希**，属证据快照，非可复现安装锁）。需补齐时见 `RC-BLOCK-02` |
| 外部服务 | **无**：不需要 Redis、消息队列、外部数据库、外部模型、OCR 或监控服务；产品代码与脚本无网络客户端导入、无通配地址绑定 |
| 运行端口 | 仅由启动命令显式指定；推荐并验证为 `127.0.0.1:8000`（本机回环） |
| 资源/性能 | 本阶段**未做**正式容量/性能/并发压测，不承诺 GPU 吞吐、节点数、P95 或生产性能满足；SQLite 单文件、单进程、单用户本机定位 |

### 1.2 安装依赖的两种方式与当前阻塞

在项目根目录（包含 `app/` 的目录）执行：

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

- **从零联网安装（blocked，待批准）**：当前环境离线，未执行上述联网安装；`RC-BLOCK-01`。如果部署环境能访问经批准的包索引或离线 wheelhouse，请先完成审批，再按上述命令安装，并补做"全新 venv 从零安装 → `pip check` → 全量回归 → 发布验证脚本"的证据。
- **离线环境（本阶段实际验证方式）**：从已具备固定版本依赖的环境把 site-packages 离线重定位到全新 venv，实测 `pip check` 干净、8 个直接依赖可导入且版本正确、`pip freeze` 与实测环境一致；这不是通用的跨机离线安装方案，跨机部署需要离线 wheelhouse（`RC-BLOCK-02`）。
- 不要为了"跑起来"临时升级/降级依赖或引入 LLM/云 SDK；依赖变化会改变发布输入摘要，必须重跑发布验证并更新证据。

---

## 2. 配置、目录与数据

### 2.1 环境变量（产品仅读取这 3 个）

配置由 `app/core/config.py` 读取，未发现隐藏环境依赖（发布验证剥离了 `PYTHONPATH`、代理、`PIP_*` 等变量）：

| 环境变量 | 默认值 | 行为 |
|---|---|---|
| `RAG_PLANNER_DB_PATH` | `data/rag_planner.sqlite3` | SQLite 文件路径。相对路径相对**项目根目录**解析（不是当前工作目录）；绝对路径原样使用；`~` 展开；空白视为未设置 |
| `RAG_PLANNER_LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING`（`WARN` 等价）/ `ERROR` / `CRITICAL`，大小写不敏感；非法值回退 `INFO` |
| `RAG_PLANNER_ENV` | `development` | 部署环境标签，规范化为小写；**仅标识**，不改变服务行为、不开启/关闭任何功能 |

```powershell
$env:RAG_PLANNER_DB_PATH = Join-Path $env:TEMP "rag_planner_pilot.sqlite3"
$env:RAG_PLANNER_LOG_LEVEL = "INFO"
$env:RAG_PLANNER_ENV = "pilot"
```

- 生产/试点数据目录不要使用 `tests/fixtures/`；正式 `catalogs/` 仍为空（无价格/硬件条目），因此默认数据下成本与资源需求保持 `unknown`、示例流程可能得到 `no_suitable_solution`，这是**预期的保守结论**，不是崩溃。
- `tests/fixtures/stage6/test_only_catalogs/` 与演示脚本中的价格数据**仅用于测试/演示**，导出会带 `test_only` 标记，禁止当作真实报价或导入正式决策。

### 2.2 数据与产物位置

| 位置 | 内容 | 运维要点 |
|---|---|---|
| 项目根目录 `data/rag_planner.sqlite3`（或 `RAG_PLANNER_DB_PATH`） | 12 张业务表（画像、推荐、向导、文档分析、报告与六类快照、PoC 运行/观测/聚合/事件/无效样本/校准） | 默认被 `.gitignore` 忽略；**属于企业敏感数据**；无内置加密；由操作系统文件权限保护 |
| 标准错误 `stderr` | 应用日志（`rag_planner`、`rag_planner.request`） | 无 `FileHandler`、无日志轮转，不写日志文件到项目目录；由启动方/服务管理器负责采集与保留 |
| HTTP 响应 | JSON/HTML 报告与 sidecar 清单 | **不落盘**到项目目录，由调用方保存；响应带 `Cache-Control: no-store`；保存后的报告同样含企业输入与规划数据，需按敏感文件管理 |
| 操作系统临时目录 | `docs/demo_stage6.py`、`docs/demo_stage7.py`、测试与发布验证脚本的临时库/临时目录 | 不会污染项目 `data/`；演示只使用临时目录与 test-only 价格夹具 |
| 版本化数据文件 | `catalogs/`、`architectures/`、`rules/`、`cases/`、`contracts/` | 变更会改变目录快照/规则版本/推荐与报告追溯；须走评审与版本升级，不得为 demo 改正式价格目录 |

### 2.3 数据库表（12 张，Schema `1.0.0`）

`python -m app.db.init_db` 幂等创建；阶段 8 **未改变数据库 Schema**，阶段 7 的库可直接复用：

- 输入与推荐：`company_profiles`、`recommendations`、`wizard_drafts`、`wizard_snapshots`、`document_analysis_records`
- 报告：`reports`、`report_snapshots`（`kind` 允许 `input`/`rule`/`catalog`/`price`/`formula`/`calculation`，校准生成的新报告另追加 `calibration`）
- PoC：`benchmark_runs`、`benchmark_observations`、`benchmark_run_aggregates`、`benchmark_invalid_samples`、`benchmark_run_events`；校准版本记录写入只追加的 `benchmark_calibration_versions`（在首次应用合格校准时创建；仅执行 `init_db` 的空库实测为 12 张表）
- 快照/原始记录/报告/校准记录按契约不可覆盖或不可变（触发器/只追加/幂等保存）；不要用 SQL 手工改写这些表，否则读取会 fail-closed 或导致复算不一致。
- 数据库文件不包含内置备份/自动清理/归档/删除接口；不可变历史会持续增长，容量规划与保留策略由企业运维负责（本阶段未提供归档工具，已列入下一轮迭代关注范围，以最终下一轮清单为准）。

---

## 3. 初始化与首次部署

在项目根目录执行（解释器使用 `.\.venv\Scripts\python.exe` 或已激活的 `python`）：

```powershell
# 1) 显式初始化（幂等；自动创建父目录；stdout 只打印解析后的数据库绝对路径）
.\.venv\Scripts\python.exe -m app.db.init_db

# 2) 可选但推荐：契约与模型一致性检查（退出码 0 才继续）
.\.venv\Scripts\python.exe scripts\export_contracts.py --contract all --check

# 3) 可选但推荐：全量回归（离线；使用临时数据库）
.\.venv\Scripts\python.exe -m pytest -q

# 4) 启动服务（只监听本机回环；关闭 uvicorn 默认访问日志，避免其中含查询串）
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log

# 5) 另开终端做健康检查
curl.exe -sS http://127.0.0.1:8000/healthz
```

- `/healthz` 预期 HTTP 200、`Content-Type: application/json`，响应体：

  ```json
  {"status":"ok","app_version":"0.1.0","schema_version":"1.0.0"}
  ```

  响应头含 `X-Request-ID`；可选安全格式 `X-Request-ID` 会沿用，否则服务端生成。
- 服务启动时 FastAPI lifespan 会自动执行同样的幂等初始化；显式 `init_db` 不是启动前提，但推荐在首次部署或排查数据库位置问题时执行。
- 打开 `http://127.0.0.1:8000/wizard` 进入八步向导（`GET /` 307 跳转到 `/wizard`）；只读 PoC 页面为 `/benchmarks`。`/docs`、`/redoc`、`/openapi.json` 已关闭，返回统一 JSON 404（预期行为）。
- 发布候选一键离线验证（可选；会创建干净副本/新 venv/临时库，不改工作区 `app/`、`tests/`、`data/`，不联网）：

  ```powershell
  .\.venv\Scripts\python.exe -X utf8 scripts\verify_release_candidate.py --output docs\evidence\release-candidate-run.json
  ```

  退出码 `0` 全部检查通过，`1` 有检查失败（失败项见输出 JSON）。脚本较慢（含全量回归）；仅想快速自检可加 `--skip-pytest --skip-demos`，但该结果不能替代完整发布验证。
- 停止服务：前台运行用 `Ctrl+C`；若由进程管理器启动，按该管理器的停止流程操作。没有内置守护/自动重启/多实例编排。

### 3.1 发布候选冻结信息

- git HEAD `521e548d53f7534feff1dd6735c9807420f2b3b2`；工作树含阶段 1–8 增量（未提交）
- `release_input_digest`：`sha256:53ce0fdb96689f65e1135f872c94eb5dfb3efae8a7b72d25d945dd27cec8a8b0`（t18 在 README 冻结后刷新，`generated_at 2026-12-16T08:03:51.838239+00:00`、干净副本 279 文件、全量 2118 passed/167.66s；覆盖 `app/`、`architectures/`、`catalogs/`、`cases/`、`contracts/`、`examples/`、`rules/`、`scripts/`、`tests/`、`tools/` 与 `.gitignore`、`README.md`、`pyproject.toml`、`requirements*` 等；**README 已由 t17 定稿冻结（sha256 e76b11d6…，1150 行），docs/ 不计入摘要但计入干净副本文件数；任何一处被测输入变更都会改变摘要，须重跑验证脚本刷新证据**；t13 的 `5b7e259f…`/278 文件/183.33s 与 t6 旧摘要 `48abe4a7…`/271/188.87s 仅作历史）
- 阶段 8 相对阶段 7 的产品代码增量仅 3 处（不改变对外契约/口径）：`tools/document_analyzer/office_parser.py:112` 拒绝 UTF-16/32 编码 DTD 绕过；`app/services/report_store.py` 收窄报告存储层静默异常回退并移除新鲜度/过期判定的 `except Exception` 降级；`app/cli/recompute.py` 数据库不可用/损坏时返回显式 `storage_error`/`io_error`、退出码 2、stdout 为空。详见 `release-candidate.md` §1 与各证据文档。
- 本文件与新增文档属于 `docs/`，按 `scripts/verify_release_candidate.py` 不计入 `release_input_digest`，但会随干净副本复制并计入文件数（t18 在 README 冻结后为 279 文件，含 `docs/evidence/independent-review.md`；t13 的 278 与 t6 的 271 仅作历史）。

---

## 4. 升级（版本更新/增量部署）

本版本**没有版本化数据库迁移框架**；升级前必须备份并评估变更范围。

1. **公告并停止服务**：确认没有正在进行的向导提交/报告生成。SQLite 单文件，不要在服务写入时直接复制数据库文件。
2. **备份**：按 §7 备份数据库（保留时间戳与版本信息）并记录当前代码/依赖状态（`git rev-parse HEAD`、候选摘要、`pip freeze`）。
3. **部署新代码**：替换应用代码与文档；`data/` 下的业务数据库不在代码包内，禁止用代码包覆盖生产 `data/`。
4. **依赖**：如新版本调整依赖，必须在获批的联网/离线 wheelhouse 条件下安装并执行 `pip check` 与全量回归；本候选未新增/升级第三方依赖。
5. **数据库结构**：在项目根目录执行：

   ```powershell
   .\.venv\Scripts\python.exe -m app.db.init_db
   ```

   - 幂等：`CREATE TABLE IF NOT EXISTS`，不删表、不丢数据；已有数据保留；输出解析后的绝对路径。
   - 数据库 Schema 自阶段 6 起为 `1.0.0`，阶段 7/8 复用同一 Schema；本次升级无需额外迁移。README 记录旧库的 `report_snapshots.kind` CHECK 约束会自动迁移为 6 类；其他不兼容变更不做破坏性自动迁移。
6. **升级前检查**：`scripts/export_contracts.py --contract all --check`（退出码 0）、全量 `pytest -q`、按需运行 `docs/demo_stage6.py` / `docs/demo_stage7.py`（仅临时库 + test-only 夹具）。
7. **启动并验证**：启动服务 → `/healthz` 返回 `0.1.0`/`1.0.0` → 用只读请求验证既有数据（如读取已知企业画像或报告；不要为冒烟而改写既有快照）→ 查看 stderr 日志无异常/无敏感信息。
8. **升级后补做**：重跑发布验证脚本并更新证据；填写变更记录；通知试点用户新版本与已知限制。

**不兼容变更处理**：若未来 Schema 版本不兼容，不执行破坏性自动迁移；按"备份 → 新建数据库 → 经批准的导出/导入必要数据"处理，并在后续迭代补充显式迁移工具。禁止直接编辑 SQLite 修改 Schema 或快照内容。

---

## 5. 回滚

以 [`release-candidate.md`](release-candidate.md) §8 为准，操作要点：

1. **停止服务**。
2. **代码回滚**：
   - 回退到候选基线：`git checkout 521e548d53f7534feff1dd6735c9807420f2b3b2 -- .`（或恢复冻结时的源码归档）。**注意**：该命令会丢弃工作树中阶段 1–8 的未提交增量，执行前先备份当前工作树与数据。
   - 不建议仅回退阶段 8 三处加固补丁（会重新暴露 UTF-16/32 DTD 绕过、报告存储层静默降级、复算 CLI 未捕获数据库异常），如确需回退必须同步还原对应新增测试并重新评估风险。
3. **数据库回滚**：阶段 8 无 Schema 变更；如需回退数据，用升级前备份覆盖回 `RAG_PLANNER_DB_PATH` 指向的文件，再执行 `python -m app.db.init_db`（幂等，不删除已有表）。回滚不会自动撤销升级后新增的业务行，必须用备份恢复。
4. **依赖回滚**：本候选未升级/新增依赖，无需依赖回滚；若批准后新增了锁文件/wheelhouse，删除新增文件即可。
5. **回滚后验证**：`python -m app.db.init_db` 正常输出路径 → `python -m pytest -q` 全量通过（或至少相关回归）→ 启动并检查 `/healthz` → 读取关键报告确认可用 → 重跑发布验证生成新的运行记录。

回滚必须保持备份与日志中的企业数据不出内网；不要将回滚备份上传到外部服务。

---

## 6. 日志与健康检查

### 6.1 日志行为

- 使用标准库 `logging`；应用日志记录器 `rag_planner`，请求日志 `rag_planner.request`；输出到 **stderr**（`StreamHandler`），无 `FileHandler`、无日志轮转/压缩/集中采集组件。
- 应用请求日志只记录元数据：`method`、`path`（**不含查询串**；注意包含 URL 路径本身，路径参数可能出现在其中）、`status`、`duration_ms`、`trace_id`。
- **不记录**：请求体、查询串、请求头、企业别名、项目名称、用户输入文本、文档正文、密钥/Cookie 值。
- 启动命令带 `--no-access-log` 关闭 uvicorn 默认访问日志（其请求行会包含 `path?query`）；若自行移除，uvicorn 会额外输出请求行。仍建议保持该参数。
- 未捕获异常返回 HTTP `500`、`code=internal_error`、固定文案 `Internal server error.`、`details=null`；堆栈只写服务端日志，可结合响应/日志中的 `trace_id` 定位。
- 日志级别由 `RAG_PLANNER_LOG_LEVEL` 控制；由于无文件日志，请由启动终端、服务管理器或企业日志采集设施负责保留与访问控制（本版本**未内置**日志脱敏以外的采集组件，也无外部监控/审计服务集成）。
- 503/500 等异常日志同样不得人工补写企业内容；排查问题时不要将请求体或样本原文粘贴到外部工单。

### 6.2 健康检查与运行巡检

| 检查 | 方法 | 预期 |
|---|---|---|
| 存活 | `curl.exe -sS http://127.0.0.1:8000/healthz` | 200，`{"status":"ok","app_version":"0.1.0","schema_version":"1.0.0"}` |
| 响应跟踪 | 查看响应头 `X-Request-ID` | 存在；与错误体 `error.trace_id`/日志 `trace_id` 对应 |
| 向导页面 | 浏览器打开 `http://127.0.0.1:8000/wizard` | 200 HTML；`/` 307 到 `/wizard` |
| 文档端点关闭 | `GET /docs`、`/redoc`、`/openapi.json` | 统一 JSON 404（`code=not_found`），非故障 |
| 数据库位置 | `python -m app.db.init_db` | 只输出解析后的数据库绝对路径；幂等；不清空数据 |
| 契约一致 | `python scripts/export_contracts.py --contract all --check` | 退出码 0 |
| 报告存储可读 | 读取既有报告或报告列表 | 正常返回；快照缺失/损坏或存储读取失败时 **fail-closed**（见 §9） |
| 日志 | 服务终端 stderr | 无异常堆栈、无敏感内容；仅元数据行 |

本版本**没有**指标端点（Prometheus 等）、后台任务监控、外部监控/审计外发组件；不要声称已有集中监控。巡检频率、保存周期与告警由企业运维制度决定。

---

## 7. 备份、恢复与数据维护

### 7.1 备份

1. 停止服务（保证没有写入；本版本未启用 WAL 配置，但不要把"服务运行中复制"当可靠备份）。
2. 复制 `RAG_PLANNER_DB_PATH` 指向的 SQLite 文件到受控备份目录（项目目录之外、访问权限受控、离线介质优先）。
3. 建议同时记录：备份时间、应用版本、契约/Schema 版本、`release_input_digest`（如仍对应候选冻结）、文件大小与 SHA-256。
4. 备份文件包含企业画像输入、推荐/报告、PoC 记录等敏感内容；**无内置加密/密钥管理**，必须依赖企业磁盘加密与访问控制；不要提交到 Git、不要发给外部。
5. 保留策略、离线保存周期、恢复演练频率由企业数据负责人按内部制度确定；本工具不自动管理版本或清理。

### 7.2 恢复

1. 停止服务。
2. 保留当前数据库（如改名或另存）以取证/回退。
3. 将备份文件复制回 `RAG_PLANNER_DB_PATH` 指向的位置。
4. 执行 `python -m app.db.init_db`（补齐缺失表、幂等；不会删除列/表）。
5. 启动服务，检查 `/healthz`、读取关键画像/推荐/报告；对报告运行固定复算 CLI 验证快照一致（见 §8）。
6. 若备份来自不同 Schema 版本且不兼容：不要在旧库上直接启动；使用匹配版本或按 §4 的不兼容变更流程处理。

### 7.3 重置与清理（仅限开发库或经批准的清空操作）

- 重置本地库：停止服务 → 备份或改名 `data/rag_planner.sqlite3` → 重新执行 `python -m app.db.init_db`；或通过 `RAG_PLANNER_DB_PATH` 指向新的数据库路径。
- 不要直接编辑数据库行来"清理"：不可变记录由触发器/只追加逻辑保护，篡改会导致 fail-closed 或复算 `mismatched`；读取失败可能表现为 `500 internal_error`。
- 本版本没有删除/归档/保留期 API；`document_analysis_records`、报告与快照、PoC 原始记录均不可变追加。旧报告只在新输入出现后标记 `stale`，不删除、不覆盖。
- 清理测试/演示产物与临时库不属于生产数据；但删除任何文件前核实绝对路径，避免误删 `data/` 或备份。

---

## 8. 安全与合规边界（部署方必须知悉）

- **仅本地试点定位**：无认证、授权、HTTPS、限流、CSRF 防护；默认且推荐只绑定 `127.0.0.1`，**不得**直接暴露到公网、不可信网络或多人共享环境。若企业有此类需求，应由企业按自身架构补齐反向代理/身份认证/网络隔离等控制，并重新评估；本候选不提供这些能力。
- **默认零外调**：产品代码、离线文档分析器与默认 PoC 模拟探针不发起外部网络/大模型/云服务调用；测试与端到端演练用 `offline_guard` 验证外调尝试为 0（只放行回环本地 IPC）。外部真实 PoC 适配器默认禁用、CLI 不注入 transport（`adapter_not_configured`），且本阶段**未接入**任何真实外部服务。
- **数据出域由输入边界驱动但需人工确认**：`security` 中四个出域字段（`raw_documents_egress_allowed`、`retrieval_chunks_egress_allowed`、`user_query_egress_allowed`、`model_output_egress_allowed`）分别为三态；`unknown` 永不视为允许，公共 API/外部服务在未允许时被排除或阻断（`blocked`）；区域限制、成本偏好、错误风险、优先级排序都不能抵消硬约束。本地处理授权不替代外部分析授权；外部监控/OCR 组件当前不在架构中，不默认可上传。
- **日志与错误最小化**：见 §6.1。已知契约观察（不阻塞，但部署方应知悉）：`404 company_profile_not_found` 按既有契约回显调用方传入的 `profile_trace_id`；应用请求日志记录 URL path（可能含路径参数）；请求体大小/嵌套深度上限当前只覆盖**向导写路径**（1,000,000 字节 / 32 层），非向导 API 无全局 413 上限（超大请求最终由 Schema 校验拒绝，错误响应受限）。不要将敏感值放入 URL 路径或 trace id。
- **HTML/报告与文件安全**：向导页面自动转义 + 前端 `textContent`；报告 HTML 全转义、CSP `default-src 'none'`、无脚本/外部资源；JSON 导出为纯 Report JSON；文档分析器只读、拒绝路径穿越/符号链接/junction/输出在输入目录内，拒绝 OOXML DTD/XXE 并近阶段修复 UTF-16/32 DTD 绕过，宏不执行、公式不求值，失败/加密/损坏文件单独计数、不按 0。说明：注入与页面安全为 HTTP/静态与测试层验证，**未做真实浏览器 DOM/CSP 执行验证**（见 `docs/evidence/injection-file-api.md`）。
- **不可变与 fail-closed**：快照、报告、PoC 记录只追加/不可改；报告存储读取失败或新鲜度查询异常不再静默回退，返回可追踪的 `500 internal_error`（`docs/evidence/reliability.md` 第 11/12 节）；复算 CLI 在数据库不可用/损坏时返回显式 `storage_error`/`io_error`、退出码 2。
- **合规表述边界**：系统输出（含报告、HTML、演示与本文档）不构成合规认证、等级保护/安全评估结论、数据"一定安全"的保证、性能满足生产的承诺，也不构成采购决策；推荐不是采购决策。合规、数据边界与适用性结论需企业安全/法务与业务负责人基于真实事实人工确认。当前人工确认项（验收矩阵 `ACC-INPUT-007`、`ACC-COMP-001/002/003`）均为 `pending`，未伪造签名或批准记录；`NA-001`~`NA-006` 仍为 `pending_user_confirmation`。
- **外部服务授权**：若未来接入外部模型/OCR/PoC 探针，必须由企业按内部流程书面授权（授权人、授权引用、网络/端点许可），并核对数据出域边界；本系统不替企业授予授权，也不接受伪造的授权字段。试点中只能在**企业已批准的**数据与授权范围内操作，见 [`pilot-operation-guide.md`](pilot-operation-guide.md) §5。

---

## 9. 常见问题（运维向）

- **`No module named pytest` / `No module named app`**：使用 `.\.venv\Scripts\python.exe`，并在项目根目录（包含 `app/`）执行。
- **端口被占用**：换端口，例如 `--port 8001`；健康检查地址同步修改。
- **访问 `/docs` 返回 404**：预期行为，文档端点已关闭；接口说明以 README 第 5 节与第 8 节、`docs/stage6-contracts.md`、`docs/stage7-contracts.md` 为准。
- **不知道数据库在哪里**：执行 `python -m app.db.init_db`，只打印解析后的绝对路径；检查 `RAG_PLANNER_DB_PATH`。相对路径按项目根目录解析，不是当前目录。
- **成本为 `unknown` / 金额 `null` / 结果 `no_suitable_solution`**：正式 `catalogs/pricing.yaml`、`hardware.yaml` 仍无条目，缺价格/数量/汇率等输入时保持 `unknown`（不是 0，也不是免费）；这是保守结论，不是故障。不要为"让结果好看"改正式目录或引入 test-only 价格。需要生成具体方案时，由企业提供经批准的正式目录数据并走版本化变更。
- **报告下载/清单返回 `409 report_stale`**：生成后已有更新输入快照；默认不得冒充最新。如确需归档旧版，显式 `allow_stale=true`（响应头仍声明 `X-Report-Stale: true`/`X-Report-Freshness: stale`），或基于新输入重新生成报告。`GET /api/v1/reports` 默认排除 stale，用 `include_stale=true` 查看。
- **复算 CLI 退出码**：`0` = `matched`；`1` = `mismatched`（差异见 `differences`）；`2` = 错误，stderr 输出 JSON，错误码包括 `report_not_found`、`snapshot_missing`、`snapshot_invalid`、`recompute_failed`、`invalid_arguments`，以及阶段 8 新增的数据库不可用/IO 错误 `storage_error`、`io_error`（stdout 为空）。确认 `--db-path` 指向保存该报告的同一 SQLite。不要用当前目录/价格重新生成来"修复"复算差异。
- **报告读取/列表/下载返回 `500 internal_error`**：可能是报告存储或快照/freshness 读取异常（fail-closed，不再静默返回陈旧/空结果）；用响应体 `error.trace_id` 对照服务端 stderr 日志定位存储/磁盘/权限问题，并从备份恢复；不要改库绕过。
- **报告/导出为何带 `test_only`**：价格来自 `tests/fixtures/stage6/test_only_catalogs/` 夹具，不是正式报价；不得用于生产决策。
- **向导提交 409/413/422**：`wizard_revision_conflict`（草稿被更新，重新加载）；`wizard_draft_blocked`（硬冲突，不能生成）；`wizard_draft_incomplete`（缺失/待确认未完成）；`wizard_recommendation_stale`（有新输入，重新提交）；`413 payload_too_large`（向导写请求 > 1,000,000 字节）；`422`（嵌套超 32 层或校验失败）。详见 README 第 12 节。
- **分析器退出码非 0**：`2` 参数/配置/路径拒绝（如 `path_traversal_rejected`、`symlink_directory_rejected`、`output_inside_input_directory`、`output_overlaps_input_file`、`invalid_setting`）；`3` 输出写入失败；`1` 内部错误。源文件不会被修改。
- **验收矩阵校验**：

  ```powershell
  .\.venv\Scripts\python.exe scripts\validate_acceptance_matrix.py --matrix docs\acceptance-matrix.yaml
  ```

  校验 YAML 可解析、条目字段齐全、ID 唯一、需求来源行号在文档行数范围内等；`--write-summary` 可写 JSON 摘要；`--require-initial` 仅用于校验初始基线（全部 `pending`），t8 回填后不再使用。退出码非 0 时按输出错误修正矩阵，不要把未执行项改成 `passed`。
- **发布验证脚本退出码 1 / 想缩短验证**：查看 `--output` JSON 中 `failed_checks`；常见原因是源码/测试/README 与冻结摘要不一致（`release_input_digest` 变化）或并发修改工作区；恢复一致后完整重跑。`--skip-pytest --skip-demos` 仅开发自检，不能作为发布证据。
- **RC-BLOCK-01/02 未关闭**：等待用户批准联网访问或提供离线 wheelhouse；在此之前不得宣称"从零安装已验证"或"依赖已完整锁定哈希"。当前证据以 site-packages 离线重定位 + 19 包无哈希 freeze 快照为准。
- **全量测试耗时/计数**：阶段 8 干净副本最新全量基线为 **2118 passed, 1 warning（167.66s，t18 在 README 冻结后干净副本 279 文件）**，warning 为第三方 starlette/anyio 弃用提示；t13 的 183.33s / 278 文件、t6 首轮 188.87s / 271 文件与 t10 独立复核连续两次 2118 passed（162.50s / 159.15s）均为历史/复核节点；工作区较早节点出现 2055/2059/2113 等计数是增量先后记录，不是回归。若出现零星瞬时时序失败，先单独重跑确认并保留证据；不要删除/放宽测试使计数"变绿"。
- **可选 LLM 解释器、真实外部探针、真实企业试点**：当前**未实现/未接入/未开展**。可选 LLM 解释器（`NA-001`）、真实外部探针（`NA-005`）等 6 项候选均为 `pending_user_confirmation`，不得擅自标为 `not_applicable`；真实企业试点因缺人员、真实脱敏数据与许可处于 blocked，不得用内部演练冒充企业验收（见 `docs/evidence/e2e-drills.md` §4.3）。
- **磁盘写满/真实 ENOSPC**：未复现；已用 SQLite 写失败注入与不可打开数据库等价覆盖关键路径（`docs/evidence/reliability.md`）。生产部署仍应监控磁盘余量并保留备份空间。
- **报告摘要跨轮不同**：报告 `created_at` 为墙钟时间并进入 `report_digest`/导出字节，因此两次全新生成的原始摘要可能不同；判定可复现性用"规范化 `created_at` 的正文摘要 + 相同 `report_id` + 固定复算 `matched`"，复算忽略字段仅 `$.created_at`，不掩盖其他差异。

---

## 10. 关联文档与证据索引

| 文档 | 内容 |
|---|---|
| [`release-candidate.md`](release-candidate.md) | 发布候选版本、依赖阻塞、初始化/迁移/回滚、验证摘要与复现步骤 |
| [`evidence/release-candidate.md`](evidence/release-candidate.md) | 37 项离线检查、两轮端到端流程与复算、静态审计、失败尝试记录 |
| [`evidence/release-candidate-run.json`](evidence/release-candidate-run.json) | 机读运行记录 |
| [`evidence/privacy-boundary.md`](evidence/privacy-boundary.md) | 数据出域、ACL/风险硬约束、零外调、日志最小化（54 用例） |
| [`evidence/injection-file-api.md`](evidence/injection-file-api.md) | HTML/报告注入、文件与文档安全、API 输入与错误（29 用例 + 3 负控） |
| [`evidence/reliability.md`](evidence/reliability.md) | 故障注入、异常不静默成功、REL-01/02/03 修复与残余风险 |
| [`evidence/e2e-drills.md`](evidence/e2e-drills.md) | 5 条脱敏演练路径、trace/run id、blocked 项 |
| [`acceptance-matrix.yaml`](acceptance-matrix.yaml) / [`acceptance-matrix.summary.json`](acceptance-matrix.summary.json) | 61 项验收矩阵与机器可读摘要（v1.1.0：55 passed / 5 pending / 1 blocked / 0 failed / 0 not_applicable；1 blocked 为 `ACC-OPS-002`/`RC-BLOCK-01/02`；t20 第三轮独立复核 verdict=pass、t14 收口：`ACC-OPS-005` passed、`DOC-BLOCK-01` 关闭；4 项人工确认 pending、6 项 NA 候选待确认） |
| [`pilot-operation-guide.md`](pilot-operation-guide.md) | 试点操作从新建项目到报告、样本脱敏、PoC 与人工确认 |
| [`acceptance-report.md`](acceptance-report.md) / [`human-acceptance-checklist.md`](human-acceptance-checklist.md) / [`next-iteration-backlog.md`](next-iteration-backlog.md) | 阶段 8 首版验收报告、人工确认清单与下一轮迭代清单（阶段 8 交付文档） |

> 本文档中的系统验证结果来自离线测试与脱敏演练，只证明"在所述条件下系统行为符合契约"；不等于企业数据一定安全、生产性能达标或合规认证。
