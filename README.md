# RAG Planner

RAG Planner 是一个**契约优先、规则驱动**的 RAG 部署方案规划工具（MVP）。当前版本提供可运行的后端骨架、企业画像（CompanyProfile）快照的保存与读取接口、基于已保存画像的确定性推荐生成/读取/trace 接口、阶段 4 的八步企业录入向导、阶段 5 的离线本地文档分析器与第 7 步画像导入、阶段 6 的成本复算、偏好软评分与三档方案、HTML/JSON 报告导出、固定 CLI 复算与向导结果页展示、阶段 7 的 PoC 协议/指标/校准闭环，以及阶段 8 的安全/异常测试、端到端脱敏演练、发布候选与验收矩阵/交付文档，形成草稿→不可变快照→负载换算→可追溯推荐→成本/评分/报告→固定复算（→可追溯 PoC 校准）的闭环：

- 统一 JSON 错误响应、请求跟踪号 `X-Request-ID`、隐私最小化的请求日志；
- 基于 Pydantic 的 `CompanyProfile` 运行时校验、JSON Schema 契约与规则化输入评估（`InputAssessment`）；
- SQLite 持久化 `company_profiles` 快照（`ready` / `blocked` 均可保存，重复 `trace_id` 不覆盖）；
- 确定性规则求值、四套架构候选构建、硬约束过滤、能力补齐、三档方案 / 无合适方案选择与可追溯 `RecommendationTrace`；阶段 6 在不改变阶段 3 行为的前提下接入确定性成本引擎（不可变成本快照、区间/年化/单位任务、币种换算、未知不按 0）与偏好软评分（版本化权重、未知保持 unknown、硬约束不可抵消）；不调用大模型、不读取文档正文；正式价格目录仍为空，未配置价格时成本保持 `unknown`；
- SQLite 持久化 `recommendations`（推荐 JSON、完整 trace、输入 `trace_id`、规则/架构/目录版本派生关系）；同一画像快照重复生成返回完全一致结果，保存幂等；
- 版本化基础数据：3 个目录（模型、硬件、价格；初始为空，不编造性能/价格数据）、4 套架构模板、15 条约束、3 条策略与 4 条推荐规则、确定性初始 CatalogSnapshot，以及加载/快照/引用校验；
- Recommendation 与 Report 输出契约（含四类追溯快照、成本 `unknown` 语义、同源 JSON Schema）；
- 10 个标准企业案例（11 个变体）的定义/期望结果、加载器与交叉校验测试；
- 阶段 4 八步录入向导（`/wizard` 页面，原生 JS，无前端框架）：草稿创建/保存/刷新恢复、分步与整体校验、结构化分析结果导入与确认、提交时生成不可变输入快照、业务负载与文档规模换算结果，以及绑定快照与规则/架构/目录版本的推荐展示（三档、未生成原因与解锁条件、排除项、风险、置信度、追溯、blocked 硬冲突、unknown 待确认、无合适方案）；
- 独立、纯函数、可单测的业务负载与文档规模换算服务（`app/services/workload_profiling.py`）：区间输入、区间/显式 `unknown` 输出，版本化峰值系数表与换算假设，不调用大模型、不做 GPU 吞吐或节点数承诺；
- 阶段 5 本地文档分析器（纯标准库、离线只读 CLI）与第 7 步画像接入：只读发现与分层抽样、PDF/OOXML/文本/HTML/图片格式与内容检测、固定参数试验分块、全量区间外推，输出 `DocumentProfile` 统计 JSON；导入后新增不可变分析记录与草稿输入版本，在 `workload_profile.document_analysis` 输出 `source=extrapolated` 的分块/Token/存储区间，旧快照与旧推荐标记 stale（见 4.7 节）；
- 阶段 6 成本/评分/报告/复算：确定性成本引擎（`app/services/cost_engine.py`，一次性/月度/年度/单位任务、上下限区间、本地采购/既有资源机会成本/云 API/混合、跨币种换算、硬/软预算判定、缺失项与 `unknown`）；偏好权重映射与四维软评分（`app/services/scoring_engine.py`）；按档位目标排序的三档选择（不复制方案、不放松硬约束）；`Report` 生成与 JSON/HTML 导出（HTML 全转义、CSP、估算与实测标识）、报告持久化与快照（input/rule/catalog/price/formula/calculation）、过期报告标记；固定 CLI 复算（`python -m app.cli.recompute`，逐字段比较并显式列出差异）；`/api/v1/reports` 生成/读取/下载/清单接口；向导结果页展示三档对比、成本/评分依据、待确认与下载入口（见 4.8 节、`docs/demo-stage6.md`）；
- pytest 单元、契约、标准案例与端到端测试。
- 阶段 8 安全与试点验收增量（不改变既有契约/口径）：新增 `tests/security/` 83 项离线安全用例（隐私/数据边界 54 + 注入/文件/API 29）、`tests/drills/` 5 条端到端脱敏演练、`tests/unit/test_reliability.py` 6 项可靠性与故障注入测试、`tests/unit/test_report_store_failclosed.py` 9 项报告存储 fail-closed 回归；最小修复 3 处（OOXML UTF-16/32 DTD 绕过、报告存储/新鲜度静默降级、复算 CLI 数据库异常退出码）；提供验收矩阵与校验脚本、发布候选说明与 37/37 项离线可复现性验证、部署运维与试点操作指南，以及安全/演练/发布证据文档；验收矩阵、人工确认与迭代清单的当前状态以 `docs/` 下对应文件为准（见第 13 节）。

技术栈固定为 **Python 3.12 + FastAPI + Pydantic + SQLite + YAML/JSON + pytest**，向导页面使用 **Jinja2 模板 + 原生 JavaScript/CSS**（无前端框架、无 Node 构建链）。本版本不调用任何外部大模型、云服务或网络接口。

> 当前可运行 API 含 `/healthz`、企业画像快照接口、确定性推荐接口（`POST /api/v1/recommendations`、`GET /api/v1/recommendations/{id}`、`GET /api/v1/recommendations/{id}/trace`）、阶段 4/5 向导接口（`/api/v1/wizard/...`，含第 7 步文档画像导入/列表/详情，见 4.6、4.7 节）与阶段 6 报告接口（`POST/GET /api/v1/reports`、`GET /api/v1/reports/{id}`、`GET /api/v1/reports/{id}/download`、`GET /api/v1/reports/{id}/manifest`，见 4.8 节）；页面为 `/wizard` 与 `/wizard/{draft_id}`，结果页已增量展示阶段 6 的三档对比、成本/评分、待确认、溯源与下载。正式 `catalogs/` 仍不含任何价格/硬件条目，因此生产环境（默认目录、非 test-only 夹具）下成本与 GPU 资源需求保持 `unknown`；test-only 价格夹具只用于测试与 `docs/demo_stage6.py` 演示。推荐与报告不调用任何大模型、不读取文档正文；阶段 5 的文档分析只做离线统计与试验分块，不执行 OCR、外部模型或云文档解析；自动压测、正式成本数据与 LLM 解释不在本期范围内。

> 阶段 8 不新增产品功能或改变既有需求/契约口径，只做安全与可靠性加固、补充测试与演练证据、发布候选验证和验收文档；默认仍零外调、仅本机 `127.0.0.1` 使用、无认证/限流/HTTPS。试点操作与人工确认边界见 [`docs/pilot-operation-guide.md`](docs/pilot-operation-guide.md)，部署运维见 [`docs/deployment-operations.md`](docs/deployment-operations.md)。

## 1. 环境要求

- Python 3.12（本机验证版本：CPython 3.12.1）
- 操作系统无关；以下命令以 PowerShell（Windows）为例，bash 用法等价
- 数据库使用 Python 标准库 `sqlite3`，无需安装数据库服务

直接依赖均锁定精确版本（`==`）：

| 依赖 | 版本 | 用途 |
| --- | --- | --- |
| fastapi | 0.115.6 | HTTP API 框架 |
| uvicorn | 0.34.0 | ASGI 服务器 |
| pydantic | 2.10.4 | 运行时数据校验与契约模型 |
| PyYAML | 6.0.2 | YAML 基础数据读取 |
| jsonschema | 4.23.0 | JSON Schema 校验 |
| Jinja2 | 3.1.4 | 向导页面模板渲染（自动转义） |
| pytest | 8.3.4 | 测试框架（开发/测试） |
| httpx | 0.28.1 | FastAPI TestClient 依赖（开发/测试） |

运行时依赖见 [`requirements.txt`](requirements.txt)，开发/测试依赖见 [`requirements-dev.txt`](requirements-dev.txt)（通过 `-r requirements.txt` 自动包含运行时依赖）。`pyproject.toml` 只保存项目元数据与 pytest 配置，依赖版本以两个 requirements 文件为唯一来源。

> **发布候选依赖门禁（blocked，待用户批准）**：阶段 8 离线验证未执行从零 `pip install -r requirements-dev.txt`（`RC-BLOCK-01`，本机无对应 wheel），以"全新 venv + 已安装 site-packages 离线重定位"作等价验证（`pip check` 干净、版本一致）；完整传递依赖只有 19 包无哈希 `pip freeze` 快照，带哈希锁文件/wheelhouse 未生成（`RC-BLOCK-02`）。批准一次性 PyPI 访问或提供离线 wheelhouse 后需补做并刷新证据；详见 [`docs/release-candidate.md`](docs/release-candidate.md) §2、§7。

## 2. 安装

在项目根目录（包含 `app/` 的目录）执行：

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

如果 PowerShell 禁止执行激活脚本，可以不激活，直接使用虚拟环境解释器（后续命令中的 `python` 替换为 `.\.venv\Scripts\python.exe`）：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

只运行服务、不跑测试时：

```powershell
python -m pip install -r requirements.txt
```

bash 等价命令：

```bash
cd /path/to/RAG_Planner
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

> 本项目无需 `pip install -e .`，在项目根目录直接运行即可，pytest 已配置 `pythonpath = ["."]`。

## 3. 配置（环境变量）

配置由 `app/core/config.py` 使用标准库读取，规则确定并可由测试覆盖：

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `RAG_PLANNER_DB_PATH` | `data/rag_planner.sqlite3` | SQLite 数据库文件路径。相对路径一律相对**项目根目录**（包含 `app/` 的目录）解析，与当前工作目录无关；绝对路径原样使用；`~` 会展开；空白值视为未设置。 |
| `RAG_PLANNER_LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING`（`WARN` 等价）/ `ERROR` / `CRITICAL`，大小写不敏感；非法值回退为 `INFO`。 |
| `RAG_PLANNER_ENV` | `development` | 部署环境标签，规范化为小写；仅作为标识，不改变服务行为。 |

PowerShell 临时覆盖示例（仅对当前进程及其子进程生效）：

```powershell
$env:RAG_PLANNER_DB_PATH = Join-Path $env:TEMP "rag_planner_dev.sqlite3"
$env:RAG_PLANNER_LOG_LEVEL = "DEBUG"
$env:RAG_PLANNER_ENV = "development"
```

例如使用临时数据库启动服务（不触碰项目 `data/`）：

```powershell
$env:RAG_PLANNER_DB_PATH = Join-Path $env:TEMP "rag_planner_dev.sqlite3"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

## 4. 快速开始

### 4.1 显式初始化数据库

```powershell
python -m app.db.init_db
```

- 幂等：可重复执行；已存在的表与数据不会被修改或清空
- 自动创建数据库文件的父目录
- 仅在标准输出打印**解析后的数据库路径**（不打印任何库内数据）
- 建表 `company_profiles`，字段定义见第 7 节

服务启动时（FastAPI lifespan）也会对 `RAG_PLANNER_DB_PATH` 指向的路径自动执行同样的幂等初始化，因此显式初始化不是启动的前提，但推荐在首次部署或排查数据库位置问题时执行。

### 4.2 启动服务

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

未激活虚拟环境时使用 `.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log`。默认只监听本机回环地址 `127.0.0.1`，不对外暴露。`--no-access-log` 关闭 uvicorn 默认访问日志（它的请求行会包含查询串）；应用自身的请求日志仍会输出 `method` / `path` / `status` / `duration_ms` / `trace_id`。`Ctrl+C` 停止服务。

### 4.3 健康检查

另开一个终端：

```powershell
curl.exe -sS http://127.0.0.1:8000/healthz
```

预期返回（HTTP 200，`Content-Type: application/json`）：

```json
{"status":"ok","app_version":"0.1.0","schema_version":"1.0.0"}
```

响应头包含 `X-Request-ID`。客户端发送安全格式的 `X-Request-ID` 时服务端沿用它，否则生成新的请求跟踪号；错误响应中的 `error.trace_id` 与服务端请求日志里的 `trace_id` 一致。

### 4.4 保存并读取企业画像快照

示例请求体位于 [`examples/company_profile.example.json`](examples/company_profile.example.json)，其中 `trace_id` 为 `example-company-profile-001`。

保存（`POST` 的请求体是裸 `CompanyProfile` JSON，不是包装对象）：

```powershell
curl.exe -sS -X POST http://127.0.0.1:8000/api/v1/company-profiles `
  -H "Content-Type: application/json" `
  --data-binary "@examples/company_profile.example.json"
```

成功返回 HTTP `201` 与 JSON：

```json
{
  "profile": { "...": "规范化后的 CompanyProfile，字段与请求契约一致（此处省略展示）" },
  "assessment": {
    "assessment_version": "1.0.0",
    "status": "ready",
    "hard_conflicts": [],
    "required_confirmations": [],
    "unknown_fields": ["deployment.device_path"],
    "warnings": [
      {
        "code": "device_path_unknown",
        "message": "deployment.device_path=unknown：是否使用已有设备尚未确认，已有设备不能作为确定的容量基线。",
        "field_paths": ["deployment.device_path"],
        "suggestion": "确认使用已有设备、按预算新购或未知；未知时按不确定容量给出条件化方案。",
        "severity": null
      },
      {
        "code": "sample_missing",
        "message": "未导入样本且没有分析结果确认：文档统计只能停留在低置信度手工区间。",
        "field_paths": ["sample.sample_provided", "sample.analysis_result_confirmation"],
        "suggestion": "建议导入样本并本地分析，或明确记录无法提供样本及手工估算区间。",
        "severity": null
      }
    ]
  },
  "saved_at": "2026-01-01T00:00:00.000Z"
}
```

评估结果 `assessment.status` 为 `ready` 或 `blocked`。两者都会保存并返回 `201`，但语义不同：

- `blocked`：存在硬冲突，仅作为**草稿/追溯快照**保存；它**不等同于可推荐**，禁止作为推荐或规划阶段的可用输入，必须先修复 `hard_conflicts`（例如数据出域边界不允许但部署方式选择了公共模型 API）。修复后应按新的 `trace_id` 重新提交（同一 `trace_id` 不可覆盖已有快照）。
- `ready`：不存在硬冲突，但可能仍带有 `required_confirmations` 与 `unknown_fields`；调用方不得把 `unknown` 当作允许，也不得在确认完成前把相关边界当作已满足。

`unknown` 字段会进入 `unknown_fields` 并可能产生 `required_confirmations`，不会被当作已允许。特别是“数据边界未知 + 公共模型 API（`public_model_api`）”不是硬冲突（`status` 可为 `ready`），但必须出现在 `required_confirmations` 与 `unknown_fields` 中，任何情况下都不得视为已允许公共 API。

读取（同一 `trace_id` 返回与保存时完全一致的 `profile` / `assessment` / `saved_at`）：

```powershell
curl.exe -sS http://127.0.0.1:8000/api/v1/company-profiles/example-company-profile-001
```

> 示例中 `saved_at` 为示意值，实际值为服务端 UTC 保存时间。

### 4.5 生成、读取推荐与 trace

推荐只接受**已保存**的画像快照：请求体必须且只能包含画像的 `trace_id`（严格校验；未知字段、缺失字段或非法格式均返回统一 `422 validation_error`，不回显输入值）。

```powershell
$body = '{"trace_id":"example-company-profile-001"}'
$body | curl.exe -sS -X POST http://127.0.0.1:8000/api/v1/recommendations `
  -H "Content-Type: application/json" --data-binary "@-"
```

成功返回 HTTP `201`，响应体就是 `Recommendation` 契约 JSON 本身（不是包装对象；字段与 `contracts/recommendation.schema.json` 一致），包含 `id`、`status`、`tiers`、`references`（`input_trace_id`、`input_snapshot_id`、`rule_snapshot_id`、`catalog_snapshot_id`、`calculation_snapshot_id` 等）、`source_versions`、`trace_id` 与 `required_confirmations`：

```json
{
  "id": "rec_85753dcfcce64a6b0c0c7330c6964cfa",
  "schema_version": "1.0.0",
  "created_at": "2026-12-15T00:00:00Z",
  "trace_id": "example-company-profile-001",
  "status": "partial",
  "tiers": [
    {"tier": "economic", "status": "generated", "solution": {"architecture_template_id": "lightweight_api", "cost_estimate": {"status": "unknown"}}},
    {"tier": "balanced", "status": "not_generated", "not_generated_reason": "...", "unlock_conditions": ["..."]},
    {"tier": "high_quality", "status": "generated", "solution": {"architecture_template_id": "hybrid", "cost_estimate": {"status": "unknown"}}}
  ],
  "excluded_options": [{"candidate": {"candidate_id": "private_single_node"}, "reason_code": "gpu_unavailable", "rule_id": "...", "rule_version": "..."}],
  "required_confirmations": [],
  "no_solution": null
}
```

（示例有删节，仅示意结构；实际响应为完整契约。）

读取推荐与完整 trace：

```powershell
curl.exe -sS http://127.0.0.1:8000/api/v1/recommendations/rec_85753dcfcce64a6b0c0c7330c6964cfa
curl.exe -sS http://127.0.0.1:8000/api/v1/recommendations/rec_85753dcfcce64a6b0c0c7330c6964cfa/trace
```

`GET /api/v1/recommendations/{recommendation_id}` 返回与生成时完全一致的 `Recommendation`；`GET .../trace` 返回 `RecommendationTrace` 契约 JSON（`rule_evaluations` 规则命中与 Kleene 三态求值、`tier_rules` 档位选择、`quality_floor` 质量门、`candidates` 候选可行性 / 组件升级 / 能力要求 / 前置检查 / 排除原因、`confirmations`、`excluded_options`、`missing_information`）。不存在返回统一 `404 recommendation_not_found`。

三档与无合适方案（`Recommendation.status`）：

- `recommended`：三档（`economic` / `balanced` / `high_quality`）全部生成可行方案；`tiers` 数组顺序不保证，消费方按 `tier` 名称匹配。
- `partial`：生成 1–2 档；未生成档位给出非空 `not_generated_reason` 与 `unlock_conditions`，不编造方案。
- `no_suitable_solution`：0 档生成；`no_solution` 必填，列出原因（含 `rule_id` + `rule_version`）、未满足条件、解锁条件与缺失信息。
- `blocked_by_hard_conflict`：契约要求 0 档生成且 `no_solution` 列出阻塞冲突码；但**API 不会为 `blocked` 画像生成推荐**——`POST /api/v1/recommendations` 直接返回 `409 company_profile_blocked`，不生成也不落库。

确定性与幂等性：

- 推荐为输入画像快照与规则 / 架构 / 目录版本的纯函数输出：`id`（`rec_` + 摘要）与 `created_at`（取画像的 `created_at`）均由输入快照与规则、架构、目录版本派生，不依赖当前时间、随机数或外部服务。
- 同一画像快照与同一规则 / 架构 / 目录版本下，重复 `POST /api/v1/recommendations` 得到**完全一致**的 `Recommendation` 与 trace；持久化幂等：相同 `recommendation_id` 只保留一行，不重复写入、不刷新首次 `saved_at`。
- 画像不存在返回 `404 company_profile_not_found`；`blocked` 画像返回 `409 company_profile_blocked`，`details` 仅含 `profile_trace_id` 与 `hard_conflict_codes`，不回显画像文本，且不产生推荐记录。

当前确定性推荐的限制（阶段 3 有意为之）：

- **无正式成本数据**：`cost_estimate.status = "unknown"`，`one_time` / `monthly` 的 `value_status = "unknown"` 且上下限为 `null`（绝不出现 `0`、估算金额或 `total`）；`price_snapshot_id` 仍指向目录快照以便追溯。资源需求同样保持 `unknown`。
- **无正式评分模型**：档位选择只依据规则目录中的 `quality_floor`、`tier_definition` 与候选可行性；未引入软偏好打分或方案排序。
- **无 OCR / 推荐引擎不直接读文档 / 无大模型**：推荐引擎不读取文档、不调用外部模型；阶段 5 的本地文档分析器由用户离线运行并导入统计画像，推荐只消费输入快照中的画像/负载字段。`unknown` 不触发普通 truthy 规则，也不视为允许——数据边界未知且涉及公共 API 时由 fail-closed 策略规则排除并要求确认（`required_confirmations` / `missing_information` 随推荐返回）。阶段 4/5 的八步录入向导是这些接口的可视化入口，但不会改变推荐对输入快照的纯函数语义。

### 4.6 八步向导：草稿 → 不可变快照 → 负载换算 → 推荐（阶段 4）

本地启动（在项目根目录）：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

浏览器打开 <http://127.0.0.1:8000/wizard>（`GET /` 会 `307` 跳转到 `/wizard`）：

1. 输入企业/项目名称创建草稿（空草稿或最近草稿列表打开），跳转 `/wizard/{draft_id}`；
2. 左侧步骤条 1~7 依次填写：条件字段随选择显隐、隐藏字段值被清理；范围类字段可选档位 / 自定义区间 / “不确定”；枚举“其他”带补充文本；设备支持多组录入、GPU 按型号分组、已有设备 / 按预算采购 / 暂不确定三条路径；预算币种联动；四项偏好不重复排序；每步可“校验本步”或“下一步”；
3. 输入自动保存（防抖）并可显式保存；刷新页面从服务端草稿恢复；第 7 步可粘贴结构化分析结果 JSON，或选择 `.json` 文件（仅 `.json`、文件上限 1 MB，读取后点击“导入并校验分析结果”）导入，先校验再写入，确认勾选前不允许提交；阶段 5 的第 7 步还提供“文档画像”面板，可导入本地分析器产出的 `DocumentProfile` 统计 JSON，也可将本机文档直接上传到本机服务做一次性临时分析（见 4.7.8 节）；
4. 第 8 步按八步分组展示已填输入摘要，并把“其他（含补充文本）”“自定义范围 / 自定义填写”“不确定 / 暂不确定”单独汇总；缺失 / 错误 / 硬冲突 / 设备风险置顶并可点击跳回对应步骤；摘要只使用当前草稿，提交前修改后以最新草稿为准且不写入 HTML；“校验并生成快照与推荐”提交后展示经济 / 均衡 / 高质量三档、未生成原因与解锁条件、排除原因、风险、置信度、追溯信息（快照 `trace_id`、规则 / 架构 / 目录版本、`formula_registry_version`）、blocked 硬冲突、unknown 待确认项；无候选时显示“无合适方案”及解除条件；成本 `unknown` 时页面不显示金额，也不使用“免费”等零成本表述。阶段 6 增量展示三档方案对比与选择理由、成本明细/快照与软评分依据（四维分数、权重、来源、置信度、`unknown` 保持“未知”不显示 0）、假设/风险/待确认/排除项与排除规则原因、版本与追溯（`report_id`、成本快照、公式版本），并提供 HTML/JSON 报告下载（过期报告显示 `stale` 标识，需显式确认 `allow_stale` 才下载）、“返回向导补充信息”入口；信息不足时显示“未估算 / 部分可计算 / 未知”并列出缺失项，不用图表或颜色掩盖未知；
5. 提交后再修改任意字段，下次读取会明确提示旧快照 / 旧推荐已过期（`stale=true`、`stale_reason="draft_modified"`）；再次提交会生成新的不可变快照与新推荐，旧快照保持不变。

向导接口（均在 `/api/v1/wizard` 下，成功返回 JSON，错误沿用统一 `{"error": {...}}` 结构）：

| 方法 | 路径 | 成功状态 | 说明 |
| --- | --- | --- | --- |
| GET | `/steps` | 200 | 八步与输入分组静态元数据（不含用户数据） |
| POST | `/drafts` | 201 | 创建草稿（可带部分 `draft_data`、`current_step`）；`draft_id` 形如 `wizd_...` |
| GET | `/drafts/{draft_id}` | 200 | 读取草稿（刷新恢复）、各步校验状态与最近提交绑定 |
| PUT / PATCH | `/drafts/{draft_id}` | 200 | 整份替换 / 顶层分组合并更新；支持 `expected_revision` 乐观锁 |
| POST | `/drafts/{draft_id}/save` | 200 | 显式保存（整份替换） |
| POST | `/drafts/{draft_id}/validate/step/{step}` | 200 | 校验单步（可携带未保存的 `draft_data` 覆盖值） |
| POST | `/drafts/{draft_id}/validate` | 200 | 整体校验，返回 `can_submit`、八步结果与输入评估 |
| POST | `/drafts/{draft_id}/submit` | 201 | 校验 → 固定不可变 `CompanyProfile` 快照 → 负载 / 文档换算 → 生成并绑定推荐；`blocked` 返回 `409` 且不生成快照 / 推荐 |
| GET | `/drafts/{draft_id}/snapshot` | 200 | 读取绑定的快照与负载换算结果（可带 `snapshot_trace_id`） |
| GET / POST | `/drafts/{draft_id}/recommendation` | 200 | 读取 / 请求当前推荐；旧输入对应的结果显式标记 `stale` |
| POST | `/drafts/{draft_id}/document-profiles/import` | 201 | 导入 `DocumentProfile` 统计 JSON（请求体为原始契约 JSON，`?expected_revision=N` 可选乐观锁）；映射实测值、保留手工估算、递增草稿 `revision`；旧快照 / 旧推荐标记 `stale`，重新提交生成新快照与新推荐 |
| GET | `/drafts/{draft_id}/document-profiles` | 200 | 分析记录列表（最新在前、仅摘要，含 `current` 与 `latest_analysis_id`） |
| GET | `/drafts/{draft_id}/document-profiles/{analysis_id}` | 200 | 读取某次不可变分析记录详情（含原始 `profile` JSON）；不存在返回 `404 document_analysis_not_found` |
| POST | `/drafts/{draft_id}/document-profiles/analyze` | 201 | 本机一次性临时分析：`multipart/form-data` 上传 1~30 个本地文档，服务端用独立子进程运行离线分析器，导入统计画像并立即删除临时原件；`?expected_revision=N` 可选乐观锁；不读取服务器任意目录 |

草稿、快照与推荐语义：

- 草稿保存在 SQLite `wizard_drafts`（`status ∈ editing / submitting / submitted`、`revision` 递增、`current_step` 1~8、`draft_data_json`）；并发写以 `expected_revision` 乐观锁拒绝（`409 wizard_revision_conflict`）。
- 提交只接受 `ready` 草稿（`blocked` 返回 `409 wizard_draft_blocked`，`blocked` 草稿不会写入 `wizard_snapshots` / `company_profiles` / `recommendations`）；保存了硬冲突或 `unknown` 的草稿不能靠负载换算绕过阶段 2/3 的同一套输入评估、硬约束过滤与规则求值。
- 每次提交生成新的不可变 `CompanyProfile` 快照（`wizard_snapshots` 绑定 `trace_id`、`draft_revision`、`draft_content_digest`、`input_snapshot_id`、`workload_profile_json`、`formula_registry_version`、`recommendation_id`、`stale`）；旧快照及其绑定推荐不覆盖、不删除。
- 提交后若草稿内容摘要变化，旧快照被标记 `stale`（`draft_modified`）并保留；未修改的同一版本重复提交返回 `409 wizard_already_submitted`。推荐绑定快照 `trace_id`、规则 / 架构 / 目录版本与 `source_versions`，引用其他草稿的快照返回 `403 wizard_snapshot_mismatch`（未提交草稿读取不到推荐时为 `404 wizard_recommendation_not_found`）。
- `unknown` 永远不会被向导默认为 `0`、`False` 或“允许”：未填写 / 不确定项在快照与推荐中保持 `unknown` 并进入待确认项；blocked 硬冲突、缺失信息与设备风险在页面置顶展示。
- 第 7 步的结构化分析结果支持粘贴 JSON 或选择 `.json` 文件（前端先检查扩展名与文件大小）；导入请求受请求体大小（向导写请求超过 1,000,000 字节返回 `413 payload_too_large`）与嵌套深度（超过 32 层返回 `422`）限制，结构由第 7 步校验接口按 `CompanyProfile.sample` 契约检查；导入结果仅在用户确认后保存为样本分析确认信息，不替代负载换算输入，也不被阶段 4 当作已完成的文档分析。
- 阶段 5 文档画像导入：只接受请求体统计 JSON（服务端不读本地目录/路径），契约/运行时校验失败返回 `422 document_profile_invalid`（`details` 只含字段路径与固定消息，不含值、正文或路径），超过 1,000,000 字节返回 `413 payload_too_large`，`expected_revision` 不匹配 `409 wizard_revision_conflict`，同一 `analysis_id` 重复导入 `409 document_analysis_conflict`；导入解析出的 `measured` 写入草稿 `sample.analysis_result_confirmation.measured`，已存在的手工 `manual_estimate` 保留且不混淆，`source_label` 存入 `sample.sample_source.path`（仅脱敏标签）；`workload_profile.document_analysis` 各估算项 `source = extrapolated`（公式 `doc_analysis_*_v1`、公式版本 `1.1.0`），与原有 `documents` 手工/派生换算相互独立；每次导入 bump `revision`，旧快照、旧推荐、旧分析记录均不可变，草稿提交与推荐读取显式 `stale`（`stale_reason = "document_analysis_imported"`），重新提交生成新快照、新推荐与新的 `binding.document_analysis_id`。

负载与文档规模换算口径（`app/services/workload_profiling.py`，纯函数 `profile_workload(workload, documents)` / `profile_company_profile(profile)`）：

- **输入输出**：区间进、区间或显式 `unknown` 出；不编造精确数字，也不用超大哨兵值表示开放上限；非法输入（负数、NaN/无穷、倒置区间、空窗口、零分母、未知枚举）直接拒绝（`WorkloadProfilingError` / Pydantic 校验错误）。每个派生值都带 `formula_id`、`formula_version`、输入字段引用、来源（输入 / 手工 / 假设 / 访问日志）、`value_status` 与 `value_range`。
- **请求量**：日请求 = 日活用户数 × 人均日提问数；月请求 = 日请求 × 月天数（工作日模式 `21.75` 天、自然日模式 `365.25 / 12 = 30.4375` 天，或自定义天数；均按月均口径，不含法定节假日日历）；平均 QPS = 日请求 / 活跃时段并集秒数；峰值 QPS = 活跃时段平均 QPS × 版本化峰值系数区间（或直接采用脱敏访问日志统计），绝不拿全天平均 QPS 当峰值。峰值系数表 `1.0.0`：均匀 `1.0–1.2`、中等集中 `1.2–2.0`、高度集中 `2.0–4.0`。
- **时延与并发**：首字 P95、完整响应 P95、生成时长、排队等待、请求驻留时长分开估算；首字目标不会被代入并发用的驻留公式。并发 = 峰值 QPS × 请求驻留时长（完整响应 P95；若提供排队等待则加上排队）；未提供排队等待时保持 `unknown` 语义并标注。
- **Token 与回答长度**：系统提示 `200–600`、检索上下文 `800–3000`、用户问题 `20–120` tokens；回答按字符数 × `0.6–1.0` token/字符 × `1.0–1.3` 重试系数；标准回答 `300–500` 字符；首字假设 `0.5–2.0` 秒、生成 `0.02–0.08` 秒/输出 token。示例：标准回答输出 tokens 为 `180–650`，生成时长为 `3.6–40.0` 秒。
- **文档规模**：支持按页数 / 文件数 / 容量换算；按语言每页字符数（中文 `350–700`、英文 `1800–3200`、中英混合 `800–1800`、其他 `600–2500`）、扫描件文本系数 `0.5–1.0`、复杂版式系数 `0.7–1.0`；每页字节 `30000–400000`、每文件页数 `1–30`；文本切块 `600–1200` 字符/块、元数据 `512–2048` 字节/块、向量维度 `768–1536` × 4 字节、索引开销比例 `0.2–0.6`；增量索引按更新频率与更新比例估算。样本外推结果单独存放，不替代人工全量估算；加密 / 损坏 / 失败 / 格式未知文件显式记录，不按 0 处理。
- **集中假设与版本**：公式版本 `FORMULA_VERSION` 与假设注册版本 `FORMULA_REGISTRY_VERSION` 均为 `1.0.0`；峰值系数表版本 `1.0.0`；文档、时延、Token 假设参数均带版本 `1.0.0`。修改任一公式、系数或默认假设必须同步提升版本并更新本 README 与公式契约测试；快照记录 `formula_registry_version`，推荐引用快照 `trace_id` 与规则 / 架构 / 目录版本，相同输入与相同版本下结果确定可复现。
- **边界**：换算只做容量与规模规划，不承诺 GPU 吞吐、节点数或性能 SLA；其数量区间作为阶段 6 成本引擎的输入，但正式价格目录为空时推荐/报告的 `one_time`/`monthly` 成本与资源需求仍为 `unknown`（见 4.8 节）。

### 4.7 本地文档分析器：离线 CLI → 画像 JSON → 第 7 步导入（阶段 5）

阶段 5 新增独立的 **本地文档分析器**（`tools/analyze_documents.py` + `tools/document_analyzer/`），只需 Python 标准库，默认离线、零外部调用、不读取或修改扫描目录之外的内容。它只读地发现并分层抽样本地文档，做格式/内容检测、固定参数试验分块和全量区间外推，输出一份符合 `DocumentProfile` 契约（`contracts/document_profile.schema.json`，运行时由 `app/core/document_profile_validation.py` 校验）的统计 JSON；正文、脚本、绝对路径和配置路径不会写入输出。第 7 步页面可以导入这份统计 JSON，实测结果进入负载/存储估算和推荐，同时与手工估算、外推结果分字段区分。

#### 4.7.1 CLI 用法

在项目根目录执行（Python 解释器可用 `.\.venv\Scripts\python.exe`）：

```powershell
# 扫描一个目录（推荐）：只读发现 + 分层抽样 + 分析 + 外推
.\.venv\Scripts\python.exe tools\analyze_documents.py `
  --directory E:\docs\sample --output out\document_profile.json `
  --workdir . --strategy stratified --seed 20261215 `
  --source-label kb_docs_sample `
  --max-selected-files 50 --max-file-size-bytes 52428800 `
  --full-file-count 500 --full-total-bytes 5000000 `
  --full-pages-min 1000 --full-pages-max 2000

# 显式列出文件（--input 可重复；与 --directory 互斥）
.\.venv\Scripts\python.exe tools\analyze_documents.py `
  --input docs\a.pdf --input docs\b.docx --output out\document_profile.json
```

- `--output` 必填，必须位于扫描目录之外且不覆盖输入文件；先写同目录临时文件再原子替换。
- `--strategy stratified|full`、`--seed`、`--created-at` 固定后可逐字节复现输出；`full` 选满配额与字节预算内的全部候选。
- `--max-scan-entries`（默认 10000）、`--max-selected-files`（默认 100）、`--max-file-size-bytes`（默认 50 MiB）、`--max-total-bytes`（默认 500 MiB）、`--max-depth`（默认 8）、`--parse-timeout-seconds`、`--ooxml-max-uncompressed-bytes` / `--ooxml-max-compression-ratio` / `--ooxml-max-entries`、`--page-sample-threshold` / `--max-page-samples`、`--chunk-target-chars` / `--chunk-overlap-chars` 均可在命令行或 `--config <JSON>` 中给出（显式参数覆盖配置文件）。
- `--source-label` 是写入 `sample.source_label` 的唯一来源标签（默认 `selected_documents`），只保存脱敏标签，不保存目录路径或文件名；`--representativeness` 记录样本代表性（目录默认 `partial_types`，显式文件默认 `temporary_sample`）。
- 退出码：`0` 成功（stdout 为小 JSON 摘要，`output` 只给输出文件名，不写绝对路径）；`2` 参数/配置错误或拒绝的不安全路径；`3` 输出写入失败；`1` 内部错误。失败时 stdout 为空，stderr 输出一行 `{"ok": false, "error": {"code", "message", ...}}`（不含堆栈、正文或绝对路径）。
- 完整选项、配置键、默认值与安全限制见 [`tools/document_analyzer/README.md`](tools/document_analyzer/README.md)。

#### 4.7.2 支持格式与能力边界

| 格式 | 处理与边界 |
| --- | --- |
| PDF（`.pdf` / `%PDF-`） | 纯标准库解析文本层（间接对象、页树、FlateDecode 内容流、`Tj`/`TJ`、ToUnicode CMap）。无文本层的页面判为扫描件（`scanned`），**不做 OCR**，文本/语言/密度/分块指标保持 `unknown`；加密（`/Encrypt`）判 `encrypted`，结构损坏判 `corrupt`。页数超过阈值时按首/中/尾 + 固定种子随机页抽样并记录 `page_sample`，此时文本指标 `basis = inferred`。 |
| DOCX/DOCM、PPTX/PPTM、XLSX/XLSM | 安全 OOXML（自实现 ZIP/XML 读取）：拒绝 DTD/XXE、不加载外部关系、不执行宏（标记 `macros_detected_not_executed`）；读取文本、表格/图片/文本框等布局计数；XLSX 只取缓存值不求值公式；超出解压大小、压缩比或条目数上限判失败。 |
| TXT/Markdown/CSV/TSV/log/RST | UTF-8（含 BOM）/ UTF-16 BOM；无法解码判 `corrupt`，不猜测编码。 |
| HTML/HTM/XHTML | 仅 `html.parser`；不加载任何外部资源；排除 `<script>`/`<style>` 文本；解码失败判 `corrupt`。 |
| 图片（PNG/JPG/TIFF/BMP/GIF/WebP） | 魔数校验后归类为扫描件/图片型（`image_based`），不做 OCR，文字指标 `unknown`。 |
| 旧版 `.doc/.ppt/.xls`、未知/其他格式（`.eml`、`.odt`、`.rtf` 等） | 记录为未选中，原因 `unsupported_format`，不伪装成成功。 |

- **失败永不计为 0 内容**：加密、损坏、无权限、文件消失、超时、压缩包炸弹/OOXML 上限拒绝等分别记录在 `files[]`（`read_status: "failed"`、`failure_reason`、`metrics: null`）和 `counts`（`discovered`/`selected`/`succeeded`/`failed`/`skipped` 分开），进入 `warnings` 并降低置信度；空文本文件成功解析为 0 字符（`succeeded`，有明确的 0 值），只有成功解析且文本已知的文件进入分块统计与外推均值。
- **只读与路径安全**：扫描全程只读；拒绝 `..` 路径段、符号链接/junction/挂载重解析点的输入与扫描目录，遍历时跳过链接不跟随（记录 `links_skipped`）；排除 `Thumbs.db`、`desktop.ini`、`~$*`、`.DS_Store`、`.git`、`__pycache__` 等规则文件；输出不能落在扫描目录内、不能覆盖输入、不能是目录或链接。
- **零网络**：包与 CLI 不导入任何网络模块，不做 DNS/HTTP/socket 调用；不依赖第三方库。
- **不承诺**：不执行 OCR、不解析旧版二进制 Office、不执行宏/脚本、不评估检索质量（`no_retrieval_quality_claim`），不做 GPU 或成本估算。

#### 4.7.3 抽样、试验分块与外推口径

- **分层抽样**：候选按 `detected_format` + `size_bucket`（`small` < 64 KiB、`medium` < 1 MiB、`large` < 16 MiB、`xlarge` ≥ 16 MiB）分层，分层键固定记录为 `["detected_format", "size_bucket"]`。`stratified` 先给每个可用层至少 1 个名额，剩余名额按最大余数法按比例分配，层内用 `random.Random(seed 与层 id 混合)` 可复现打乱；`full` 在配额与字节预算内选满。`sampling` 记录候选/抽样/未抽样总数、各层未抽中原因（`unsupported_format`、`file_too_large`、`stratum_budget`、`quota_reached`、`random_not_selected`）与层计数。
- **试验分块**：默认 `fixed_chars`、目标 800 字符、重叠 100 字符（确定性字符串切分，不是检索质量评估）；输出每文件块数统计（min/p50/p90/mean/max）与 `chunk_trial` 汇总。启发式 token 估算不是分词器：中文 1.5 字符/token、英文 4.0、其他字母 3.0，区间系数 0.75/1.25，估算器名称与语言混合比例一并记录。文本指标来自抽样页时 `basis = inferred`；无文本样本时 `basis = unknown` 且统计为 `null`。
- **全量外推**（`doc_profile_extrapolation_v1`）：用已解析文件的每文件平均分块数/token 乘以企业提供的 `full_file_count` 得到全量区间；提供 `full_total_bytes`、`full_pages_min/max` 时一并记录为参数与假设。样本过小（< 5 文件）或失败率过高（> 20%）会放大区间、降低置信度；未提供 `full_file_count` 时全量总数保持 `unknown`（`null`）且置信度为 `low`，不编造数字。`extrapolation` 记录公式、参数、假设、覆盖率（`coverage_ratio`）、置信度与限制。

#### 4.7.4 隐私与只读边界

- 默认输出只含统计量：脱敏的 `source_label`、扩展名标签、格式、大小、读取状态、失败原因、指标、抽样层与页抽样位置；**不含**正文片段、脚本、文件名、绝对路径、配置路径或机器标识。
- 分析过程不改写、不移动、不删除、不重命名任何源文件，源文件内容与时间戳保持不变（测试对扫描前后的树做逐文件内容/mtime 快照对比）。
- 第 7 步导入只接受请求体中的统计 JSON，服务端不读取本地目录或路径；草稿里只保存 `sample_source.path = source_label`（脱敏标签）。导入错误 `details` 只包含字段路径与固定消息，不回显正文、路径或密钥；导入后的分析记录、旧快照与旧推荐均不可变（SQLite 触发器拒绝 UPDATE/DELETE）。
- 第 7 步的浏览器上传只把用户明确选择的文件字节发送到**本机** RAG Planner 服务，用于一次性临时分析；不提供服务器目录选择/浏览，不实现本机代理，不调用任何外部 OCR/模型/云服务。服务端以通用临时文件名保存，分析完成后立即删除临时原件与工作文件；响应、草稿和日志不保存文件名、原始路径、正文或分析器 stderr。上传的权限、数据范围和保留策略由用户在浏览器端每次主动选择。

#### 4.7.5 输出示例（节选）

```json
{
  "envelope": {
    "schema_version": "1.0.0",
    "tool_version": "0.1.0",
    "analysis_id": "analysis-fa42d33a5b64",
    "trace_id": "trace-fa42d33a5b64...",
    "created_at": "2026-12-15T00:00:00Z",
    "config_snapshot": {"config_version": "1.0.0", "seed": 20261215, "max_scan_entries": 10000,
      "max_selected_files": 100, "max_file_size_bytes": 52428800,
      "follow_symlinks": false, "offline": true, "external_calls_enabled": false}
  },
  "sample": {"source_mode": "directory", "source_label": "kb_docs_sample", "representativeness": "partial_types",
    "selection_method": "stratified_sampling", "read_only": true, "include_subdirectories": true},
  "counts": {"discovered": 18, "selected": 16, "succeeded": 14, "failed": 2, "skipped": 0},
  "format_distribution": [
    {"format": "pdf", "file_count": 4, "total_bytes": 3458},
    {"format": "txt_markdown", "file_count": 6, "total_bytes": 56905}
  ],
  "files": [
    {"extension": "pdf", "detected_format": "pdf", "size_bytes": 1298, "read_status": "parsed", "failure_reason": null,
     "metrics": {"page_count_basis": "measured", "page_count": 3, "text_chars_basis": "measured", "text_chars": 194,
       "text_density_basis": "measured", "text_density_chars_per_page": 64.6667, "scan_classification": "text_based"},
     "page_sample": null},
    {"detected_format": "pdf", "extension": "pdf", "size_bytes": 875, "read_status": "failed",
     "failure_reason": "encrypted", "metrics": null, "page_sample": null}
  ],
  "chunk_trial": {"basis": "inferred",
    "parameters": {"strategy": "fixed_chars", "target_chars": 800, "overlap_chars": 100},
    "sampled_file_count": 12, "total_chunks": 91, "chunks_per_file_mean": 7.5833,
    "length_chars": {"min_chars": 5.0, "p50_chars": 800.0, "p90_chars": 800.0, "max_chars": 800.0},
    "token_estimate": {"estimator": "heuristic_chars_per_token", "chinese_chars_per_token": 1.5,
      "english_chars_per_token": 4.0, "total_tokens_lower": 10904, "total_tokens_estimate": 14542, "total_tokens_upper": 18180}},
  "extrapolation": {"formula_id": "doc_profile_extrapolation_v1", "formula_version": "1.0.0",
    "expression": "estimated_total_tokens_estimate = avg_tokens_per_file * full_file_count; estimated_total_chunks = avg_chunks_per_file * full_file_count; upper widened by widening_factor",
    "parameters": [{"name": "sampled_text_file_count", "value": 12.0, "unit": "files"},
      {"name": "avg_chunks_per_file", "value": 7.5833, "unit": "chunks"},
      {"name": "avg_tokens_per_file", "value": 1211.8333, "unit": "tokens"}],
    "assumptions": ["Full-corpus totals assume the sample is representative of all files."],
    "coverage": {"candidate_files": 18, "sampled_files": 16, "coverage_ratio": 0.8889},
    "confidence": "medium"},
  "warnings": [{"code": "file_analysis_failures", "message": "...", "severity": "medium"}],
  "limitations": [{"code": "page_sampled_documents", "message": "..."}, {"code": "no_retrieval_quality_claim", "message": "..."}]
}
```

完整结构以 `contracts/document_profile.schema.json` 与 `examples/document_profiles/document_profile.example.json` 为准；示例仅摘录关键字段。

#### 4.7.6 可操作体验路径（本地样本 → CLI → 导入 → 估算与推荐）

1. 准备本地样本目录（可混放 PDF/DOCX/PPTX/XLSX/TXT/MD/HTML/图片；可包含加密/损坏/空文件以观察失败分类），例如 `E:\docs\sample`。
2. 运行 4.7.1 的 CLI 命令生成 `out\document_profile.json`；确认退出码 0、stderr 为空，且源目录内容与时间戳未变化。
3. `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log` 启动服务，浏览器打开 <http://127.0.0.1:8000/wizard>，新建草稿并填写 1~7 步。
4. 第 7 步“文档画像”面板选择本机 `document_profile.json`（FileReader 本机读取，不出浏览器）或粘贴统计 JSON，点击导入并校验；依次查看画像列表与详情（最新在前、标示 `current`），确认实测值；可对手工修正字段编辑并保存。也可直接调用接口：

   ```powershell
   curl.exe -X POST "http://127.0.0.1:8000/api/v1/wizard/drafts/{draft_id}/document-profiles/import?expected_revision=1" `
     -H "Content-Type: application/json" --data-binary "@out\document_profile.json"
   ```

   成功返回 `201`（含 `draft_id`、`revision`、`analysis_id`、`trace_id`、`status`、`confidence`、`measured`、`manual_estimate_preserved`、`analysis`、`draft`）；`GET .../document-profiles` 为列表，`GET .../document-profiles/{analysis_id}` 返回含原始 `profile` 的记录详情。
5. 继续第 8 步“校验并生成快照与推荐”：负载换算的 `workload_profile.document_analysis` 引用本次 `analysis_id`/`trace_id`，各项估算 `source = extrapolated` 且带 `doc_analysis_*` 公式与版本 `1.1.0`；原有 `documents` 手工/派生换算独立保留，样本实测值只出现在 `analysis_result_confirmation.measured`（`source` 不再混淆）；提交后推荐绑定 `binding.document_analysis_id`，可追溯快照与公式版本。
6. 对同一批文档修改后重新运行 CLI（新的 `analysis_id`/`trace_id`）并在第 7 步再次导入：草稿 `revision` 递增，旧快照、旧推荐、旧分析记录保持不变；草稿 `submission.stale = true`、`stale_reason = "document_analysis_imported"`，旧推荐读取为 `state = "stale"`，再次请求推荐返回 `409 wizard_recommendation_stale`；重新提交生成新快照与新推荐。

`tests/e2e/test_document_analysis_flow.py` 用真实临时样本目录自动执行了上述完整路径（真实 CLI 子进程 → 契约校验 → 导入 → 校验/提交 → 新版本导入 stale → 重新提交），并验证源目录未变、响应与草稿不泄露路径/正文。

#### 4.7.7 限制与未实现项

- 不做 OCR、不解析旧版二进制 Office（`.doc/.ppt/.xls`）、不执行宏/脚本、不解析 Office 图表/嵌入对象内容、不尝试解密加密 PDF（直接记为 `failed` / `encrypted`）、不还原 PDF 字体编码中不可映射的文本（按可得文本统计并记录限制）；
- 分块与 token 为固定启发式口径，不代表生产分块器的最终检索质量；外推只基于 `full_file_count` 的线性假设，受样本代表性与失败率影响，置信度会随之降低；
- 不承诺任何外部网络/LLM 调用；正式成本/资源仍保持 `unknown`（阶段 6 成本引擎已接入，但正式价格目录为空，见 4.8 节）；
- 分析记录为不可变追加，暂无删除/归档接口；同一 `analysis_id` 重复导入返回 `409 document_analysis_conflict`。

#### 4.7.8 浏览器本机上传临时分析（第 7 步，确认边界后增量）

当前架构是用户在本机运行的单进程本地服务，没有浏览器目录读取/本机代理能力；阶段 5 不把服务器目录选择伪装成本机文件选择，而是增加“本机文档一次上传 → 本机临时分析 → 统计 JSON 入库”的最小闭环（与 CLI → JSON 导入并存）：

- **入口**：第 7 步“文档画像”面板的“选择本地文档并分析”按钮，选择多个文件（或逐个选择；不支持浏览器目录上传）；请求 `POST /api/v1/wizard/drafts/{draft_id}/document-profiles/analyze`，`multipart/form-data`，文件字段名 `files`，可选表单字段 `source_label`、`representativeness`、`strategy`、`seed`。
- **已确认边界**：浏览器上传到本机当前服务；单文件 ≤ 20 MiB，单批 ≤ 30 个文件，总文件字节 ≤ 100 MiB（请求体上限 101 MiB，覆盖 multipart 开销）；只接收分析器能诚实识别的扩展名（`.pdf`、`.doc/.docx/.docm`、`.ppt/.pptx/.pptm`、`.xls/.xlsx/.xlsm`、`.txt/.md/.markdown/.rst/.csv/.tsv/.log/.text`、`.html/.htm/.xhtml`、`.png/.jpg/.jpeg/.tif/.tiff/.bmp/.gif/.webp`，以及会明确报不支持/未知的 `.eml/.msg/.rtf/.odt/.odp/.ods`）。不实现服务器目录选择、不上传样本到业务目录、不落库原件。
- **服务端隔离**：上传字节先写入 `UPLOAD_TEMP_PARENT` 下的随机临时目录，以通用文件名（如 `document_01.pdf`）落盘；调用已有 `tools/analyze_documents.py` CLI（参数显式限制文件数/大小/深度/解析超时），并通过 `multiprocessing` 的 `spawn` 子进程执行，整体超时 300 秒（子进程可被终止且不会带走 API 进程）；分析结果经 `parse_document_profile_json` 严格校验后走既有 `document_analysis.import_document_profile` 不可变导入链路，随后无论成功/失败都立即删除临时原件、分析输出和工作目录。分析器不发起网络请求，也不读取扫描目录之外的路径。
- **失败与边界**：上传表单/数量/大小/扩展名错误返回 `422 document_upload_invalid` 或 `413`（`details` 仅含限额与安全 reason）；最多同时执行 2 个上传分析，超限返回 `429 document_upload_busy`；分析器超时 `504 document_analysis_timeout`，分析器明确失败 `422 document_analysis_failed`；解析器/子进程异常不会导致 API 进程退出。失败文件仍保留在 `DocumentProfile.files[]` / `counts.failed` 中（不按 0 内容），整体状态反映失败并降低置信度。草稿 revision 冲突 `409 wizard_revision_conflict`，同一 `analysis_id` 重复导入 `409 document_analysis_conflict`。
- **与手工字段的关系**：上传分析产生的 `DocumentProfile` 与 CLI 产出的完全同口径；导入后实测值进入 `analysis_result_confirmation.measured` 与 `workload_profile.document_analysis`（`source = extrapolated` 的外推区间，公式/版本/假设/快照/`trace_id` 齐全），手工估算字段保留；旧快照/旧推荐标记 `stale`，不篡改不可变记录。上传不替代通用 `document_profiles/import` 接口，也不引入外部服务授权。
- **隐私**：不返回/不记录原始文件名、完整用户路径、正文、密钥或 Cookie；响应只给 `source_label`、计数、状态和 `analysis_id` / `trace_id`。上传文件的临时副本在请求结束时删除（异常路径亦同）；服务端日志只记录结果状态与安全 reason code。仅用于本机开发/试点：本版本无认证/HTTPS/限流/CSRF，必须绑定 `127.0.0.1`，不要暴露到公网。
- **测试**：`tests/e2e/test_document_upload_api.py`（multipart 多格式分析→导入→清理、失败文件不倒零、文件数与大小限制、过期 revision、路由绕过 1 MB JSON 限额但受请求上限保护、并发互斥、超时/失败分类）；`tests/unit/test_document_upload.py`（限额/扩展名/选项/隔离解析）；`tests/e2e/test_wizard_pages.py::test_step7_upload_flow_imports_document_profile_and_keeps_manual_fields`（第 7 步页面入口与手工字段保留）；`tests/security/test_offline_zero_external.py`（静态零网络/无 subprocess 导入审计）。

### 4.8 阶段 6：成本、偏好软评分、三档方案与报告 / 复算

#### 4.8.1 成本口径（`app/services/cost_engine.py`）

- **唯一价格来源**：`catalogs/pricing.yaml`（单价，test-only 夹具另有 `tests/fixtures/stage6/test_only_catalogs/`）；`catalogs/hardware.yaml` 提供本地硬件采购价与功耗/生命周期参数。正式目录当前**没有任何价格条目**，所以生产数据的成本保持 `unknown`，不写 `0`、不编造金额。`cost_snapshot` 不可变，记录目录版本、价格行、汇率与公式引用。
- **输入**：成本行（一次性/月度/年度/单位任务，`one_time`/`monthly`/`annual`/`unit_task`）、数量区间（来自负载换算，`unknown` 透传）、单价区间、企业预算（`budget_preferences`，推荐/报告主链路会把 `one_time_budget`/`monthly_budget` 与 `budget_is_hard_cap` 传入成本引擎）、币种与显式汇率。`CostEstimate` 的既有 17 个字段（含 `one_time`/`monthly`/`annual`/`unit_task`/`unit_task_basis`/`cost_items`/`cost_snapshot_id` 等，无 `total`）保持不变，阶段 6 新增可选 `unit_request`/`unit_request_basis`/`budget_assessments` 等字段（见第 8 节与 `docs/stage6-contracts.md`）。
- **区间与公式**：金额一律为 `lower..upper` 闭区间（`MoneyRange`），只用加减乘除与确定性公式；`annual = one_time + monthly × 12`；单位任务成本基于年度成本与月成功任务数（`unit_task_cost@1.0.0`）；硬件折旧 `purchase_price / useful_life_years`（`hardware_depreciation@1.0.0`）；能耗、汇率换算与年度聚合各有版本化公式（见 `docs/stage6-contracts.md` 第 6 节）。
- **本地/云/混合**：本地采购（硬件一次性采购 + 能耗/运维）计入一次性/月度成本，既有资源的机会成本单列并标注，云 API 按单价×调用量计入月度，混合方案按分段求和；不计入的类别在 `excluded_categories` 显式列出，`included_categories` 说明哪些成本被纳入。
- **`unknown` 语义**：单价缺失、数量缺失、汇率缺失、单位不可换算、目录条目不存在（`pricing item ... not found in catalog snapshot`）时该成本行金额保持 `value_status=unknown`、上下限为 `null`、`basis` 写明原因；`CostEstimate.status=unknown` 时 `one_time`/`monthly` 必须都为 `unknown`，且按契约 `cost_items` 的金额统一为 `unknown`（逐行已知值保留在成本快照 `lines` 中）。**没有任何 `total` 字段**：未知金额不能与已知金额相加成伪造数字。`unknown` 永远不等于 0，也不等于允许。
- **预算判定**：`budget_assessments` 同时出现在推荐结果 `cost_estimate` 与报告 `cost_summary`（以及各档方案的成本估算）中，每项含 `name`、`period`（`one_time`/`monthly`）、`is_hard_cap`、`budget`、`cost`、`status`、`satisfied`、`overspend_risk`、`message`。口径：**硬上限**仅当成本**上限** ≤ 预算**下界**时才是 `within/satisfied=True`；成本下界 > 预算上限为 `exceeds`；区间跨界为 `crosses`；成本未知为 `cost_unknown`；预算金额未知为 `budget_unknown`。`crosses`/`cost_unknown`/`budget_unknown` 均不算满足（`satisfied=False`、`overspend_risk=True`），预算未知或成本未知绝不按 0、不按无限预算、不显示「预算内」。**软上限**超支保留候选并仅标 `overspend_risk`，不产生 `budget_exceeded` 排除；硬/软预算判定是展示与提示，规则引擎仍是排除/候选可行性的权威（如 `case_10` 硬预算为 0 的策略规则 `budget_exceeded`），预算判定不会恢复被硬约束/规则排除的候选。`budget_is_hard_cap=unknown` 时不生成预算判定（`budget_assessments` 为空，报告渲染「无评估记录…不视为满足」），并保留 `unknown_budget_boundary_confirmation` 等待确认；正式目录无价格导致阶段 6 回退阶段 3 时同样没有预算评估记录。
- **单位成本边界**：`unit_request`（单位请求成本）由每月请求量驱动（`unit_request_basis = request.monthly_requests`）；月请求量缺失/未知时 `unit_request` 为 `unknown`（不按 0）。`unit_task`（单位成功任务成本）需要显式 `successful_tasks_per_month` 输入：阶段 6 的 profile/wizard 尚未提供该输入，因此推荐/报告主链路 `unit_task=null`（未估算，不按 0）；直接调用 `cost_engine` 显式传入时才会计算。

#### 4.8.2 偏好软评分（`app/services/scoring_engine.py`）

- `budget_preferences.preference_ranking` 的四维顺序（`quality`、`cost`、`latency`、`ops_simplicity`）映射为版本化权重：第 1 名 0.4、第 2 名 0.3、第 3 名 0.2、第 4 名 0.1；排序缺失/重复/不完整时显式抛 `ScoringError`，**不默认某个维度最优**；未提供排序时默认四维各 0.25。
- 四维评分各自带 `basis`、`assumptions`、`sources`、`confidence`、`value_status`；`cost` 基于候选方案的 `CostEstimate`（同币种、同周期内比较，跨币种先换算，缺失/未知保持 `unknown`），`quality`/`ops_simplicity` 来自架构模板的确定性 rubric，`latency` 当前无目录证据时保持 `unknown`（不按 0、不虚假高分）。`weighted_score` 仅在四维均已知时给出数值，否则为 `null`；任何一维 `unknown` 时不做数值加总。
- **贡献与排序敏感性**：每维评分在报告中同时展示 `贡献 = score × weight`（如 `0.6 × 0.4 = 0.24`），并在四维全已知时核对贡献之和≈`weighted_score`；任一维 `unknown` 则贡献为 `unknown`（不按 0），无法核对。排序敏感性以相邻名次的加权分差（`margin`）表示：权重/单项评分变化超过该 margin 才可能改变名次；本报告不重新执行权重扰动。存在 `unknown` 维度时加权分为 `null`，排序敏感性无法计算（不按 0 处理）。
- 安全/权限/审计/人工复核等质量门与硬约束不进入可被权重抵消的质量信号；`infeasible` 候选在任何档位排名中被排除（硬约束不可抵消）。
- 三档目标：`economic = (cost, ops_simplicity)`、`balanced = weighted_score`、`high_quality = (quality, capability_completeness)`；同分按稳定 `template_id` 排序；候选不足时不复制、不放松约束，未生成档位写明原因（`minimum_viable_tier` 可为 `null`）。`tier_selector` 的 ranking 不合法（重复/缺候选/不可行/未知模板/未知档）显式抛 `TierSelectionError`；价格或评分为 `unknown` 无法排序时回退阶段 3 的固定架构偏好与填充顺序（阶段 3 行为保持）。
- 阶段 6 在 `Recommendation`/`RecommendationTrace`/`Report` 仅追加可选 `soft_scores`；不新增 `soft_preferences`/`dimension_weights`/`preference_score` 等字段，不新增 `soft/preference/weight` 入参。

#### 4.8.3 报告结构与导出（`app/services/report_engine.py`、`report_export.py`）

- 报告由已保存画像确定性生成（同输入 → 同 `report_id`/`report_digest`/字节），并持久化 6 类快照：`input`、`rule`、`catalog`、`price`、`formula`、`calculation`。`Report` 顶层包含 `id`、`schema_version`、`created_at`、`source_versions`、`trace_id`/`recommendation_id`、`status`、`tiers`、`minimum_viable_tier`/`minimum_plan`、`cost_summary`、`recalculation`、`sections`、`derived_parameters`、`poc_validation_steps`、各快照与 `traceability`、`confirmations`/`unknowns`/`missing_information`、`excluded_options`、`risks`、`no_solution` 等。
- 13 节顺序固定（`SECTION_ORDER`）：企业需求摘要 / 系统推导的技术参数 / 三档推荐方案及差异 / 组件、资源与成本 / 不推荐方案及原因 / 已知假设与风险 / 缺失信息 / PoC 验证步骤 / 输入、规则、目录和报告版本 / 输入三态清单与待确认项 / 成本口径与价格快照 / 估算/实测标识、置信度与复算方式 / 无合适方案时的结论与解除条件。
- **JSON 导出** = 纯 `Report` JSON（导出前按 `Report` 模型重新校验；测试另用已提交的 `contracts/report.schema.json` 做 JSON Schema 校验与负控）；导出文件名 `report_<digest>.json`。**HTML 导出**为单文件全转义（所有动态文本经 `_e` 转义，只拼接转义片段），CSP `default-src 'none'`，不加载脚本/外链；明确区分“估算 / 样本实测 / PoC 实测”，本阶段未执行 PoC，HTML 不含 PoC 实测结果并声明不构成合规认证、报价承诺或上线保证；test-only 价格数据在 HTML 与清单里显式标记。报告的成本摘要会渲染 `budget_assessments`（预算/成本区间、硬软上限、`status`、满足判定、超支风险、`message`；无评估记录时写明未执行预算判定、不视为满足，不按 0）以及 `unit_request`/`unit_task` 口径（`unknown`/`null` 显示未估算原因，不按 0），评分章节展示每维 `score × weight` 贡献与相邻名次敏感性 margin。导出的 manifest 是旁路 sidecar（不嵌入导出文件），记录 `export_id`、`format`、`media_type`、`artifact_digest`（导出字节 SHA-256）、`report_digest`、`test_only` 等；其中 `cost_snapshot_digest` 目前为 `null`（契约可选字段；追溯依赖 `cost_snapshot_id` 与持久化的 `price`/`formula`/`calculation` 快照），后续可回填摘要。
- **过期语义**：同一画像快照重复生成幂等（同 `report_id`/`created_at`/`saved_at`）；新的输入快照出现后旧报告标记 `stale`（`superseded_by_newer_input` 或动态 `newer_input_snapshot_available`），旧报告仍可读取但不能冒充最新；读取时校验 digest/id/calculation 一致，缺失或损坏 fail-closed。
- **报告 API**：`POST /api/v1/reports`（请求体只 `{"trace_id": "..."}`，201，幂等）生成并持久化；`GET /api/v1/reports?trace_id=...&include_stale=true|false` 列出摘要（按时间倒序；**默认排除 stale**，仅 `include_stale=true` 时包含过期报告）；`GET /api/v1/reports/{report_id}` 读取视图（Report + `freshness` + `downloads`）；`GET /api/v1/reports/{report_id}/download?format=json|html[&allow_stale=true]` 下载；`GET /api/v1/reports/{report_id}/manifest?format=json|html[&allow_stale=true]` 读取 sidecar 清单。**下载与清单**对过期报告默认返回 `409 report_stale`（`details` 含 `report_id`、`stale_reason`、`current_input_trace_id`、`allow_stale: true`），显式 `allow_stale=true` 才返回 200 并在响应头声明 `X-Report-Stale: true`/`X-Report-Freshness: stale`（`Cache-Control: no-store`，不会冒充最新）。所有报告响应带 `Cache-Control: no-store` 与 `X-Report-Id`/`X-Report-Digest`/`X-Report-Stale`/`X-Report-Freshness`/`X-Export-Id`/`X-Artifact-Digest`/`X-Report-Test-Only` 等头。错误码：`report_not_found`（404）、`report_generation_failed`（500）、`report_export_failed`（500）、`report_stale`（409）；错误不回显报告内容或被拒绝输入。

#### 4.8.4 固定 CLI 复算（`app/cli/recompute.py`）

```powershell
.\.venv\Scripts\python.exe -m app.cli.recompute --report-id <report_id> --db-path <sqlite 文件>
```

- 只使用报告持久化的快照（input/rule/catalog/price/formula/calculation）重算，**不读当前目录/规则/价格、不读时钟**；不重新请求 API。逐字段比较保存的 `report` 与重算结果，差异显式列出（`missing`/`unexpected`/`value_mismatch`，路径形如 `$.tiers[0].solution...`）；`$.created_at` 写入 `ignored_fields` 并说明原因（生成后不会变化、不参与复算）。比较受上限约束（`compared_field_count` 与 `compared_paths`/`truncated`），不会因报告过大而静默跳过。
- 输出 `RecomputeComparison` JSON：`status = matched` 时退出码 `0`，`mismatched` 时退出码 `1`，错误退出码 `2` 并在 stderr 输出 JSON（`error.code`：`report_not_found`、`snapshot_missing`、`snapshot_invalid`、`recompute_failed`、`invalid_arguments`，以及阶段 8 新增的数据库不可用/损坏 `storage_error`、`io_error`；错误时 stdout 为空）。快照缺失/损坏**显式报错**，不会静默改用当前目录；任意快照被篡改（如改价格或规则）会在读取/复算阶段 fail-closed 并报差异/`snapshot_invalid`。

#### 4.8.5 价格数据维护与限制

- 维护方式：编辑 `catalogs/pricing.yaml` 的价格条目（每条带 `id`、`version`、`price_unit`、`amount` 区间、`currency`、`region`、`effective_date`、`source` 等）与 `catalogs/hardware.yaml`；正式目录变更会改变目录快照与后续推荐/报告，不会修改历史报告（历史报告通过自身快照复算）。**禁止**为了“让 demo 好看”向正式目录写测试价格；测试/演示只用 `tests/fixtures/stage6/test_only_catalogs/`（导出与报告带 `test_only` 标记）。价格缺失时保持 `unknown`，不得填 0 或以“估算”名义编造。
- 限制：`latency` 评分在无目录证据时为 `unknown`、`weighted_score` 因此可能为 `null`；正式目录无价格时成本全为 `unknown`（但状态、缺失项与依据仍完整输出）、阶段 6 成本/评分回退阶段 3 且 `budget_assessments` 为空；profile/wizard 未提供「每月成功任务量」输入，主链路 `unit_task=null`（未估算，不按 0）；`unit_request` 缺少月请求量时为 `unknown`；`budget_is_hard_cap=unknown` 时不执行预算判定并保留待确认；报告只做确定性规划估算与 PoC 步骤建议，不执行 PoC、不构成合规认证/报价承诺/上线保证；`cost_snapshot_digest` 目前为 `null`（追溯依赖快照 id 与持久化快照）；不调用任何 LLM/外部服务。

#### 4.8.6 可复现体验路径

见 [`docs/demo-stage6.md`](docs/demo-stage6.md)（脚本 `docs/demo_stage6.py`）：路径 A（企业输入 → 负载估算 → 成本/评分 → 三档对比 → JSON/HTML 导出 → 报告 API 下载/清单 → CLI 复算）、A2（预算判定：硬上限满足/区间跨界/超预算与软上限超支）、路径 B（正式目录无价格、夹具缺单价、硬预算为 0、预算/授权 `unknown`、成本已知但月度预算 `unknown`）与路径 C（旧报告 stale：列表默认排除、下载/清单默认 409 与 `allow_stale=true` 放行）。脚本只写临时目录，价格仅来自 test-only 夹具。

### 4.9 阶段 7：PoC 实测协议、指标、合格校准与可追溯报告

阶段 7 在阶段 1～6 之上增量提供 PoC 协议/评测集、原始观测与不可覆盖存储、指标聚合、本地模拟探针、外部真实结果导入、通过判定与可比较性、合格实测校准与新推荐/报告复算、CLI/API/页面。**默认零外网、零付费调用；所有 `simulated` 结果只用于链路验证，绝不参与正式校准与正式报告。**

#### 4.9.1 契约与数据文件（`app/schemas/benchmark.py`、`app/services/benchmark_contracts.py`）

- 版本化契约（`schema_version = 1.0.0`）：`BenchmarkProtocol`（候选/环境/参数/负载/时延/指标/评分方法含 LLM-judge/阈值/统计），`EvalSet`/`EvalQuestion`（真值来源与人工复核、权限隔离/实时业务标记、评分规则），`RunManifest`/`BenchmarkRun`，`RawRequestObservation`，`AggregateMetrics`，`InvalidSample`，`MetricToEstimateMapping`/`CalibrationRecord`/`CalibrationLedger`。字段与口径见 [`docs/stage7-contracts.md`](docs/stage7-contracts.md)。
- 严格 JSON 加载器（只读、无副作用）：拒绝过大的文件、超深嵌套、重复键、`NaN`/`Infinity`；跨文档校验版本/摘要/单位；**被测模型生成的真值拒绝**；条件求值与校准可比性校验。
- 评测集：`EvalSet` 含题目、参考答案/关键点、期望文档或片段、来源与人工复核状态、权限隔离与实时业务标记；评分规则与阈值在协议中声明。生成模型不得充当自己评测题的真值来源。
- 本地文档库（API/页面只读加载）：`benchmarks/protocols/<document_id>.json`、`benchmarks/eval_sets/<document_id>.json`、`benchmarks/mappings/<document_id>.json`；document id 需匹配 `[A-Za-z0-9][A-Za-z0-9_.-]{0,127}`。仓库默认不预置文档，需自行放入或由脚本生成到该目录。

#### 4.9.2 指标口径（`app/services/benchmark_metrics.py`）

- **请求语义与分母**：`RequestMetricsRecord` 显式区分 `success`/`timeout`/`failure`/`error`/`invalid` 与缺失（`None`，区别于 `0`）。失败、超时、错误**保留在成功率/失败率/超时率与检索质量分母**中；`invalid` 单独计入 `invalid_ratio`。无效/缺失请求的时延不纳入统计、也不补 0。
- **检索**：`recall_at_k`、`hit_rate_at_k`、`precision_at_k`、`mrr`、`ndcg_at_k`（按协议声明输出，支持 @K 阈值）；空/过滤/错误/超时状态按 0 分保留在分母，`not_run`/`not_applicable` 单独计数；另统计 `question_missing`、`ground_truth_missing`、`empty_result`、`no_result`、`error`、`timeout`、`filtered`、`permission_filtered_result`、`permission_violation`（unknown）等计数。
- **答案**：`key_point_coverage`、`string_exact_match`、引用存在性（存在/支持/来源未知）、不支持答案（仅可回答题的非拒答样本）、拒答、人工复核完成度；人工复核未完成（pending/rejected）时 `human_review_complete=False`。
- **语义/LLM 评分**：仅通过 `summarize_optional_semantic_scores` 单独汇总，记录 judge 模型/版本/提示词版本/温度/局限，标注 `deterministic_metrics_modified=False`，**不进入确定性指标与阈值**。
- **性能**：首字/首 token 与完整回答分开统计；排队/驻留与 embedding/retrieval/rerank/generation 分阶段；P50/P95/P99/mean/min/max 带样本数与缺失数；分位数算法按协议 `linear_interpolation` / `nearest_rank`；单位 ms/s 显式换算。**没有时长时 `throughput=None`，不用均值代替 P95，不用首字时延代替完整回答时延。**
- **成本**：`usage × PriceSnapshot`（支持 `per_unit`/`per_1k`/`per_1m`）；usage 缺失或键集合不匹配 → `unknown`；零用量 → 已知 0；总成本分母为全部已测请求（含 invalid），`per_successful_task` 分母为成功请求；无价格快照 → `not_configured` 且成本字段为 `null`；币种不一致 → `currency_mismatch` 并标记定义问题。
- **判定**：`judge_verdict` 返回 `pass`/`fail`/`partial`/`invalid`/`unknown` 与结构化原因（`code`/`category`/`rule_id`/`metric_name`/`observed`/`threshold`）；优先级 `invalid > unknown > fail > partial > pass`。单位/指标未定义/多 k 歧义/统计量不匹配 → `invalid`；环境不可用、harness 失败、测试失败、人工复核未完成、无有效请求、协议或评测集身份不一致均 `invalid`；未知指标默认 `fail`（可按协议改为 `invalid`）。
- **可比较性**：`check_comparability` 校验协议 id/版本、评测集、指标、候选（模型/组件/配置）、硬件/环境与负载条件；不一致返回结构化原因（如 `candidates_mismatch`、`environment_mismatch`、`question_subset`），不同条件的指标不得直接比较。

#### 4.9.3 CLI（`app/cli/benchmark.py`，`python -m app.cli.benchmark`）

七个子命令，统一输出结构化 JSON，退出码 `0` 成功 / `1` 业务未通过（如未达阈值、校准时 `needs_new_test`）/ `2` 参数或执行错误；错误输出脱敏（路径显示 `[redacted_path]`，不回显正文、密钥、Cookie）：

```powershell
python -m app.cli.benchmark validate-protocol --protocol protocol.json
python -m app.cli.benchmark validate-eval-set --eval-set eval_set.json --protocol protocol.json
python -m app.cli.benchmark run --protocol protocol.json --eval-set eval_set.json --db-path poc.sqlite --run-id run-1
python -m app.cli.benchmark import --protocol protocol.json --eval-set eval_set.json --document results.json --db-path poc.sqlite --price-snapshot price.json
python -m app.cli.benchmark query-run --run-id run-1 --db-path poc.sqlite
python -m app.cli.benchmark compare --run-id-a run-1 --run-id-b run-2 --db-path poc.sqlite
python -m app.cli.benchmark calibrate --mapping mapping.json --protocol protocol.json --run-id run-1 --baseline-report-id <id> --baseline-estimates estimates.json --db-path poc.sqlite
```

- `run` 默认零网络、只走 `SimulatedAdapter`；安全上限默认 `max_requests ≤ 25`、并发 `≤ 2`、时长 `≤ 60s`；超出需 `--allow-high-load` 且必须同时给 `--max-cost`；硬上限 200 请求 / 8 并发 / 600s。
- 外部真实适配器默认拒绝：需 `--external --authorize-external --authorized-by ... --authorization-ref ... --allow-network` 才可构造；CLI 从不注入 transport，因此最终以 `adapter_not_configured` 失败关闭且不创建 run。
- `import` 走严格边界校验（schema、模拟冒充真实 `simulated_marked_as_real`、敏感材料、身份/版本不一致、重复键/NaN/超限），全程离线；`external_measured` 运行的 answer 正文不落库不输出。
- `calibrate` 仅对合格真实实测应用校准并复算；`simulated`/`partial`/`invalid`/`fail` 返回 `needs_new_test`（退出码 1），不写新报告。详见 [`docs/stage7-cli.md`](docs/stage7-cli.md)。

#### 4.9.4 API 与页面

- 前缀 `/api/v1/benchmarks`：协议/评测集/映射只读列表与详情、运行列表/详情（失败原因、`limit_reasons`）、按 `run_id`/`trace_id` 查询、原始观测与聚合、不可比较警告、指标来源（`estimate`/`document_sample`/`poc_measured`）、报告 provenance、报告复算、校准确认 `POST /api/v1/benchmarks/calibrations`（生成新推荐+新报告并返回追踪链接）以及校准版本查询。错误走统一 `{"error": {...}}` 结构（`benchmark_*` 错误码），不回显答案正文或密钥；外部策略默认零网络。
- 页面 `GET /benchmarks`：服务端渲染协议、运行、失败原因、结果、来源、可比较性警告与校准记录；纯本地模板+静态资源，无外网请求/CDN，不执行探针。
- 报告/推荐向后兼容地新增可选 `provenance`（默认 `null`）：`run_ids`、`benchmark_trace_ids`、`calibration_version_id`、`baseline_report_id`、`mapping_id`、`metric_changes`（估算前后值/实测值）、`ranking_impact`、来源摘要与链接；旧报告/旧推荐 ID、digest、字节不变。HTML/JSON 导出新增阶段 7 来源段落，区分估算/阶段 5 文档样本/阶段 7 PoC 实测及校准前后变化与是否影响推荐排序。

#### 4.9.5 合格校准条件与拒绝规则（`app/services/benchmark_calibration.py`）

- 仅接受 `origin=external_real`（`external_measured` 导入）且 `verdict=pass`、状态 `complete`、非 `simulated`/`partial`/`invalid`/`unknown` 的运行；原始观测与聚合摘要（sha256）及协议/评测集/价格快照可追溯一致；`simulated`（含模拟冒充真实）永不应用。
- 校验候选组件/配置、硬件、模型、精度、上下文、并发条件，以及映射条目 `required_conditions`、指标定义/单位/币种与当前估算匹配；映射字段缺失、多 k/聚合歧义、成本币种不一致、估算单位不匹配、映射必选条件未满足、被更新合格运行取代（stale）均拒绝。
- 拒绝时返回 `status=needs_new_test` 与结构化 `CalibrationReason`，**保留原估算，绝不归零**，不生成新报告/新推荐；只更新显式映射字段，其余 `unknown`/估算保持原来源，不发明新字段。
- 通过时写入新的只追加校准版本（`benchmark_calibration_versions`，触发器禁改删），保存估算/来源/新推荐 ID/新报告 ID/复算结果；生成的新推荐与新报告重新走资源/负载校验、成本、评分、三档推荐、报告与固定复算，score evidence 带 `run:`/`trace:`/`calibration:` 来源；旧画像/旧推荐/旧报告字节与 ID 不变。

#### 4.9.6 存储、安全限制与 adapter 能力

- 原始记录与聚合分表持久化且只写一次：`benchmark_runs`/`benchmark_observations`/`benchmark_run_aggregates`/`benchmark_invalid_samples`/`benchmark_run_events`（触发器禁止 UPDATE/DELETE 静默覆盖；终态 run 拒绝追加观测；run/候选/trace 不一致显式报错）；同协议同候选重跑生成新 run。记录协议版本、候选/环境/来源/硬件/价格/目录快照、开始结束时间、状态（`queued`/`running`/`complete`/`partial`/`failed`/`invalid`）、失败阶段、`limit_reasons`、指标元数据（单位/算法/置信度）与无效样本原因。
- Adapter 边界：`EvaluationAdapter` 显式接口；`SimulatedAdapter` 确定性本地模拟（关键位置标记 `simulated`，支持 miss/timeout/failure/invalid 行为）；`ExternalRealAdapter` 默认禁用，需 `ExternalAuthorization(enabled + authorized_by + authorization_ref + allow_network/allow_remote_endpoint)` 与已配置 transport，未授权 preflight 直接拒绝；外部运行剥离答案正文、错误文本脱敏，敏感键/路径拒绝落库。
- 输出脱敏：CLI/API/页面不回显答案正文、错误原文、密钥或 Cookie；导出与错误中的绝对路径统一脱敏。
- 默认零外网、零付费调用；当前真实探针 transport 未接入，外部运行只能通过离线严格导入 `external_measured` 文档得到。

#### 4.9.7 可复现体验路径

见 [`docs/demo-stage7.md`](docs/demo-stage7.md)（脚本 `docs/demo_stage7.py`）：路径 A 离线模拟探针（协议→执行→聚合→可比较性→模拟运行被拒校准）；路径 B 合成测试夹具的合格实测导入（口径校验→校准→新推荐/新报告→固定复算→旧报告不变）——**路径 B 的 `observations` / `external_real` run 是为验证「导入→校准→重新推荐→复算」链路而构造的合成测试夹具，`origin=external_measured` 仅用于契约/链路验证，不是真实模型或企业实测数据，不得作为真实 PoC/校准依据**；路径 C 被拒校准示例（partial 导入 `incomplete_measurement`、未达阈值 `verdict_not_pass`，均为合成夹具，均 `needs_new_test`、估算不归零）。脚本只写临时目录，价格/目录仅用 test-only 夹具。

## 5. API 概览

| 方法 | 路径 | 成功状态 | 说明 |
| --- | --- | --- | --- |
| GET | `/healthz` | 200 | 健康检查，返回应用版本与契约 `schema_version`（`1.0.0`） |
| POST | `/api/v1/company-profiles` | 201 | 校验 `CompanyProfile`，执行输入评估并保存不可变快照，返回 `profile` / `assessment` / `saved_at` |
| GET | `/api/v1/company-profiles/{trace_id}` | 200 | 按 `trace_id` 读取已保存快照，返回与保存时相同结构；不存在返回 404 |
| POST | `/api/v1/recommendations` | 201 | 请求体仅 `{"trace_id": "..."}`；基于已保存画像生成、持久化并返回 `Recommendation` JSON |
| GET | `/api/v1/recommendations/{recommendation_id}` | 200 | 读取已持久化的 `Recommendation`；不存在返回 404 |
| GET | `/api/v1/recommendations/{recommendation_id}/trace` | 200 | 读取完整确定性 trace（规则命中、候选排除、组件升级、能力要求、档位选择）；不存在返回 404 |
| POST | `/api/v1/reports` | 201 | 请求体仅 `{"trace_id": "..."}`；基于已保存画像生成并持久化 `Report`，同快照幂等；返回报告视图（Report + freshness + downloads） |
| GET | `/api/v1/reports` | 200 | 列出报告摘要（`trace_id` / `include_stale` 过滤；**默认排除 stale**，`include_stale=true` 才包含过期报告），按时间倒序 |
| GET | `/api/v1/reports/{report_id}` | 200 | 读取报告视图；不存在返回 404 `report_not_found` |
| GET | `/api/v1/reports/{report_id}/download` | 200 | `?format=json\|html[&allow_stale=true]` 下载导出产物；过期报告默认 409 `report_stale`，`allow_stale=true` 显式放行并在响应头声明 |
| GET | `/api/v1/reports/{report_id}/manifest` | 200 | `?format=json\|html[&allow_stale=true]` 读取旁路导出的 sidecar 清单；过期报告默认 409 `report_stale`，`allow_stale=true` 显式放行并在响应头声明 |
| GET | `/api/v1/benchmarks/protocols`（及 `/{document_id}`）、`/eval-sets`（及 `/{document_id}`）、`/mappings`（及 `/{document_id}`） | 200 | 阶段 7 本地文档库只读列表/详情，严格校验、无写操作；不存在返回 `protocol_not_found`/`eval_set_not_found`/`mapping_not_found` |
| GET | `/api/v1/benchmarks/runs`、`/runs/{run_id}`、`/traces/{trace_id}` | 200 | 阶段 7 运行列表/详情（含失败阶段、失败原因、`limit_reasons`、聚合结果）与按 trace 查询 |
| GET | `/api/v1/benchmarks/runs/{run_id}/observations`、`/protocol` | 200 | 原始观测与无效样本（不含答案正文）/ 运行绑定的协议快照 |
| GET | `/api/v1/benchmarks/runs/{run_id}/metric-sources` | 200 | 指标估算/阶段 5 文档样本/PoC 实测来源与校准前后值 |
| GET | `/api/v1/benchmarks/runs/{run_id}/comparability?other_run_id=...` | 200 | 与另一运行的不可比较警告（结构化原因） |
| POST | `/api/v1/benchmarks/calibrations` | 201 | 显式 `confirm=true` 的校准确认；仅合格实测应用，生成新推荐/新报告/校准版本与追踪链接（不合格返回拒绝原因，不产生新报告） |
| GET | `/api/v1/benchmarks/calibrations`、`/calibrations/{version_id}` | 200 | 校准版本列表/详情 |
| GET | `/api/v1/benchmarks/reports/{report_id}/provenance` | 200 | 报告阶段 7 来源（校准版本、run/trace、基线报告、指标变化） |
| POST | `/api/v1/benchmarks/reports/{report_id}/recompute` | 200 | 纳入已保存校准快照的报告固定复算与比较 |

接口行为约定：

- `POST` 请求体必须是完整的 `CompanyProfile` JSON（未知字段不接受）；校验失败返回 `422` 且**不写入数据库**，错误详情不回显用户输入值。
- 同一 `trace_id` 重复 `POST` 返回 `409`，已有快照保持不变，不覆盖。
- `blocked` 记录必须原样保存 `assessment`（含冲突码与字段路径），并在读取时原样返回；推荐、报告等下游阶段**不得**把 `blocked` 记录当作可推荐输入。
- 推荐 `POST` 请求体严格只接受 `trace_id`（`[A-Za-z0-9][A-Za-z0-9_.-]{0,127}`）；不存在的画像返回 `404 company_profile_not_found`；`blocked` 画像返回 `409 company_profile_blocked` 且**不生成、不持久化**推荐，错误 `details` 仅含 `profile_trace_id` 与 `hard_conflict_codes`。
- 推荐 `POST` 成功返回 `201` 与 `Recommendation` 契约 JSON（响应体直接是推荐文档）；重复调用同一画像快照幂等，结果完全一致，`recommendations` 表不新增行。
- 推荐与 trace 的读取均按 `recommendation_id` 查询；不存在返回 `404 recommendation_not_found`（`details = {"recommendation_id": "..."}`）。所有错误不回显画像内容或请求中的敏感文本。
- 报告 `POST /api/v1/reports` 请求体严格只接受 `trace_id`；画像不存在返回 `404 company_profile_not_found`，`blocked` 画像返回 `409 company_profile_blocked` 且不生成报告；同一画像快照重复调用幂等（同 `report_id`、`created_at`、`saved_at`），不新增行。报告读取/下载/清单不存在返回 `404 report_not_found`；下载与清单对过期报告默认 `409 report_stale`（`details` 含 `report_id`、`stale_reason`、`current_input_trace_id`、`allow_stale: true`），显式 `allow_stale=true` 才返回，响应头仍声明 `X-Report-Stale: true`；`GET /api/v1/reports` 的 `include_stale` 默认为 `false`（只列未过期），传 `include_stale=true` 才包含过期报告。报告类错误不回显报告内容或被拒绝输入。
- `unknown` 永远不会被当作“允许”；`unknown_fields` / `required_confirmations` 必须随快照返回并保留。
- SQLite 中 `trace_id` 为主键；查询一律使用参数化 SQL。
- 接口响应均为 JSON（`application/json`）；阶段 4 额外提供向导 HTML 页面 `GET /wizard`、`GET /wizard/{draft_id}`（以及 `/static/wizard/*` 静态资源），页面通过上述 `/api/v1/wizard/...` JSON 接口驱动。FastAPI 自带的 `/docs`、`/redoc`、`/openapi.json` 仍关闭，访问这些路径返回统一的 JSON `404`（`code = not_found`）。

错误响应统一为以下结构：

```json
{
  "error": {
    "code": "validation_error",
    "message": "Request validation failed.",
    "details": [{"field": "body.project.project_name", "message": "String should have at least 1 character", "type": "string_too_short"}],
    "trace_id": "3f2a8c1d..."
  }
}
```

- `trace_id`：请求跟踪号，与响应头 `X-Request-ID` 及服务端请求日志对应；客户端可用安全格式的 `X-Request-ID` 指定。
- `code`：稳定机器码。当前接口涉及：`validation_error`（422）、`company_profile_conflict`（409）、`company_profile_not_found`（404）、`company_profile_blocked`（409）、`recommendation_not_found`（404）、`recommendation_generation_failed`（500，内部失败时 fail-closed，不返回部分结果）、`internal_error`（500）；阶段 5 另涉及 `document_profile_invalid`（422，`details.errors` 为字段路径与固定消息，不含值）、`payload_too_large`（413，`details.max_bytes`）、`document_analysis_conflict`（409）、`document_analysis_not_found`（404）、`wizard_revision_conflict`（409）、`wizard_state_conflict`（409）、`wizard_recommendation_stale`（409）等；阶段 6 报告接口涉及 `report_not_found`（404）、`report_stale`（409，下载过期报告时需 `allow_stale=true`）、`report_generation_failed`（500）、`report_export_failed`（500）；框架级错误另使用 `not_found`（404）、`method_not_allowed`（405）、`conflict`（409）等通用映射。业务错误码集中定义在 `app/core/errors.py`。
- `details`：校验失败时为 `[{"field", "message", "type"}]` 列表（不含被拒绝的输入值）；公司画像冲突/不存在时为 `{"profile_trace_id": "..."}`；画像被阻塞时为 `{"profile_trace_id": "...", "hard_conflict_codes": [...]}`；推荐不存在时为 `{"recommendation_id": "..."}`；报告不存在时为 `{"report_id": "..."}`，报告过期时为 `{"report_id", "stale_reason", "current_input_trace_id", "allow_stale": true}`；其他情况可为对象、列表或 `null`。报告类错误不回显报告内容或被拒绝输入。
- 未捕获异常统一返回 `500`、`code = internal_error`、固定文案 `Internal server error.`、`details = null`；异常堆栈只写入服务端日志，不出现在响应中。

常见失败示例：

```json
{"error":{"code":"company_profile_conflict","message":"A company profile snapshot with this trace_id already exists and cannot be overwritten.","details":{"profile_trace_id":"example-company-profile-001"},"trace_id":"..."}}
```

```json
{"error":{"code":"company_profile_not_found","message":"Company profile snapshot not found.","details":{"profile_trace_id":"no-such-profile"},"trace_id":"..."}}
```

```json
{"error":{"code":"company_profile_blocked","message":"Company profile snapshot is blocked by hard conflicts and cannot be used to generate a recommendation.","details":{"profile_trace_id":"...","hard_conflict_codes":["data_egress_public_api_conflict"]},"trace_id":"..."}}
```

```json
{"error":{"code":"recommendation_not_found","message":"Recommendation not found.","details":{"recommendation_id":"rec_missing"},"trace_id":"..."}}
```

## 6. 日志、隐私与安全说明

- 使用标准库 `logging`，应用日志记录器为 `rag_planner`（请求日志为 `rag_planner.request`），默认输出到标准错误；级别由 `RAG_PLANNER_LOG_LEVEL` 控制。
- 应用请求日志（`rag_planner.request`）只包含元数据：`method`、`path`（不含查询串）、`status`、`duration_ms`、`trace_id`。
- **应用日志不记录**请求体、查询串、请求头、企业别名、项目名称或任何用户输入文本。
- README 中的启动命令带 `--no-access-log`，关闭 uvicorn 默认访问日志；该访问日志通常会记录包含查询串的请求行。若自行移除该参数，请知悉 uvicorn 会额外输出 `method + path?query + status`，但仍不会记录请求体、请求头、企业别名或用户输入文本。
- 未捕获异常的服务端堆栈只写入服务端日志，不写入 HTTP 响应。
- `app/core/html_safety.py` 提供 `escape_html_text`（基于 `html.escape(..., quote=True)`，并拒绝非字符串输入）。阶段 4 的向导页面由 Jinja2 模板渲染（开启自动转义），模板只嵌入元数据与草稿 JSON（存放在 `<script type="application/json">` 数据块中并转义 `</script>` 等序列），所有用户可控文本由原生 JavaScript 通过 `textContent` / DOM API 写入，不使用 `innerHTML`；API 仍只返回 JSON。
- 阶段 6 的 HTML 报告是单文件静态导出：所有动态文本经 HTML 转义后再拼入（不拼接未转义的用户文本/价格/名称），不包含 `<script>`、事件处理属性或外部资源；响应带 CSP `default-src 'none'`（仅允许内联样式）且 `Cache-Control: no-store`。JSON 导出为纯 Report JSON，不嵌入 manifest 或 HTML。报告 API 的错误响应不回显报告内容或被拒绝输入；`X-Report-Test-Only`/清单 `test_only` 标识 test-only 价格数据，避免把测试价格当作真实报价。
- 本版本不发起任何外部网络、大模型或云服务调用。
- 阶段 7 的 PoC 探针默认只运行本地确定性 `SimulatedAdapter`（零网络）；`ExternalRealAdapter` 默认禁用，未授权在 preflight 直接拒绝且不创建 run，CLI 从不注入 transport（以 `adapter_not_configured` 失败关闭）；外部结果导入全程离线并经受严格 schema/敏感材料/重复键/NaN/超限校验；外部运行不落库答案正文，错误/路径/密钥/Cookie 统一脱敏，页面 `/benchmarks` 只加载本地模板与静态资源。
- 阶段 8 安全/异常验证补充（`tests/security/` 83 项、`tests/drills/` 5 项、`tests/unit/test_reliability.py` 6 项、`tests/unit/test_report_store_failclosed.py` 9 项）：数据出域四字段 `unknown`/禁止/区域限制/本地处理授权边界、ACL/高风险/实时业务/成本偏好不能抵消硬约束、默认零外调静态审计 + `offline_guard`（仅放行回环本地 IPC，外调尝试 0）、请求/错误日志与数据库/导出最小化、HTML/报告/页面注入转义与 CSP、文件路径穿越/符号链接/越权/输出位置、导入 JSON 大小/深度/NaN/重复键/未知字段、统一错误不回显、数据库不可用与写失败/快照缺失或损坏/存储读取失败 fail-closed（报告新鲜度读取异常不再静默回退，改为可 `trace_id` 定位的 `500 internal_error`）、PoC 校准拒绝不归零、复算 CLI 失败退出码 2。阶段 8 最小修复：`tools/document_analyzer/office_parser.py:112` 拒绝 UTF-16/32 编码 DTD 绕过；`app/services/report_store.py` 收窄静默回退并移除新鲜度/过期判定的 `except Exception`；`app/cli/recompute.py` 显式处理 `sqlite3.Error`/`OSError`。证据见 [`docs/evidence/privacy-boundary.md`](docs/evidence/privacy-boundary.md)、[`injection-file-api.md`](docs/evidence/injection-file-api.md)、[`reliability.md`](docs/evidence/reliability.md)。
- **已知边界观察（不阻塞，但使用方应知悉）**：`404 company_profile_not_found` 按既有契约回显调用方传入的 `profile_trace_id`；应用请求日志记录 URL path（不含查询串，但路径参数可能出现在 path 中）；请求体大小/嵌套深度上限目前只覆盖向导写路径（1,000,000 字节 / 32 层），非向导 API 无全局 413 上限（超大请求最终由 Schema 校验拒绝且错误响应受限）；`unknown_security_rule_confirmation` 等确认码位于推荐层；外部 OCR/监控组件不在架构中；HTML/页面安全为 HTTP/静态/单测验证，**未做真实浏览器 DOM/CSP 执行验证**；SQLite 写满（真实 ENOSPC）未复现（以写失败注入等价覆盖）；产品无认证/授权/HTTPS/限流，仅限本机回环单用户试点。详见各证据文档 §"已知边界/残余风险"与第 13 节。
- **合规与表述边界**：系统验证结果只说明在离线测试/演练条件下行为符合契约；系统不宣称合规、认证、数据一定安全、性能一定满足生产或"推荐即采购决策"。合规/数据边界/适用性结论需企业安全/法务与业务负责人人工确认；人工确认项的当前状态以 [`docs/acceptance-matrix.summary.json`](docs/acceptance-matrix.summary.json) 与 [`docs/human-acceptance-checklist.md`](docs/human-acceptance-checklist.md) 为准，不得伪造签名或批准记录。

安全约定：

- **仅本地开发使用**：本版本没有认证、授权、HTTPS、限流或 CSRF 防护；请仅绑定 `127.0.0.1`，不要直接暴露到公网或不可信网络。
- **输入文本不作为 HTML 执行**：企业别名、项目名称、“其他”说明、分析结果等用户文本按 JSON 原样保存和返回；API 响应均为 `application/json`（`/docs`、`/redoc`、`/openapi.json` 已关闭）。向导页面仅在 `/wizard` 与 `/wizard/{draft_id}` 输出 `text/html`：服务端 Jinja2 自动转义，嵌入的 JSON 数据块转义危险序列，客户端 JS 用 `textContent` 渲染文本，不使用 `innerHTML` / `eval`；任何新增 HTML 渲染必须先经 `escape_html_text` 或等价自动转义，不得把用户文本拼接为标记。
- **不把 `unknown` 当允许**：`TriState`/未知字段保持原值；数据边界未知且使用公共 API 时，快照保留 `unknown` 并要求确认，不能视为合规。
- **`blocked` 草稿不可推荐**：硬冲突快照允许保存以便追溯，但只能作为被阻断的输入草稿，不能进入推荐或规划输出。
- **推荐相关错误不回显画像内容**：`blocked` 画像的 `409` 仅返回 `profile_trace_id` 与冲突码；`422` 校验错误只返回字段路径、消息与类型，不包含被拒绝的输入值。

## 7. 数据与 SQLite

表 `company_profiles` 定义：

```sql
CREATE TABLE IF NOT EXISTS company_profiles (
    trace_id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL,
    validation_status TEXT NOT NULL CHECK (validation_status IN ('ready', 'blocked')),
    created_at TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    assessment_json TEXT NOT NULL
);
```

- `validation_status` 取自 `assessment.status`；`created_at` 为画像中的创建时间；`saved_at` 为服务端首次保存的 UTC 时间（快照不可变，重复保存被拒绝）。
- `profile_json` / `assessment_json` 保存规范化后的 JSON 文本；读取时会按当前契约模型重新校验后再返回。
- 所有 SQL 使用 `?` 参数绑定（`app/db/connection.py`、`app/services/profile_store.py`、`app/services/recommendation_store.py`）。
- 默认数据库文件 `data/rag_planner.sqlite3` 与运行日志不提交到版本库（见 `.gitignore`）；`data/` 目录仅保留 `.gitkeep`。

表 `recommendations` 定义（`init_db` 幂等创建，另建 `trace_id` 索引）：

```sql
CREATE TABLE IF NOT EXISTS recommendations (
    recommendation_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'recommended',
        'partial',
        'no_suitable_solution',
        'blocked_by_hard_conflict'
    )),
    recommendation_json TEXT NOT NULL,
    trace_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    saved_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recommendations_trace_id ON recommendations (trace_id);
```

- `recommendation_id`：确定性派生主键（`rec_` + 32 位摘要，来自输入快照与规则 / 架构 / 目录版本）；`trace_id`：生成该推荐的已保存画像快照标识（仅作引用，无外键级联删除）。
- `schema_version` / `status`：取自 `Recommendation` 契约；`status` 受 CHECK 约束。
- `recommendation_json` / `trace_json`：规范化后的 `Recommendation` 与 `RecommendationTrace` JSON；读取时按契约模型重新校验，损坏或被篡改的行 fail-closed。
- `created_at`：等于 `Recommendation.created_at`（由画像 `created_at` 派生，确定）；`saved_at`：服务端首次持久化的 UTC 时间。同一 `recommendation_id` 重复保存幂等：保留首次 `saved_at`，不覆盖已有行。
- 只有 `ready` 画像会生成并持久化推荐；`blocked` 画像不写入 `recommendations`。

阶段 4 新增向导相关表（由 `init_db` 幂等创建）：

- `wizard_drafts`：`draft_id` 主键、`title`、`status`（`editing` / `submitting` / `submitted`）、`revision`（乐观锁，从 1 递增）、`current_step`（1~8）、`draft_data_json`、`latest_snapshot_trace_id`、`latest_recommendation_id`、`submitted_revision`、`created_at` / `updated_at`；提交时在同一事务内先占位 `submitting`，成功改为 `submitted`，失败回滚为 `editing`。
- `wizard_snapshots`：`trace_id` 主键（外键引用 `company_profiles.trace_id`）、`draft_id`、`draft_revision`、`draft_content_digest`、`input_snapshot_id`（`profile_` + 画像摘要）、`workload_profile_json`（完整换算结果）、`formula_registry_version`、`recommendation_id`、`stale` + `stale_reason`、`created_at`。快照行只追加不更新输入；草稿修改只把旧快照标为 `stale=1`（快照行本身保留）；`wizard_snapshots` 只存可追溯绑定与换算结果，画像本体仍保存在 `company_profiles`。
- 推荐本体仍由阶段 3 的 `recommendations` 表持久化；向导只记录“当前草稿最新快照 → 推荐”的绑定并校验引用一致性，跨草稿引用快照返回 `wizard_snapshot_mismatch`。

阶段 6 新增报告相关表（由 `init_db` 幂等创建；旧库的 `report_snapshots.kind` CHECK 会自动迁移为 6 类）：

- `reports`：`report_id` 主键、`recommendation_id`、`trace_id`、`status`、`input_snapshot_id`、`input_sha256`、`input_lineage`、`draft_id`、`report_json`、`recommendation_json`、`trace_json`、`report_digest`、`created_at`、`saved_at`、`stale`（0/1）、`stale_reason`、`stale_at`；按 `trace_id` 建索引。同一输入快照重复生成幂等（保留首次 `saved_at`）；新输入快照出现后旧报告只标记 `stale`，不覆盖、不删除，仍可读取与复算。
- `report_snapshots`：主键 `(report_id, kind)`，`kind` 取值 `input` / `rule` / `catalog` / `price` / `formula` / `calculation` 六类，`snapshot_id`、`schema_version`、`content_sha256`、`snapshot_json`、`created_at`，外键引用 `reports.report_id`。快照是报告复算的唯一输入；读取时校验摘要与引用一致，缺失/损坏 fail-closed。
- 报告与快照均只存规范化 JSON；读取时重新按契约校验。历史报告不被新的价格/规则/目录修改影响（复算只用自身快照），也不会因新输入而静默“变成最新”。

重置本地数据：停止服务后删除你配置的 SQLite 文件（默认 `data/rag_planner.sqlite3`），再重新执行初始化或启动即可；服务启动时会自动重建表结构。

### 版本、快照与追溯字段约定

- `app_version`：应用版本，当前为 `0.1.0`（见 `app/__init__.py`），由 `/healthz` 返回。
- `schema_version`：当前契约版本 `1.0.0`。`CompanyProfile.schema_version` 必须为 `1.0.0`；`/healthz` 的 `schema_version` 与 `company_profiles.schema_version` 列均记录该值；`InputAssessment.assessment_version` 同样为 `1.0.0`。
- `trace_id`：企业输入的业务标识与落库主键；同时服务端用请求跟踪号贯穿响应头 `X-Request-ID`、错误体 `error.trace_id` 与请求日志。请求跟踪号不等同于 `CompanyProfile.trace_id`。
- `created_at`：输入文档声明的创建时间；`saved_at`：服务端首次保存快照的 UTC 时间（ISO 8601，带 `Z`）。同一 `trace_id` 的快照不可变，重复提交返回 `409`，不会刷新 `saved_at`。
- `source_versions`：输入方标注的来源/规则版本信息，随 `profile_json` 原样保存；`assessment_version` 标识输入评估规则版本。
- 阶段 4 版本：草稿契约 `DRAFT_SCHEMA_VERSION = "1.0.0"`；负载换算 `formula_registry_version = "1.0.0"` 随快照保存；`wizard_snapshots.input_snapshot_id` 由规范化 `CompanyProfile` 摘要派生。向导读取推荐时返回的绑定信息包含 `snapshot_trace_id`、`input_snapshot_id`、`recommendation_id`、`input_trace_id`、`input_reference_snapshot_id`、`rule_set_id` / `rule_set_version` / `rule_snapshot_id`、`catalog_snapshot_id`、`calculation_snapshot_id`、`rule_versions`、`catalog_versions`、`architecture_versions`、`workload_formula_registry_version`、`workload_snapshot_id`、`workload_trace_id` 及 `stale` / `stale_reason`（推荐本体的 `Recommendation.source_versions` 仍沿用阶段 3 契约，未改动）。
- 快照由 `profile_json` 与 `assessment_json` 两列共同组成；读取时按当前契约模型重新校验后再返回，因此同一快照的规范化结果可重复、可追溯。

## 8. 契约与版本化数据

- 契约以运行时 Pydantic 模型为唯一真源，`contracts/` 下的 JSON Schema（Draft 2020-12）均由模型导出，不手工维护：
  - [`contracts/company_profile.schema.json`](contracts/company_profile.schema.json)：`CompanyProfile` 输入契约；
  - [`contracts/recommendation.schema.json`](contracts/recommendation.schema.json)：`Recommendation` 输出契约；
  - [`contracts/report.schema.json`](contracts/report.schema.json)：`Report` 输出契约；
  - [`contracts/document_profile.schema.json`](contracts/document_profile.schema.json)：阶段 5 `DocumentProfile` 统计画像输入契约（与 `CompanyProfile` 独立；运行时模型 `app/schemas/document_profile.py`，严格校验 `app/core/document_profile_validation.py`，示例 `examples/document_profiles/document_profile.example.json`）。
  - 阶段 6 新增 5 个契约：`contracts/scoring.schema.json`（`ScoringResult` / 权重与四维评分）、`contracts/cost_snapshot.schema.json`（`CostSnapshot` / `CostEstimate` 扩展与价格/汇率/公式引用）、`contracts/formula_registry.schema.json`（公式注册表 `formula_registry@1.0.0`）、`contracts/report_export.schema.json`（导出产物与 `ReportExportManifest`）、`contracts/recompute.schema.json`（`RecomputeComparison`）。`CostEstimate` 保持既有 17 字段与 `unknown=null` 语义、无 `total`，新增 10 个可选字段（`tax_inclusion`、`cost_snapshot_id`、`exchange_rate`、`cost_items`、`annual`、`unit_task`、`unit_task_basis`、`unit_request`、`unit_request_basis`、`budget_assessments`）；`Recommendation`/`RecommendationTrace`/`Report` 仅追加可选 `soft_scores`。预算判定模型（`BudgetAssessment`/`BudgetStatus`）与 `CostQuantity` 在 `app/schemas/costing.py`，并随 `cost_snapshot`/`recommendation`/`report` 契约导出。详细字段与不变式见 `docs/stage6-contracts.md`。
- 重新生成与一致性校验：

```powershell
python scripts/export_contracts.py --contract all
python scripts/export_contracts.py --contract all --check
```

`--check` 在已提交契约与模型不一致时以非零状态退出，适用于 CI/提交前检查；也可用 `--contract company_profile --check` 等只检查单个契约。

- `Recommendation.tiers` 必须包含 `economic`、`balanced`、`high_quality` 各一次；契约**不要求数组顺序**，消费方应按 `tier` 名称匹配（`x-semantics.tiers` 已注明）。
- JSON Schema 表达结构子集；跨字段不变量（如条件必填、区间下限 ≤ 上限、`unknown` ⇔ 上下限为 `null`、生成方案不得重复、trace/版本一致性、tiers 三档集合等）由运行时 Pydantic 校验强制。`--check` 与契约测试保证导出的 Schema 与模型同步，但不替代运行时校验。

- 目录说明：

| 目录 | 用途 |
| --- | --- |
| `app/` | FastAPI 应用、配置/日志/错误、契约模型、校验与输入评估、SQLite 持久化 |
| `contracts/` | 版本化 JSON Schema 契约 |
| `catalogs/` | 版本化基础数据目录（YAML/JSON） |
| `architectures/` | 架构模板（YAML） |
| `rules/` | 规则定义（YAML） |
| `cases/` | 标准案例与期望结果 |
| `examples/` | 可直接发送的 API 示例请求体 |
| `scripts/` | 契约导出等辅助脚本 |
| `tools/` | 阶段 5 离线本地文档分析器（`analyze_documents.py` 与 `document_analyzer/`，纯标准库、只读解析） |
| `tests/` | 单元测试、契约测试、标准案例测试与端到端 API 测试 |
| `examples/document_profiles/` | 阶段 5 `DocumentProfile` 示例（`examples/*.json` 仍全部为 `CompanyProfile` 示例） |
| `data/` | 本地运行时 SQLite 与日志（不提交，仅 `.gitkeep`） |

当前 `catalogs/`（3 个目录与 `snapshots/catalog-snapshot-initial.json`）、`architectures/`（4 套模板）、`rules/`（15 条约束、3 条策略与 4 条推荐规则，分文件 `constraints.yaml` / `policies.yaml` / `recommendations.yaml`）、`cases/`（10 个案例、11 个变体的定义/期望与 `cases/README.md`）均已交付，并可由 `app/services/catalog_loader.py`、`app/services/case_loader.py` 加载校验；`examples/` 提供可直接发送的示例请求体。推荐输出与 trace 的运行时模型分别为 `app/schemas/recommendation.py` 与 `app/schemas/recommendation_trace.py`（`RecommendationTrace` 的版本为 `1.0.0`）。新增或修改契约后请重新导出并提交 `contracts/` 下对应的 JSON Schema。

## 9. 测试

在项目根目录执行：

```powershell
python -m pytest
```

常用子集：

```powershell
python -m pytest tests/unit tests/contracts -q
python -m pytest tests/e2e/test_company_profiles_api.py -q
python -m pytest tests/e2e/test_recommendations_api.py tests/unit/test_recommendation_store.py -q
python -m pytest tests/unit/test_workload_profiling.py tests/unit/test_wizard_formula_contract.py -q
python -m pytest tests/unit/test_wizard_store.py tests/unit/test_wizard_web.py -q
python -m pytest tests/e2e/test_wizard_api.py tests/e2e/test_wizard_pages.py tests/e2e/test_wizard_integration.py -q
python -m pytest tests/unit/test_request_limits.py -q
python -m pytest tests/unit/test_document_profile_contract.py tests/unit/test_document_analysis.py -q
python -m pytest tests/unit/test_document_analyzer.py -q
python -m pytest tests/e2e/test_document_analysis_api.py tests/e2e/test_document_analysis_flow.py -q
python -m pytest tests/unit/test_document_upload.py tests/e2e/test_document_upload_api.py -q
python -m pytest tests/unit/test_stage5_acceptance.py -q
python -m pytest tests/unit/test_stage6_contracts.py tests/unit/test_cost_engine.py tests/unit/test_scoring_engine.py tests/unit/test_tier_selection.py tests/unit/test_recommendation_budget.py -q
python -m pytest tests/unit/test_report_engine.py tests/unit/test_report_export.py tests/unit/test_report_store.py tests/unit/test_recompute.py -q
python -m pytest tests/e2e/test_report_api.py tests/unit/test_wizard_web.py -q
python -m pytest tests/unit/test_stage7_contracts.py tests/unit/test_stage7_metrics.py tests/unit/test_stage7_runtime.py tests/unit/test_stage7_calibration.py tests/unit/test_stage7_cli.py tests/unit/test_stage7_qa.py tests/e2e/test_benchmark_api.py -q
python -m pytest tests/security -q
python -m pytest tests/drills -q
python -m pytest tests/unit/test_reliability.py tests/unit/test_report_store_failclosed.py -q
python scripts/validate_acceptance_matrix.py --matrix docs/acceptance-matrix.yaml
python -X utf8 scripts/verify_release_candidate.py --output docs/evidence/release-candidate-run.json
python docs/demo_stage6.py
python docs/demo_stage7.py
```

- 2026-12-16 实测：全量 `python -m pytest -q` 为 **1712 passed**（任务基线 1522；阶段 1–5 全部既有测试保留并通过；阶段 6 专项测试文件共 191 项：契约 21、成本 60、评分 39、档位 22、推荐预算 9、报告引擎 11、导出 8、存储 7、复算 10、报告 API 4；现有 `test_wizard_web.py` 27 项中亦含阶段 6 页面断言）；`python scripts/export_contracts.py --contract all --check` 9 个契约全部匹配运行时模型（退出码 0）。
- 2026-12-16 阶段 7 实测（在 1712 基线之上增量，阶段 1～6 测试全部保留、未放松阈值或改写旧预期）：全量 `python -m pytest -q` 为 **2015 passed, 1 warning**（warning 为 starlette/anyio 弃用提示）；阶段 7 专项测试共 303 项：契约 105、指标 60、运行时 45、校准 17、CLI 45、独立验收 `test_stage7_qa.py` 18、API/页面端到端 `tests/e2e/test_benchmark_api.py` 13（1712 + 105 + 60 + 45 + 17 + 45 + 18 + 13 = 2015）。`docs/demo_stage7.py` 退出码 0。
- 阶段 8 离线回归基线（干净副本 + 全新 venv + 剥离环境变量；完整流程与最近一次运行记录见 [`docs/evidence/release-candidate.md`](docs/evidence/release-candidate.md) 与 [`docs/evidence/release-candidate-run.json`](docs/evidence/release-candidate-run.json)，文件数、耗时、摘要与历史运行节点以运行记录为准）：全量 `python -m pytest -q` 为 **2118 passed, 1 warning**（1 个第三方 starlette/anyio 弃用警告；0 failed）；`python scripts/export_contracts.py --contract all --check` 退出码 0；`docs/demo_stage6.py` / `docs/demo_stage7.py` 退出码 0。在阶段 7 的 **2015** 基线之上新增 **103** 项且既有测试全部保留、未删除、未放宽断言：`tests/security/` 83 项（隐私/边界 `tests/security/` 54 + 注入/文件/API 29，分布在 10 个测试文件 + `conftest.py`）、`tests/drills/` 5 项（端到端脱敏演练）、`tests/unit/test_reliability.py` 6 项、`tests/unit/test_report_store_failclosed.py` 9 项；2015 + 103 = 2118。历史运行节点、复现观察与瞬时失败记录见 [`docs/evidence/independent-review.md`](docs/evidence/independent-review.md) 与 [`docs/evidence/reliability.md`](docs/evidence/reliability.md)；遇到瞬时失败先单独重跑确认并保留证据、不得删除或放宽测试。
- 2026-12-18 阶段 5 本机上传临时分析增量：在 2118 基线之上新增 **16** 项测试（`tests/unit/test_document_upload.py` 7 项、`tests/e2e/test_document_upload_api.py` 8 项、`tests/e2e/test_wizard_pages.py::test_step7_upload_flow_imports_document_profile_and_keeps_manual_fields` 1 项），全量 `python -m pytest -q` 为 **2134 passed, 1 warning in 177.83s**（warning 为 starlette/anyio 弃用提示）。期间曾出现 `tests/unit/test_stage7_runtime.py::test_request_timeout_limit_records_timeout` 在整机负载下瞬时超时失败（elapsed 1.75s > 0.5s），单独重跑通过，随后完整复跑通过；未修改该阶段 7 测试或阈值。上传服务改用 `multiprocessing` spawn 子进程（满足安全审计“不导入 subprocess”），超时/失败映射、并发限制与临时文件清理由上传 API/单元测试覆盖。
- pytest 配置见 `pyproject.toml`：`testpaths = ["tests"]`、`pythonpath = ["."]`。
- 所有测试使用 pytest 临时目录（`tmp_path`）创建临时 SQLite 数据库，不会写入或污染项目 `data/`。
- 覆盖范围：配置解析与路径规则、日志初始化与隐私（请求日志不含请求体/查询串/别名/输入文本）、统一错误响应（422/404/405/409/500）、文档端点关闭回归（`/docs`、`/redoc`、`/openapi.json` 返回统一 JSON 404）、`escape_html_text`、`init_db` 幂等与 CLI 输出；`CompanyProfile`、`Recommendation`、`Report` 契约与 JSON Schema 一致性（含 tiers 顺序不敏感的回归）；输入评估（未知字段、硬冲突、确认项、边界值）；企业画像保存/读取端到端（201/409/404/422、SQLite 列值、HTML 文本按 JSON 往返、参数化查询）；4 套架构模板、模型/硬件/价格目录、约束/策略/推荐规则与 CatalogSnapshot 的加载与一致性；10 个标准案例/11 个变体的定义、期望、加载与交叉校验（含负例）；阶段 3 规则求值（Kleene 三态、fail-closed）、四套架构候选、硬约束过滤、能力补齐、档位选择、成本 `unknown`、trace 可追溯与确定性；推荐持久化（`recommendations` 幂等建表、重复保存不刷新 `saved_at`、损坏行 fail-closed）；推荐 API 端到端（201 生成、读取与 trace、幂等重复调用、404/409/422 统一错误与无敏感回显、四套架构经 API 往返）；阶段 4 负载与文档规模换算（区间算术、`unknown` 透传、峰值系数表、Token/时延/并发、文档全量/样本外推、失败文件不按 0、公式与峰值系数契约锁）、向导草稿存储（八步校验、乐观锁、状态迁移、跨草稿引用、重复提交、blocked/unknown/no_suitable/stale）、向导 API 与页面端到端（新建草稿→填写八步→保存→刷新恢复→提交→推荐展示、前后端校验一致性、条件字段与隐藏值清理、多组设备、转义、分析结果导入的格式/大小/嵌套深度拒绝、请求体限额 413/422、旧结果过期、结果绑定 trace_id/快照/规则/架构/目录版本）。
- 阶段 5 覆盖范围：`DocumentProfile` 契约与 JSON Schema / 运行时校验一致性；离线分析器（PDF 文本层/扫描/加密/损坏/超时、DOCX/DOCM/PPTX/PPTM/XLSX/XLSM 安全解析与 DTD/XXE/宏/外部关系防护、TXT/Markdown/HTML/图片、未知与旧格式、空文件、权限拒绝/消失模拟、分层抽样可复现与层记录、长文档页抽样 `page_sample`、试验分块与启发式 token、全量外推与置信度/未知语义、符号链接/junction/`..`/输出位置/超限/目录规模负例、恶意 HTML/OOXML 不执行不加载、超深与恶意 JSON、源目录内容与时间戳不变、零网络静态与运行时检查）；`tests/unit/test_stage5_acceptance.py` 独立验收回归覆盖真实中英文混合样本、CLI 输出经 JSON Schema 与运行时校验可重新加载、全链路真实样本目录 → CLI → 导入 → 负载/存储估算 → 推荐 → 新版本导入后旧快照/旧推荐不变且 stale；`tests/e2e/test_document_analysis_flow.py` 用真实临时样本运行上述体验路径。
- 阶段 6 覆盖范围：
  - 契约与夹具（`tests/unit/test_stage6_contracts.py`）：新 5 个契约与 JSON Schema 一致性、`CostEstimate` 既有字段与 `unknown=null`/无 `total` 语义、`Recommendation`/`Trace`/`Report` 仅追加可选 `soft_scores` 的兼容性、test-only 价格夹具校验与正式目录仍无价格；
  - 成本（`tests/unit/test_cost_engine.py`，60 项手算）：一次性/月度/年度/单位任务、本地采购/既有资源机会成本/云 API/混合分段、上下限区间、币种换算与缺汇率、缺价格/缺请求量/缺单价/未知数量、`unknown` 不按 0、部分项、硬预算内/超/跨界与软目标、预算评估 `within`/`crosses`/`cost_unknown`/`budget_unknown`、`unit_request` 口径、快照不可变与缺失项；
  - 推荐/报告预算接入（`tests/unit/test_recommendation_budget.py`，9 项）：硬上限内/区间跨界/超预算、软上限超支保留候选且不产生 `budget_exceeded` 排除、成本 `unknown` 不算满足、预算金额 `unknown` 不按 0/无限、`budget_is_hard_cap=unknown` 不生成判定并保留待确认、阶段 3 回退无价格时 `budget_assessments` 为空、`unit_request`/`unit_task` 边界；
  - 评分与档位（`tests/unit/test_scoring_engine.py` 39 项、`tests/unit/test_tier_selection.py`）：四排序 + 默认均衡、权重/总分/同分稳定 tie-break、缺失/重复/不完整排序显式报错、`unknown` 不虚假最优、安全/硬约束不抵消、改权重/依据产生可辨别变化、三档目标排序与候选不足不复制、非法 ranking 显式错；
  - 报告与安全（`tests/unit/test_report_engine.py`、`test_report_export.py`、`test_report_store.py`、`tests/e2e/test_report_api.py`）：13 节顺序、数字来源/公式/快照可追溯、估算与实测标签、预算/单位成本/评分贡献与敏感性渲染（`unknown` 不按 0）、JSON 导出通过已提交 `contracts/report.schema.json` 校验（含缺字段/多字段/错类型负控）、HTML 全转义与脚本注入负控、CSP、manifest/字节摘要一致、同快照幂等、新输入使旧报告 stale 且不冒充最新、列表默认排除 stale、下载与清单过期 409 与 `allow_stale` 显式放行、缺失/损坏快照 fail-closed、错误不回显内容；
  - 确定性与回归（`tests/unit/test_recompute.py`、`tests/cases/test_recommendation_flow.py` 等）：同快照重复一致、CLI 固定复算（matched exit 0 / mismatched exit 1 / 错误 exit 2）、篡改已保存价格或规则快照 fail-closed、快照缺失显式报错不静默用新目录、阶段 3 标准案例/安全规则/无合适方案/软偏好旧断言兼容继续通过（只允许可选 `soft_scores`，仍禁止旧字段与新增参数）。LLM 关闭或故障不影响：实现本身不调用任何 LLM/网络。
- 阶段 7 覆盖范围：`tests/unit/test_stage7_qa.py`（18 项独立验收）覆盖手算 Recall@K / Hit Rate@K / MRR、P50/P95/吞吐/成功率/单位成本、首字与完整时延区分、超时/失败/空结果/partial、不同分母与删除失败请求的辨别力、`simulated`/`partial`/`invalid`/`fail` 不可校准且估算不归零、协议/模型/硬件不一致禁止比较、旧报告/旧推荐不可变、原始观测可重复聚合、合格实测校准后新推荐/新报告/固定复算、默认零外网与输出/落库脱敏；其余阶段 7 测试覆盖契约、指标、运行时不可覆盖存储、校准、CLI 与 API/页面，`docs/demo_stage7.py` 可复现路径 A/B 与被拒校准案例 C。
- 阶段 8 覆盖范围：
  - 隐私与数据边界（`docs/evidence/privacy-boundary.md`，54 用例）：数据出域四字段分别授权与组合（显式 false/unknown/区域限制/本地处理授权不外推外部分析）、外部 OCR/模型/监控授权边界（当前架构无对应组件）、ACL/高风险/实时业务/成本偏好不可抵消硬约束、`blocked`/`unknown` 保守分支、默认零外调（静态审计 + `offline_guard` 全程仅放行回环本地 IPC + `ExternalRealAdapter` fail-closed + CLI 授权门槛）、请求/访问日志与数据库/导出最小化、错误不回显；未改产品代码。
  - 注入、文件与 API 负控（`docs/evidence/injection-file-api.md`，29 用例 + 3 负控）：报告/清单/向导页面 HTML 注入与 `textContent`/CSP、`<script>`/事件属性/`javascript:`/外部资源转义、文件路径穿越/符号链接/junction/越权读取/只读/输出位置/资源上限、导入 JSON 大小/深度/schema/未知字段/NaN/重复键、统一错误不回显与 `/docs` 关闭；最小修复 `tools/document_analyzer/office_parser.py:112` 拒绝 UTF-16/32 编码 DTD 绕过；3 个负控在临时还原旧实现时按预期失败并已复原。未做真实浏览器 DOM/CSP 执行验证。
  - 可靠性与异常（`docs/evidence/reliability.md`，`tests/unit/test_reliability.py` 6 项 + `tests/unit/test_report_store_failclosed.py` 9 项）：数据库不可用/写失败、快照缺失/损坏、报告存储与 fresh/stale 读取失败 fail-closed（可 `trace_id` 的 `500 internal_error`，不再静默回退/标 fresh）、PoC 模拟不可校准/拒绝不归零、复算 CLI 显式错误退出码；最小修复：复算 CLI 数据库异常 `storage_error`/`io_error` 退出码 2、`report_store` 两处静默回退收窄、`_db_row_to_record` 移除 freshness/staleness 的 `except Exception`。负控均还原源码并校验哈希。
  - 端到端脱敏演练（`tests/drills/test_pilot_drills.py` 5 项、`docs/evidence/e2e-drills.md`）：正常路径（草稿→快照→本地文档分析→三档→报告→复算，含部分失败显式表达）、未知数据边界保守分支→补充确认→新输入→旧报告保留并 stale、无合适方案（硬预算冲突）→展示排除原因/解除条件→偏好重排仍不强行出方案、PoC 模拟不可校准→导入合格实测（测试夹具，验证链路非真实实测）→新推荐/报告/复算→追溯、安全负控（注入/越界路径/恶意文件/未授权外发均被阻止）；全程离线脱敏，附 trace 与文件证据。
  - 发布候选与可复现性（`scripts/verify_release_candidate.py`、`docs/release-candidate.md`、`docs/evidence/release-candidate*`）：干净副本 + 全新 venv + 剥离环境变量下的 37/37 项离线检查；最近一次运行的 `generated_at`、`release_input_digest`、干净副本文件数、测试耗时、检查结果与发布判定以 [`docs/evidence/release-candidate-run.json`](docs/evidence/release-candidate-run.json)、[`docs/evidence/release-candidate.md`](docs/evidence/release-candidate.md) 和 [`docs/release-candidate.md`](docs/release-candidate.md) 为准；两轮独立新库端到端得相同推荐正文/追溯摘要、相同 `report_id`、规范化（仅去 `created_at`）报告摘要一致、JSON/HTML 导出一致（仅时间戳差）、固定复算 `matched`（逐字段 0 差异）；默认 `data/` 0 行污染、无游离 sqlite/日志；依赖阻塞 `RC-BLOCK-01/02` 待批准。
  - 验收矩阵（`docs/acceptance-matrix.yaml`、`docs/acceptance-matrix.summary.json`、`scripts/validate_acceptance_matrix.py`）：覆盖输入与向导快照、硬约束与 unknown、三档/无合适方案、负载/文档/成本/评分、报告、PoC/校准、隐私/安全/异常、可复现性/安装运维、合规与人工确认；每项含验收类型、需求来源、证据、状态与负责人；`not_applicable` 候选单列并说明理由，未经用户明确确认不得改为 `not_applicable`；条目数、分类统计与当前逐项状态（含人工确认与 NA 候选）以 [`docs/acceptance-matrix.summary.json`](docs/acceptance-matrix.summary.json) 与 [`docs/acceptance-matrix.yaml`](docs/acceptance-matrix.yaml) 为准；校验脚本检查 YAML 可解析、字段齐全、ID 唯一、需求来源行号在文档行数内等，变异负控按预期失败。矩阵初始基线全部条目 `pending`，由后续回填证据，不擅自把 failed/待确认改成通过或 not_applicable。
- `tests/contracts/test_company_profile_schema.py` 会读取仓库根目录的 `RAG_Planner开发计划.md` 附录 A 校验字段覆盖，因此该文件必须随仓库存在，不可删除或忽略。
- 首次运行前确认依赖与虚拟环境：`python` 指代能导入 `pytest` 的解释器（未激活虚拟环境时使用 `.\.venv\Scripts\python.exe -m pytest`）。

## 10. 当前目录结构

```text
RAG_Planner/
├── app/
│   ├── __init__.py
│   ├── main.py                 # create_app(settings) 工厂 + app；lifespan 初始化数据库；注册路由与中间件
│   ├── api/
│   │   ├── __init__.py
│   │   ├── health.py           # GET /healthz
│   │   ├── company_profiles.py # CompanyProfile 保存/读取接口
│   │   ├── recommendations.py  # 推荐生成/读取/trace 接口
│   │   ├── wizard.py           # 阶段 4 向导 API（/api/v1/wizard）
│   │   ├── reports.py          # 阶段 6 报告生成/读取/列表/下载/清单接口
│   │   └── benchmarks.py       # 阶段 7 协议/运行/校准/报告来源与复算接口（/api/v1/benchmarks）
│   ├── cli/
│   │   ├── recompute.py        # 阶段 6 固定复算 CLI（python -m app.cli.recompute）
│   │   └── benchmark.py        # 阶段 7 独立 CLI（python -m app.cli.benchmark）
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py           # 环境变量配置与路径解析
│   │   ├── errors.py           # 统一 JSON 错误响应与异常处理器
│   │   ├── logging.py          # 日志初始化、请求日志中间件、X-Request-ID
│   │   ├── request_limits.py   # 向导写请求体大小与 JSON 嵌套深度限制
│   │   └── html_safety.py      # escape_html_text
│   ├── db/
│   │   ├── __init__.py
│   │   ├── connection.py       # sqlite3 连接辅助与参数化约定
│   │   └── init_db.py          # 幂等建表；python -m app.db.init_db
│   ├── schemas/
│   │   ├── __init__.py
│   │   ├── architectures.py    # 架构模板契约模型
│   │   ├── cases.py            # 标准案例定义/期望契约模型
│   │   ├── catalogs.py         # 目录/规则快照契约模型
│   │   ├── common.py           # 公共枚举/字段类型（三态、区间、状态等）
│   │   ├── company_profile.py  # CompanyProfile 契约模型与 JSON Schema 导出
│   │   ├── field_specs.py      # 字段约束的契约/UI 元数据
│   │   ├── input_validation.py # InputAssessment 与规则化输入评估
│   │   ├── policy_rules.py     # 阶段 3 策略规则契约模型
│   │   ├── recommendation.py   # 推荐结果契约模型
│   │   ├── recommendation_trace.py # 推荐过程确定性 trace 契约模型
│   │   ├── report.py           # 报告契约模型
│   │   ├── report_export.py    # 阶段 6 导出产物与 sidecar 清单契约
│   │   ├── benchmark.py        # 阶段 7 PoC 协议/评测集/原始观测/聚合/校准契约
│   │   ├── benchmark_provenance.py # 阶段 7 报告/推荐 provenance 契约
│   │   ├── scoring.py          # 阶段 6 偏好权重与四维软评分契约
│   │   ├── costing.py          # 阶段 6 成本快照/价格/汇率/公式引用契约
│   │   ├── rules.py            # 约束/推荐规则契约模型
│   │   └── workload_profile.py # 负载/文档换算结果与公式追溯契约
│   └── services/
│       ├── __init__.py
│       ├── architecture_candidates.py # 四套架构候选、能力补齐与可行性
│       ├── case_loader.py      # 标准案例加载与交叉校验
│       ├── catalog_loader.py   # 目录/架构/规则加载与 CatalogSnapshot
│       ├── cost_engine.py      # 阶段 6 确定性成本计算与不可变 CostSnapshot
│       ├── profile_store.py    # SQLite 快照保存/读取
│       ├── recommendation_engine.py # 确定性推荐主流程（规则→候选→档位→方案）
│       ├── recommendation_store.py  # 推荐生成编排、持久化与读取
│       ├── recompute.py        # 只用保存快照逐字段复算
│       ├── report_engine.py    # Report 严格生成（13 节、成本/评分/追溯）
│       ├── report_engine_helpers.py # 报告生成辅助（章节/差异/三档摘要）
│       ├── report_export.py    # JSON/HTML 导出与 manifest
│       ├── report_store.py     # 报告与六类快照持久化、过期与校验
│       ├── rule_evaluator.py   # 规则求值器（Kleene 三态）
│       ├── scoring_engine.py   # 阶段 6 偏好权重映射与四维软评分
│       ├── tier_selector.py    # 三档方案选择
│       ├── wizard_store.py     # 草稿/不可变快照/推荐绑定与八步校验
│       ├── workload_profiling.py # 负载与文档规模换算纯函数
│       ├── benchmark_contracts.py # 阶段 7 严格 JSON 加载器与跨文档校验
│       ├── benchmark_metrics.py # 阶段 7 指标聚合、判定与可比较性
│       ├── benchmark_store.py  # 阶段 7 不可覆盖 run/观测/聚合/事件存储
│       ├── benchmark_adapters.py # 阶段 7 SimulatedAdapter/ExternalRealAdapter 边界与导入校验
│       ├── benchmark_runner.py # 阶段 7 受控探针执行、限额与外部导入
│       ├── benchmark_calibration.py # 阶段 7 合格校准、新推荐/报告与复算
│       ├── benchmark_library.py # 阶段 7 本地文档库只读加载
│       ├── benchmark_provenance.py # 阶段 7 指标来源与校准 provenance
│       └── benchmark_views.py  # 阶段 7 页面/API 视图组装
│   ├── web/
│   │   ├── pages.py            # GET / → /wizard、/wizard、/wizard/{draft_id}、/benchmarks
│   │   ├── forms.py            # 从 Pydantic x-ui 元数据生成八步表单树
│   │   └── labels.py           # 中文标签
│   ├── templates/
│   │   ├── wizard.html         # 仅嵌入 meta/drafts JSON 并自动转义
│   │   └── benchmarks.html     # 阶段 7 只读查看页
│   └── static/
│       ├── wizard/
│       │   ├── wizard.js       # 原生 JS：schema 渲染、条件显隐、自动保存、提交与结果展示
│       │   └── wizard.css
│       └── benchmarks/
│           ├── benchmarks.js
│           └── benchmarks.css
├── architectures/
│   ├── lightweight_api.yaml
│   ├── private_single_node.yaml
│   ├── hybrid.yaml
│   └── distributed.yaml
├── catalogs/
│   ├── models.yaml
│   ├── hardware.yaml
│   ├── pricing.yaml
│   └── snapshots/
│       └── catalog-snapshot-initial.json
├── rules/
│   ├── constraints.yaml
│   ├── policies.yaml
│   └── recommendations.yaml
├── cases/
│   ├── README.md
│   ├── definitions/            # 10 个案例定义 JSON
│   └── expected/               # 10 个案例期望 JSON
├── contracts/
│   ├── company_profile.schema.json
│   ├── recommendation.schema.json
│   ├── report.schema.json
│   ├── document_profile.schema.json
│   ├── scoring.schema.json
│   ├── cost_snapshot.schema.json
│   ├── formula_registry.schema.json
│   ├── report_export.schema.json
│   ├── recompute.schema.json
│   └── benchmark_provenance.schema.json
├── docs/
│   ├── stage6-contracts.md     # 阶段 6 契约增量与公式/复算约定
│   ├── demo-stage6.md          # 体验路径 A/A2/B/C 的可复现命令与输出
│   ├── demo_stage6.py          # 体验路径脚本（仅写临时目录）
│   ├── stage7-contracts.md     # 阶段 7 契约字段/口径/版本/扩展点
│   ├── stage7-cli.md           # 阶段 7 CLI 用法与退出码
│   ├── demo-stage7.md          # 阶段 7 两条体验路径与被拒校准说明
│   ├── demo_stage7.py          # 阶段 7 体验路径脚本（仅写临时目录）
│   ├── acceptance-matrix.yaml  # 阶段 8 验收矩阵（YAML 真源；统计与逐项状态见 summary.json）
│   ├── acceptance-matrix.summary.json # 验收矩阵机器可读摘要（校验统计/分类/人工确认项）
│   ├── release-candidate.md    # 阶段 8 发布候选说明（版本、依赖阻塞、初始化/回滚、验证结果）
│   ├── deployment-operations.md # 部署与运维说明（环境、数据/备份、升级/回滚、日志/健康检查、安全边界、FAQ）
│   ├── pilot-operation-guide.md # 试点操作指南（样本脱敏、八步向导、外部授权、PoC、人工确认、结果读法）
│   ├── acceptance-report.md    # 阶段 8 首版验收结论文档（交付文档）
│   ├── human-acceptance-checklist.md # 人工确认清单（待人工填写；不得伪造签认）
│   ├── next-iteration-backlog.md # 下一轮迭代清单（交付文档）
│   └── evidence/               # 阶段 8 证据文档与运行记录
│       ├── privacy-boundary.md
│       ├── injection-file-api.md
│       ├── reliability.md
│       ├── e2e-drills.md
│       ├── release-candidate.md
│       ├── release-candidate-run.json
│       ├── independent-review.md
│       └── release-candidate-requirements.lock.txt
├── examples/
│   └── company_profile.example.json
├── scripts/
│   ├── export_contracts.py     # 契约导出与 --check
│   ├── verify_release_candidate.py # 阶段 8 离线发布候选可复现性验证（37/37 项检查、不联网）
│   └── validate_acceptance_matrix.py # 验收矩阵 YAML 校验与 JSON 摘要（支持变异/负控校验）
├── tests/
│   ├── conftest.py             # 临时数据库 fixtures（tmp_settings 等）
│   ├── unit/                   # 单元测试（含阶段 6 test_stage6_*.py 系列与阶段 7 test_stage7_{contracts,metrics,runtime,calibration,cli,qa}.py）
│   ├── contracts/              # 契约与 Schema 测试
│   ├── cases/                  # 标准案例测试
│   ├── e2e/                    # 端到端 API/页面测试（含 test_wizard_api.py、test_wizard_pages.py、test_wizard_integration.py、test_report_api.py、test_benchmark_api.py）
│   ├── security/               # 阶段 8 隐私/数据边界/注入/文件/API 离线安全检查（10 个测试文件 + conftest，共 83 项）
│   ├── drills/                 # 阶段 8 端到端脱敏演练（5 条 + offline_guard 夹具）
│   └── fixtures/               # 测试数据（含阶段 6 test_only_catalogs/，仅为 test-only 价格夹具）
├── data/                       # 本地 SQLite/日志（不提交，仅 .gitkeep）
├── requirements.txt
├── requirements-dev.txt
├── pyproject.toml
├── RAG_Planner开发计划.md       # 契约来源；附录 A 由契约测试直接校验
├── .gitignore
└── README.md
```

> 仅列出主要项目文件；`项目开发提示词.docx` 以及 `.venv/`、`.agent-teams/`、`.dsh-veneer/`、`review/`、`.pytest_cache/`、`__pycache__/` 等本地文件或产物被 `.gitignore` 排除、不在树中。`RAG_Planner开发计划.md` 是附录 A 契约测试的输入，已随仓库提交。

## 11. 当前实现范围与未实现项

当前已实现：

- 可运行后端骨架：`/healthz`、`POST /api/v1/company-profiles`、`GET /api/v1/company-profiles/{trace_id}`、`POST /api/v1/recommendations`、`GET /api/v1/recommendations/{recommendation_id}`、`GET /api/v1/recommendations/{recommendation_id}/trace`、SQLite 幂等初始化与持久化（`company_profiles` + `recommendations`）、统一 JSON 错误响应、请求跟踪号与隐私最小化日志、环境变量配置与 pytest 测试框架；
- 契约与输入评估：`CompanyProfile` 运行时模型与 JSON Schema、`InputAssessment`（`ready` / `blocked`、硬冲突、确认项与 `unknown` 语义）；
- 输出契约：Recommendation、Report 及其 JSON Schema、四类追溯快照与成本 `unknown` 语义；`RecommendationTrace` 运行时契约；
- 确定性推荐（阶段 3）：规则求值器（always / all / any / not / compare、全部字段算子与 element 谓词、Kleene 三态、fail-closed 策略）、四套架构候选构建、硬约束过滤、能力补齐（组件升级与能力要求）、三档方案选择 / 无合适方案、可追溯 trace；不依赖大模型、文档分析、OCR 或正式成本数据；
- 推荐持久化与接口：按已保存画像 `trace_id` 生成推荐（缺失 404 / `blocked` 409 且不生成不落库）、`recommendations` 幂等持久化、按 `recommendation_id` 读取推荐与 trace、同一输入快照重复调用结果一致且保存幂等；
- 版本化基础数据：4 套架构模板、模型/硬件/价格目录（初始为空，不编造数据）、15 条约束、3 条策略与 4 条推荐规则、确定性初始 CatalogSnapshot，以及加载/快照/引用校验；
- 标准案例：10 个案例、11 个变体的定义/期望结果、加载器、交叉校验、硬断言接入推荐流程的测试与端到端推荐 API 往返；
- 阶段 4 八步向导与闭环：`/wizard`、`/wizard/{draft_id}` 页面（Jinja2 + 原生 JS/CSS，无前端框架），`/api/v1/wizard` 下步骤元数据、草稿 CRUD/保存、分步与整体校验、提交、快照读取、推荐读取/请求；草稿乐观锁与状态迁移、不可变 `CompanyProfile` 快照、草稿修改后旧快照/推荐显式过期、跨草稿引用拒绝、重复提交拒绝、blocked 硬冲突不生成快照/推荐、unknown 保留与待确认、无合适方案展示、结构化分析结果 JSON 导入校验与确认（含大小/深度限制）、全部用户文本安全渲染；
- 阶段 4 负载与文档规模换算服务：独立纯函数（`profile_workload` / `profile_company_profile`）、版本化峰值系数与换算假设、请求量/峰值 QPS/时延/并发/token 与文档全量/样本外推/增量估算；结果随快照保存并绑定 `formula_registry_version` 与快照 `trace_id`，不调用大模型、不做 GPU 吞吐或节点数承诺。
- 阶段 5 本地文档分析器与第 7 步集成：纯标准库离线 CLI（只读发现、按格式+大小分层可复现抽样、格式/内容检测、长文档页抽样、固定参数试验分块与启发式 token、全量区间外推、`DocumentProfile` 契约 JSON）与 `tools/document_analyzer/` README；独立 `DocumentProfile` 契约与严格校验（JSON Schema + 运行时）；服务端不可变分析记录（SQLite 触发器拒绝 UPDATE/DELETE）、`POST/GET` 文档画像导入/列表/详情 API、实测值映射（`measured`）与手工估算保留、`workload_profile.document_analysis` 增量估算区块（`doc_analysis_*_v1`、公式版本 `1.1.0`、`source = extrapolated`，独立于原有 `documents` 手工/派生换算）、草稿 `revision` bump 与 `stale_reason = "document_analysis_imported"`、旧快照/旧推荐不可变与重新提交生成新快照/新推荐、第 7 步画像面板（本机文件选择 / 粘贴 / 列表与详情 / 确认与手工修正）；默认离线零外调，样本仅保存脱敏 `source_label`。
- 阶段 6 成本/评分/报告/复算：确定性 `cost_engine`（一次性/月度/年度/单位任务、上下限区间、本地/既有资源/云/混合、跨币种显式汇率、未知不按 0、不可变 `CostSnapshot`、硬/软预算判定）、`scoring_engine`（偏好排序→0.4/0.3/0.2/0.1 权重、四维带依据评分、未知保持 `unknown`、安全/硬约束不可抵消）、`tier_selector` 按档目标排序（经济=成本、均衡=加权评分、高质量=质量；不复制、不放松约束）、推荐闭环集成（成本/评分缺失时回退阶段 3；预算判定 `budget_assessments` 写入推荐成本估算与报告；`unit_request` 由月请求量驱动、主链路 `unit_task` 为 `null` 不按 0）、`Report` 生成与 13 节结构（成本摘要含预算/单位成本，评分章节含 `score × weight` 贡献与相邻名次 margin）、JSON/HTML 导出（全转义、CSP、估算/实测标识、test-only 标记）、`reports` 与六类快照持久化、同快照幂等与新输入 stale 标记、`/api/v1/reports` 生成/读取/列表/下载/清单（默认排除 stale；下载/清单过期 409，`allow_stale=true` 显式放行）、固定复算 CLI（仅用保存快照、逐字段差异、显式错误码）、向导结果页三档对比/成本评分依据/待确认/下载交互，以及 `docs/demo-stage6.md` 体验路径 A/A2/B/C。正式 `catalogs/` 仍无价格条目，生产数据成本保持 `unknown`；test-only 价格夹具只用于测试与 demo。
- 阶段 7 PoC 实测与校准：`BenchmarkProtocol`/`EvalSet`/`MetricToEstimateMapping`/`RawRequestObservation`/`AggregateMetrics`/`BenchmarkRun` 等版本化契约与严格只读加载器、确定性指标聚合（检索/答案/性能/成本口径及失败分母、unknown 不按 0、人工复核、LLM 评分隔离）、结构化通过判定与可比较性、不可覆盖 SQLite 存储（触发器禁改删、终态拒绝追加观测、失败/partial 保留与 limit_reasons）、本地 `SimulatedAdapter`（全部标记 simulated）与默认禁用的 `ExternalRealAdapter` 授权边界、离线严格外部结果导入（模拟冒充真实拒绝、敏感材料拒绝、不落答案正文）、`python -m app.cli.benchmark` 七个子命令（安全限额与脱敏）、合格实测校准（仅 external_real + complete + pass 等条件，映射条件/单位/币种/摘要校验，stale 拒绝，拒绝不归零、不发明字段）、只追加校准版本与新推荐/新报告/固定复算（旧报告/旧推荐字节与 ID 不变）、`/api/v1/benchmarks` API 与只读页面 `/benchmarks`、报告/推荐可选 `provenance` 与来源段落、`docs/demo-stage7.md` 路径 A/B/C。默认零外网与零付费调用。
- 阶段 8 安全与试点验收（不新增产品功能、不改变既有契约/口径）：`tests/security/` 83 项离线安全用例（隐私/数据边界 54 + 注入/文件/API 29 + 3 负控）、`tests/drills/` 5 条端到端脱敏演练、`tests/unit/test_reliability.py` 6 项与 `tests/unit/test_report_store_failclosed.py` 9 项可靠性/故障注入回归（2015 → 2118，新增 103 项）；3 处最小修复：`tools/document_analyzer/office_parser.py:112` 拒绝 UTF-16/32 编码 DTD 绕过、`app/services/report_store.py` 收窄静默异常回退并移除报告新鲜度/过期判定的 `except Exception` 降级（读取失败经 API 返回可追踪 `500 internal_error`）、`app/cli/recompute.py` 在数据库不可用/损坏时返回显式 `storage_error`/`io_error` 且退出码 2、stdout 为空；发布候选说明与 37/37 项离线可复现性检查（`scripts/verify_release_candidate.py`）、验收矩阵及校验脚本、`not_applicable` 候选与人工确认项（当前状态以矩阵与人工确认清单为准）、部署运维说明、试点操作指南与安全/演练/发布证据文档。详细状态见第 13 节。

尚未实现（明确不在本期范围）：

- 正式成本/资源数据与容量结论：成本引擎、价格目录接入与三档方案已实现，但正式 `catalogs/pricing.yaml`、`catalogs/hardware.yaml` 仍**没有任何价格/硬件条目**，因此生产数据下 `cost_estimate` 与 `resource_requirements` 保持 `unknown`（上下限 `null`，不出现 `0` 或编造金额）；不给出 GPU 吞吐或节点数承诺。预算 `budgets` 已接入推荐/报告主链路并输出 `budget_assessments`；预算 `unknown`、成本 `unknown` 或 `budget_is_hard_cap=unknown` 时不做满足判定（保留待确认，不按 0 或无限预算），软上限仅提示超支风险不排除候选；主链路缺少「每月成功任务量」输入，`unit_task` 保持 `null`（未估算，不按 0）；`latency` 维度在无证据时保持 `unknown`；
- LLM 解释（未实现）：本阶段不调用任何大模型/外部服务；成本、评分、三档排序与报告全部确定性生成，LLM 关闭或故障不影响结果；
- OCR、旧版二进制 Office 解析、宏/脚本执行、检索/分块质量评估、自动压测（阶段 5 提供纯标准库离线本地解析与统计画像，不执行 OCR、不解析 `.doc/.ppt/.xls`、不评估检索质量；阶段 4/5 的负载与文档换算只做规划估算，不执行压测、不提供 GPU 吞吐或节点数结论）；
- 任何外部大模型 / 云服务 / 网络调用；前端框架；认证、授权、HTTPS、限流。
- 真实外部 PoC 探针与真实企业试点：`ExternalRealAdapter` 仍默认禁用、CLI 不注入 transport（`adapter_not_configured`），阶段 8 未接入任何真实外部 LLM/OCR/监控/检索服务；真实企业试点缺参与人员、真实脱敏数据与许可，保持 blocked，内部演练不冒充企业验收。
- 依赖可复现安装的联网补证：`RC-BLOCK-01`（从零 `pip install -r requirements-dev.txt`）与 `RC-BLOCK-02`（带哈希完整传递依赖锁/wheelhouse）待用户批准或提供离线 wheelhouse；当前离线验证仅以 site-packages 重定位 + 19 包无哈希 freeze 快照作等价覆盖。

相关接口或页面将在后续迭代中基于当前契约与数据结构扩展。

### 阶段 6 接入后的扩展边界

- **文档分析器**：`CompanyProfile.sample` 的样本/分析边界与授权/结果确认字段保持不变；实测值写入 `measured`，手工估算保留在 `manual_estimate`，`workload_profile.document_analysis` 以 `source = extrapolated` 增量输出（`doc_analysis_*_v1`、公式版本 `1.1.0`）。阶段 6 已把负载/分块/token 的容量与 token 估算作为成本引擎的数量输入（`unknown` 透传），但仍不执行 OCR、不解析旧版二进制 Office、不评估检索质量；分析记录仍为追加不可变，归档/删除策略未实现。
- **成本与资源**：`cost_engine` 是唯一成本计算出口，推荐/报告经同一 `CostSnapshot` 复用；资源需求仍按架构模板与规则输出，不做容量结论。后续接入正式价格数据只需维护 `catalogs/pricing.yaml` / `hardware.yaml` 并更新版本与快照，不应改变 `CostEstimate` 的 `unknown=null`/无 `total` 语义；禁止把 `unknown` 写成 `0`、把不同币种直接相加或在缺汇率时使用隐式汇率。预算 `budgets` 与预算判定已接入推荐/报告主链路（`budget_assessments`）；修改预算口径须保持 `unknown` 不按 0/不按无限、硬上限只在成本上限 ≤ 预算下界时判满足、软上限不用于排除候选。`unit_request` 由月请求量驱动，`unit_task` 需新增显式每月成功任务量输入，接入前保持 `null` 未估算。
- **LLM 解释**：大模型只能作为解释层的补充，不得参与规则求值、硬约束过滤、档位选择、评分数值、`id` 或 trace 的派生；当前实现不调用任何 LLM。若扩展响应字段，应升级 `schema_version` 并同步契约与 JSON Schema。
- **评分与排序**：四维权重与三档目标已版本化在 `scoring_engine` 中；修改权重或依据需升级版本并同步 `formula_registry`/契约与测试，且不得绕过硬约束、质量门与 `unknown` 语义。`latency` 维度在目录提供证据前保持 `unknown`。
- **Report 与前端**：报告基于持久化的推荐/画像快照与六类快照确定性组装，导出/清单/复算共用同一摘要；向导页面通过统一 API 与 `textContent` 渲染，新增页面能力不得隐藏 `unknown`/blocked 项或默认可抵消硬约束（`/docs` 等保持关闭，接口说明以本 README 为准）。PoC 步骤仅为建议，不执行 PoC、不含 PoC 实测结果。
- **部署与安全**：如需认证、限流或公网暴露，沿用统一 `{"error": {...}}` 格式与 `app/core/errors.py` 中集中定义的错误码；仅本地开发版本仍应绑定 `127.0.0.1`。

### 阶段 7 接入后的扩展边界

- **真实探针（阶段 8 未接入）**：当前只实现本地确定性 `SimulatedAdapter` 与外部结果导入；`ExternalRealAdapter` 保留 `ExternalAuthorization` 授权与 transport 接口但未接入真实服务，默认禁用。阶段 8 保持离线优先，**未接入**真实外部探针（对应 `NA-005`，当前状态以验收矩阵为准，待用户确认）；若后续接入真实检索/生成探针（提交、轮询、超时/重试、usage 采集），不得绕过不可覆盖存储、严格导入、通过判定与校准合格条件，也不得修改既有阈值与旧预期测试，且必须由企业书面授权。
- **模拟与正式的边界**：所有 simulated 运行的 `origin=simulated`、`metric_metadata.simulated=True`、`simulated=True`，永不进入校准；外部导入的 `external_measured` 必须显式非模拟，`simulated_marked_as_real` 直接拒绝；校准只对 `external_real` + `complete` + `pass` 的运行应用，拒绝时原估算保持不变（不归零、不发明字段）。
- **指标扩展**：新增指标/统计量须同步 `benchmark_metrics` 与协议契约、口径文档和手算测试；确定性指标不得混入 LLM 语义评分（LLM 评分仍单独汇总且不进入阈值/校准）；缺失/unknown 永远不等于 0，首字时延不等于完整时延，无时长不推算吞吐。
- **校准映射扩展**：只替换 `MetricToEstimateMapping` 显式声明的字段，须满足候选/硬件/模型/精度/上下文/并发与定义/单位/币种条件；被新合格运行取代的旧运行（stale）拒绝；新校准版本只追加，旧画像/推荐/报告字节与 ID 不变。
- **存储与安全**：benchmark 表触发器拒绝静默覆盖；外部运行不落答案正文与敏感材料，CLI/API/页面与导出一律脱敏；新增 adapter 或导入入口不得默认开启网络，真实运行须显式授权与 transport 配置。
- **报告/页面**：旧报告/推荐仅在序列化时多出 `provenance: null`，旧内容与 ID/digest 不改写；新校准报告带 `run:`/`trace:`/`calibration:` 来源与校准前后值，复算纳入已保存校准快照；`/benchmarks` 页面只读本地资源，不执行探针、不引外网 CDN。

### 阶段 8 接入后的边界

- **范围**：阶段 8 不新增功能，只做安全/可靠性加固（上述 3 处最小修复）、测试/演练证据补充（新增 103 项离线测试，2015 → 2118）、发布候选可复现性验证和验收交付文档。既有需求口径、API/Schema/规则/估算/评分/校准/报告闭环不推翻；不得删除需求、不得放宽断言、不得把 `failed` 改成 `not_applicable`。
- **数据边界与零外调**：默认仍零外调；生产代码/脚本不导入网络客户端、不提供外部模型/OCR/监控能力；`offline_guard` 仅放行本机回环 IPC；真实外部服务对接属 blocked（待企业授权与后续迭代），不得以模拟、测试夹具或外部导入冒充真实实测；`simulated` 永不校准，校准拒绝不归零。
- **权限与安全定位**：仍为离线单用户本机定位；无认证/授权/HTTPS/限流/CSRF，只应绑定 `127.0.0.1`；SQLite 单文件无内置加密/备份，备份与导出报告含企业敏感数据，须由企业文件权限与运维制度保护。HTML/页面注入防线为转义 + `textContent` + CSP 的 HTTP/静态/单测验证，无真实浏览器 DOM 执行验证。
- **发布门禁与未决项**：离线发布门禁的 37/37 项检查、最近一次运行的摘要/文件数/耗时与发布判定以 [`docs/release-candidate.md`](docs/release-candidate.md) 与 [`docs/evidence/release-candidate-run.json`](docs/evidence/release-candidate-run.json) 为准；`RC-BLOCK-01/02` 待用户批准。验收矩阵的条目数、分类统计与逐项状态（含 passed/pending/blocked 等）以 [`docs/acceptance-matrix.summary.json`](docs/acceptance-matrix.summary.json) 与 [`docs/acceptance-matrix.yaml`](docs/acceptance-matrix.yaml) 为准；`passed` 为离线证据记录，不代表企业验收；独立复核结论、修订与返工状态以 [`docs/evidence/independent-review.md`](docs/evidence/independent-review.md) 为准；人工确认项与 `not_applicable` 候选的状态同样以矩阵为准，未经用户明确确认不得改为 `not_applicable`；真实企业试点与外部服务真实对接当前受阻（原因见相应证据）。详细状态与解除条件见第 13 节、[`docs/acceptance-matrix.yaml`](docs/acceptance-matrix.yaml)、[`docs/acceptance-report.md`](docs/acceptance-report.md)。
- **合规表述**：系统验证事实、企业声明、估算、样本实测、PoC 实测与人工审核结论严格区分；系统不自行宣称合规/认证/数据一定安全/性能一定满足生产/推荐即采购决策；合规与适用性结论只能由企业安全/法务与业务负责人依据真实事实人工确认，系统不伪造签名或批准记录。

## 12. 故障排查

- **端口被占用**：更换端口，例如 `python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --no-access-log`。
- **访问 `/docs` 或 `/redoc` 返回 404**：本版本已关闭 FastAPI 自带文档端点与 `/openapi.json`，属预期行为；接口说明见第 5 节与第 8 节。
- **不确定数据库位置**：执行 `python -m app.db.init_db`，它只打印解析后的数据库绝对路径；也可通过 `RAG_PLANNER_DB_PATH` 显式指定。
- **`No module named pytest`**：当前 `python` 不是安装了开发依赖的解释器；激活 `.venv` 或直接使用 `.\.venv\Scripts\python.exe`。
- **`No module named app`**：请在项目根目录（包含 `app/` 的目录）执行命令。
- **`POST /api/v1/recommendations` 返回 `404 company_profile_not_found`**：推荐只能基于已保存画像生成，请先 `POST /api/v1/company-profiles` 保存画像，再使用其 `trace_id`。
- **`POST /api/v1/recommendations` 返回 `409 company_profile_blocked`**：该画像的 `assessment.status` 为 `blocked`（存在硬冲突），不会生成推荐；请按 `hard_conflicts` 修复后用新的 `trace_id` 重新保存画像再生成。
- **推荐/报告成本为 `unknown` / 金额为 `null`**：正式 `catalogs/pricing.yaml`、`hardware.yaml` 当前没有价格/硬件条目，或缺月请求量/数量/汇率等输入，属预期行为（不是 0）；可用 `tests/fixtures/stage6/test_only_catalogs/` + `docs/demo_stage6.py` 查看带价格的完整链路（导出会标 `test_only=true`）。向导与报告在成本 `unknown` 时显示“未估算/部分可计算/未知”并列出缺失项，不显示金额；见 4.8 节与第 11 节。
- **报告下载/清单返回 `409 report_stale`**：该报告生成后已有更新的输入快照，旧报告不能冒充最新；如确需下载或读取清单存档，加 `allow_stale=true`（响应头仍带 `X-Report-Stale: true`），或基于新输入重新生成报告。`GET /api/v1/reports` 默认不含 stale，可用 `include_stale=true` 纳入。
- **复算 CLI 退出码 1/2**：退出码 `1` 表示 `mismatched`，差异见输出 `differences`；`2` 表示错误（stderr JSON，`report_not_found` / `snapshot_missing` / `snapshot_invalid` / `recompute_failed` / `invalid_arguments`，以及数据库不可用/损坏时的 `storage_error` / `io_error`；阶段 8 起错误时 stdout 为空）。快照缺失或摘要不一致时会显式报错，不会改用当前目录/价格或时钟重新生成；请确认 `--db-path` 指向保存该报告的同一个 SQLite。
- **报告/导出为什么带 `test_only`**：价格来自 `tests/fixtures/stage6/test_only_catalogs/` 的夹具数据而非正式目录，报告与 manifest 会显式标记；不要将其当作真实报价或用于生产决策。正式价格目录维护见 4.8.5。
- **`GET /wizard` 返回 404 或页面无样式**：确认从项目根目录启动且以 `app.main:app` 运行（静态资源挂在 `/static`），并且已安装 `requirements.txt`（含 Jinja2）；`GET /` 应 307 跳转到 `/wizard`。
- **向导提交返回 `409 wizard_revision_conflict`**：草稿在别处被更新（`revision` 变化），页面会提示重新加载草稿；不要绕过草稿重新提交旧版本。
- **向导提交返回 `409 wizard_draft_blocked` / `wizard_draft_incomplete`**：前者表示存在硬冲突（页面置顶展示，需回到对应步骤修正，不能生成快照/推荐）；后者表示必填项或 `unknown` 待确认项未完成，按第 8 步缺失列表补齐即可。
- **请求体过大或嵌套过深**：向导写请求体超过 1,000,000 字节返回 `413 payload_too_large`，JSON 嵌套超过 32 层返回 `422`（`details.errors` 含 `body` 字段说明）；请精简分析结果 JSON，不要用扁平化后的伪造数据绕过大小限制。
- **分析器退出码非 0 / stderr 出现 JSON**：`2` 表示参数、配置或路径被拒绝（如 `path_traversal_rejected`、`symlink_directory_rejected`、`output_inside_input_directory`、`invalid_setting`），`3` 表示输出写不进去（`output_write_failed`、`output_is_directory`），`1` 为内部错误；按 `error.code` 修正后重跑，源文件不会被修改。
- **分析器输出缺少 `/wizard` 面板里的某些文档类型**：旧版 `.doc/.ppt/.xls` 与未知格式会以 `unsupported_format` 记录为未选中，扫描型 PDF/图片不做 OCR（文字指标 `unknown`），超限文件以 `file_too_large` 不入选，均属预期边界；详见 4.7 节与 `tools/document_analyzer/README.md`。
- **第 7 步导入文档画像返回 `422 document_profile_invalid`**：请确认上传的是分析器按当前契约产出的完整统计 JSON（字段、版本与枚举需一致），不是剪裁/拼接后的片段；`details.errors` 只给出字段路径与固定消息，不会回显正文或值。返回 `413` 表示超过 1 MB；`409 document_analysis_conflict` 表示同一 `analysis_id` 已导入，重新运行分析器生成新版本即可。
- **导入后旧推荐无法重新请求（`409 wizard_recommendation_stale`）**：新分析导入后草稿 `revision` 已变化，旧快照/旧推荐仅可读取且标记 `stale`；请重新提交草稿生成新快照与新推荐（见 4.7.6 第 6 步）。
- **报告读取/列表/下载/清单返回 `500 internal_error`**：可能是报告存储、快照或 fresh/stale 读取异常。阶段 8 起这些失败按 fail-closed 处理（不再静默回退/把报告标为 fresh），用响应体 `error.trace_id` 对照服务端 stderr 日志定位存储/磁盘/权限问题，并从备份恢复；不要直接改库绕过。
- **验收矩阵校验**：`.\.venv\Scripts\python.exe scripts\validate_acceptance_matrix.py --matrix docs\acceptance-matrix.yaml` 校验 YAML 可解析、字段齐全、ID 唯一、需求来源行号在文档行数内、NA 候选与关联条目一致等；`--write-summary` 更新 `docs/acceptance-matrix.summary.json`；`--require-initial` 仅用于校验初始基线（全部条目 `pending`），回填证据后不要再用。校验失败按输出错误修正，不要把未执行项改成 `passed`，也不要把待确认的 `NA-001`~`NA-006` 改成 `not_applicable`。
- **发布候选验证脚本失败或想缩短时间**：`python -X utf8 scripts\verify_release_candidate.py --output docs\evidence\release-candidate-run.json` 退出码 `0` 全部通过、`1` 有失败（见输出 JSON `failed_checks`）；脚本会创建干净副本 + 全新 venv + 临时库，不联网、不修改工作区产品代码/测试/本机开发库。`--skip-pytest --skip-demos` 仅开发自检，不能作为发布证据。源码/测试/README 等任一输入变更都会改变 `release_input_digest`，须完整重跑刷新候选证据；不要为了通过而修改检查项或阈值。
- **`RC-BLOCK-01` / `RC-BLOCK-02` 尚未关闭**：离线环境无法从零 `pip install` 或无哈希锁生成完整传递依赖锁/wheelhouse；当前证据只覆盖"全新 venv + 已有 site-packages 离线重定位"和 19 包无哈希 freeze 快照。需用户批准一次性 PyPI 访问或提供离线 wheelhouse 后补做，在此之前不得宣称"从零安装已验证"或"依赖已完整锁定哈希"。
- **全量测试计数/耗时与历史节点不同**：阶段 8 干净副本全量回归为 `2118 passed, 1 warning`（2015 为阶段 7 基线，+103 新增；0 failed）；测试耗时、干净副本文件数、运行环境与历史节点以 [`docs/evidence/release-candidate.md`](docs/evidence/release-candidate.md)、[`docs/evidence/release-candidate-run.json`](docs/evidence/release-candidate-run.json) 与 [`docs/evidence/independent-review.md`](docs/evidence/independent-review.md) 为准。遇到零星瞬时时序失败先单独重跑确认并保留证据；不要删除或放宽测试。1 个 warning 为第三方 starlette/anyio 弃用提示。
- **可选 LLM 解释器、真实外部探针、真实企业试点为何看不到结果**：它们当前未实现/未接入/未开展；`not_applicable` 候选清单与当前状态以验收矩阵为准，在用户明确确认前不得改为 `not_applicable`；真实企业试点缺人员/真实脱敏数据/许可，状态 blocked（`docs/evidence/e2e-drills.md` §4.3）。系统与内部演练不冒充企业验收，也不伪造人工确认。
- **真实磁盘写满（ENOSPC）**：阶段 8 未复现，已用 SQLite 写失败注入与数据库不可打开等价覆盖；生产试点仍需监控磁盘余量并预留备份空间。向导失败清理等 best-effort 残余观察见 `docs/evidence/reliability.md` 与下一轮迭代清单。

## 13. 阶段 8：安全测试、试点验收与交付文档入口

阶段 8 在阶段 1–7 代码基础上**增量**完成安全/异常测试、全量回归、端到端脱敏演练、发布候选与可复现性验证、验收矩阵与交付文档；所有工作离线、脱敏、未访问外部服务/真实企业数据、未伪造人工确认，既有需求口径、API/Schema/规则/估算/评分/校准/报告闭环不推翻。本节为阶段 8 的统一入口；验收/签认的当前状态以矩阵、验收报告与人工确认清单的文件内容为准。

### 13.1 新增测试与验证命令

| 范围 | 位置 | 数量/结果 |
|---|---|---|
| 隐私、数据出域、ACL/风险、零外调、日志最小化 | `tests/security/`（5 个隐私/边界测试文件） | 54 项通过（`docs/evidence/privacy-boundary.md`） |
| HTML/报告/页面注入、文件与文档安全、API 输入/错误、负控 | `tests/security/`（5 个注入/文件/API 测试文件） | 29 项 + 3 负控通过（`docs/evidence/injection-file-api.md`） |
| 可靠性、故障注入、报告存储 fail-closed | `tests/unit/test_reliability.py`、`tests/unit/test_report_store_failclosed.py` | 6 + 9 项通过（`docs/evidence/reliability.md`） |
| 端到端脱敏演练 | `tests/drills/test_pilot_drills.py`、`tests/drills/conftest.py` | 5 条通过、0 外调（`docs/evidence/e2e-drills.md`） |
| 全量回归（干净副本 + 全新 venv + 剥离环境变量） | `python -m pytest -q` | **2118 passed, 1 warning**（2015 基线 + 103 新增；0 failed；耗时、干净副本文件数与历史节点见 `docs/evidence/release-candidate-run.json` / `docs/evidence/release-candidate.md`） |
| 发布候选可复现性 | `scripts/verify_release_candidate.py` | 37/37 项离线检查；最近一次运行结果、`verdict`、摘要与检查明细见 `docs/evidence/release-candidate-run.json` 与 `docs/release-candidate.md` |
| 契约一致性 / 演示脚本 | `scripts/export_contracts.py --contract all --check`、`docs/demo_stage6.py`、`docs/demo_stage7.py` | 退出码均 0 |
| 验收矩阵校验 | `scripts/validate_acceptance_matrix.py --matrix docs/acceptance-matrix.yaml` | YAML 可解析、字段齐全、ID 唯一、行号与候选关联校验通过；7 项变异负控按预期失败 |

```powershell
# 阶段 8 专项（离线；使用项目虚拟环境的解释器，避免污染 data/）
.\.venv\Scripts\python.exe -m pytest tests/security tests/drills tests/unit/test_reliability.py tests/unit/test_report_store_failclosed.py -q
.\.venv\Scripts\python.exe scripts\validate_acceptance_matrix.py --matrix docs\acceptance-matrix.yaml
.\.venv\Scripts\python.exe -X utf8 scripts\verify_release_candidate.py --output docs\evidence\release-candidate-run.json
```

### 13.2 交付文档

| 文档 | 内容 |
|---|---|
| [`docs/acceptance-matrix.yaml`](docs/acceptance-matrix.yaml) / [`acceptance-matrix.summary.json`](docs/acceptance-matrix.summary.json) | 首版验收矩阵：9 类（企业输入/八步向导与不可变快照；硬约束与 unknown；三档与无合适方案；负载/文档/成本/评分；HTML/JSON 报告；PoC 与校准；权限/隐私/安全/异常；可复现性/安装部署与操作说明；合规边界与人工确认）；每项含需求来源与行号、验收类型（自动测试/真机检查/人工确认）、前置条件、操作步骤或命令、预期/实际结果、证据位置/run id/trace id、状态、负责人角色、备注与后续问题 id；`not_applicable` 候选单列并说明理由。条目数、分类统计、当前逐项状态、问题台账（`issue_register`）、人工确认与 NA 候选状态均以 [`docs/acceptance-matrix.summary.json`](docs/acceptance-matrix.summary.json) 与 [`docs/acceptance-matrix.yaml`](docs/acceptance-matrix.yaml) 为准；独立复核结论与修订状态见 [`docs/evidence/independent-review.md`](docs/evidence/independent-review.md)。待人工确认项不得由系统自动改写。 |
| [`docs/acceptance-report.md`](docs/acceptance-report.md) | 阶段 8 首版验收结论（系统验证事实、未决/blocked、人工确认与下一轮清单的汇总；不代替人工签字） |
| [`docs/human-acceptance-checklist.md`](docs/human-acceptance-checklist.md) | 人工确认清单：需企业业务/数据负责人、安全/法务、试点用户等逐项确认的事项与签认栏；**不得由系统/AI 代签、预填通过或伪造** |
| [`docs/next-iteration-backlog.md`](docs/next-iteration-backlog.md) | 下一轮迭代清单（P0 阻断、缺陷、安全、可用性、性能、成本、待真实试点反馈、后续版本能力等分类；含 RC-BLOCK-01/02、观察项、真实试点/外部探针、浏览器验证、向导失败清理等；条目与当前状态以文件为准） |
| [`docs/deployment-operations.md`](docs/deployment-operations.md) | 部署与运维说明（环境/依赖阻塞、配置、数据与备份、初始化/升级/回滚、日志/健康检查、安全边界、FAQ） |
| [`docs/pilot-operation-guide.md`](docs/pilot-operation-guide.md) | 试点操作指南（样本脱敏与本地分析、八步向导与报告/复算、外部授权、PoC、结果读法、人工确认与反馈） |
| [`docs/release-candidate.md`](docs/release-candidate.md) | 发布候选版本/冻结清单、依赖阻塞与影响评估、初始化/迁移/回滚、最近一次验证摘要、已知限制、复现步骤（摘要与运行记录以文件内容为准） |
| `docs/evidence/` | 证据文档与机读记录：[隐私与数据边界](docs/evidence/privacy-boundary.md)、[注入/文件/API](docs/evidence/injection-file-api.md)、[可靠性与异常](docs/evidence/reliability.md)、[端到端脱敏演练](docs/evidence/e2e-drills.md)、[发布候选验证](docs/evidence/release-candidate.md)、[运行记录](docs/evidence/release-candidate-run.json)、[依赖快照](docs/evidence/release-candidate-requirements.lock.txt)、[独立复核记录](docs/evidence/independent-review.md) |

### 13.3 发布候选与门禁状态

- 候选：RAG_Planner `0.1.0`（试点首版发布候选）；应用 `0.1.0`，契约/报告输出 Schema、数据库 Schema、规则/架构/目录、基准、报告导出/复算协议均 `1.0.0`。源码基线 commit、`release_input_digest`、`generated_at`、干净副本文件数、测试耗时与最近一次离线门禁结果以 [`docs/release-candidate.md`](docs/release-candidate.md)、[`docs/evidence/release-candidate.md`](docs/evidence/release-candidate.md) 与 [`docs/evidence/release-candidate-run.json`](docs/evidence/release-candidate-run.json) 为准；`docs/` 不计入 `release_input_digest` 但计入干净副本文件数，任何被测输入变更后须重跑验证脚本刷新运行记录。
- 离线门禁：干净副本 + 全新 venv + 剥离环境变量下的 37/37 项离线检查；默认只监听 `127.0.0.1`；默认 `data/` 无污染；两轮独立流程的推荐/报告/复算可复现（仅 `$.created_at` 被固定复算忽略）；最近一次发布判定、摘要与检查明细见 [`docs/release-candidate.md`](docs/release-candidate.md) 与 [`docs/evidence/release-candidate-run.json`](docs/evidence/release-candidate-run.json)。
- **blocked（未联网、未获批准）**：
  - `RC-BLOCK-01`：从零 `pip install -r requirements-dev.txt`（本机无对应 wheel，已用 site-packages 离线重定位到全新 venv、`pip check` 干净作等价验证，不等同于从零联网安装）；
  - `RC-BLOCK-02`：带哈希的完整传递依赖锁/wheelhouse（当前仅直接依赖固定 + 19 个传递包无哈希 `pip freeze` 快照）。
  - 解除条件：用户批准一次性 PyPI 访问（仅公共包索引，不涉及企业数据；无付费 API、无直接货币成本）或提供离线 wheelhouse；随后补做并刷新证据。影响、费用与回滚见 [`docs/release-candidate.md`](docs/release-candidate.md) §2。
- 正式 `catalogs/pricing.yaml`、`hardware.yaml` 仍为空，因此默认示例流程得到保守的 `no_suitable_solution`/`no_solution`（成本/资源 `unknown`，不是故障/免费/0）；`test_only` 价格夹具不得用于正式决策。真实方案生成需企业提供经批准的正式目录数据。

### 13.4 人工确认与 `not_applicable` 候选

- **人工确认项**：清单与填写要求见 [`docs/human-acceptance-checklist.md`](docs/human-acceptance-checklist.md)，涉及试点企业输入口径与样本代表性、合规表述与适用性、数据边界/样本授权/预算偏好/合规与报告适用性、真实试点验证与专家修改/用户反馈收束等，需由企业业务/数据负责人、安全/法务负责人、试点用户等逐项确认；当前签认状态与对应矩阵条目以 [`docs/human-acceptance-checklist.md`](docs/human-acceptance-checklist.md) 与 [`docs/acceptance-matrix.summary.json`](docs/acceptance-matrix.summary.json) 为准；系统/AI 不代签、不预填通过、不伪造签名/批准记录。
- **`not_applicable` 候选**：清单、理由、关联矩阵条目与当前确认状态以验收矩阵与摘要为准（候选 `NA-001`~`NA-006`），均须由用户/企业产品负责人明确确认后才可调整状态并记录确认人、理由与范围；未经明确确认不得改为 `not_applicable`。
- 候选内容（理由见矩阵）：可选大模型解释器（超时/不可用降级、解释文本生成）；外部 OCR 服务授权边界与调用路径；外部监控/审计服务外发组件；生产权限系统实时同步/在线持续评估平台/自治 Agent/跨系统自动写操作；接入真实外部服务的 PoC 真实探针（`ExternalRealAdapter` 实测）；真实 GPU/生产负载压测与精确延迟、成本实测。
- 上述候选在用户/企业产品负责人明确确认前，相关验证按“未实现/未接入”如实描述，不得以模拟/测试夹具代替；确认后仅按确认范围调整状态。

### 13.5 事实分类与证据边界

- **系统验证事实**：离线测试/演练/发布验证结果、`trace_id`/`report_id`/`run_id`/`calibration_version_id`、固定复算 `matched`、零外调、文件哈希与运行记录（`docs/evidence/`）。
- **企业声明**：向导/画像输入、企业确认的数据边界/预算/样本代表性/授权说明；`unknown` 保留待确认，不视为允许。
- **估算**：版本化公式、系数与区间假设推导的区间值（含来源、公式、置信度）；**样本实测**：本机离线分析得到的统计量及外推；**PoC 实测**：`external_real` 导入且满足合格条件后经校准进入的结果（本阶段真实外部实测未开展，演练/演示中的 external_real 为测试夹具）；**人工审核结论**：由有权限的人工角色签署，人工确认项的当前状态以矩阵与人工确认清单为准。
- **blocked 项**：真实企业试点（缺人员/真实脱敏数据/许可；内部演练不构成企业验收）；外部 LLM/OCR/监控/真实 PoC 探针真实对接（未授权、未接入）；`RC-BLOCK-01/02`（待批准）。以上不得写成已完成/已验证。
- **合规边界**：系统输出与文档不构成合规/认证/等级保护结论、数据"一定安全"的保证、生产性能承诺或采购决策；推荐不是采购决策。合规与适用性结论只能由企业安全/法务与业务负责人基于真实事实人工确认。
- 残余观察（非阻断，供下一轮）：向导失败清理 best-effort（`wizard_store.py:1025-1037` 等）、展示文案兜底、无真实浏览器 DOM/CSP 执行验证、非向导 API 无全局 413 上限、404 按既有契约回显调用方传入 `profile_trace_id`、请求日志记录 URL path、SQLite 真实 ENOSPC 未复现、无认证/HTTPS/限流、报告 `created_at` 影响原始字节摘要、向导默认无 known 目录快照时成本/软评分为 `unknown` 等；详见 `docs/evidence/` 各文档与 [`docs/next-iteration-backlog.md`](docs/next-iteration-backlog.md)。
