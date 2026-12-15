# RAG Planner

RAG Planner 是一个**契约优先、规则驱动**的 RAG 部署方案规划工具（MVP）。当前版本提供可运行的后端骨架，以及企业画像（CompanyProfile）快照的保存与读取接口：

- 统一 JSON 错误响应、请求跟踪号 `X-Request-ID`、隐私最小化的请求日志；
- 基于 Pydantic 的 `CompanyProfile` 运行时校验、JSON Schema 契约与规则化输入评估（`InputAssessment`）；
- SQLite 持久化 `company_profiles` 快照（`ready` / `blocked` 均可保存，重复 `trace_id` 不覆盖）；
- 版本化基础数据：3 个目录（模型、硬件、价格；初始为空，不编造性能/价格数据）、4 套架构模板、15 条约束与 4 条推荐规则、确定性初始 CatalogSnapshot，以及加载/快照/引用校验；
- Recommendation 与 Report 输出契约（含四类追溯快照、成本 `unknown` 语义、同源 JSON Schema）；
- 10 个标准企业案例（11 个变体）的定义/期望结果、加载器与交叉校验测试；
- pytest 单元、契约、标准案例与端到端测试。

技术栈固定为 **Python 3.12 + FastAPI + Pydantic + SQLite + YAML/JSON + pytest**。本版本不调用任何外部大模型、云服务或网络接口，也不包含前端框架。

> 当前可运行 API 仅含 `/healthz` 与企业画像快照接口；`Recommendation` / `Report` 目前只有输出契约与测试，不提供生成接口。完整推荐引擎、八步录入 UI、OCR、文档分析、自动压测和正式成本估算不在本期范围内。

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
| pytest | 8.3.4 | 测试框架（开发/测试） |
| httpx | 0.28.1 | FastAPI TestClient 依赖（开发/测试） |

运行时依赖见 [`requirements.txt`](requirements.txt)，开发/测试依赖见 [`requirements-dev.txt`](requirements-dev.txt)（通过 `-r requirements.txt` 自动包含运行时依赖）。`pyproject.toml` 只保存项目元数据与 pytest 配置，依赖版本以两个 requirements 文件为唯一来源。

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

## 5. API 概览

| 方法 | 路径 | 成功状态 | 说明 |
| --- | --- | --- | --- |
| GET | `/healthz` | 200 | 健康检查，返回应用版本与契约 `schema_version`（`1.0.0`） |
| POST | `/api/v1/company-profiles` | 201 | 校验 `CompanyProfile`，执行输入评估并保存不可变快照，返回 `profile` / `assessment` / `saved_at` |
| GET | `/api/v1/company-profiles/{trace_id}` | 200 | 按 `trace_id` 读取已保存快照，返回与保存时相同结构；不存在返回 404 |

接口行为约定：

- `POST` 请求体必须是完整的 `CompanyProfile` JSON（未知字段不接受）；校验失败返回 `422` 且**不写入数据库**，错误详情不回显用户输入值。
- 同一 `trace_id` 重复 `POST` 返回 `409`，已有快照保持不变，不覆盖。
- `blocked` 记录必须原样保存 `assessment`（含冲突码与字段路径），并在读取时原样返回；推荐、报告等下游阶段**不得**把 `blocked` 记录当作可推荐输入。
- `unknown` 永远不会被当作“允许”；`unknown_fields` / `required_confirmations` 必须随快照返回并保留。
- SQLite 中 `trace_id` 为主键；查询一律使用参数化 SQL。
- 所有响应均为 JSON（`application/json`）；本版本不提供 HTML 页面。FastAPI 自带的 `/docs`、`/redoc`、`/openapi.json` 已关闭，访问这些路径返回统一的 JSON `404`（`code = not_found`）。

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
- `code`：稳定机器码。当前接口涉及：`validation_error`（422）、`company_profile_conflict`（409）、`company_profile_not_found`（404）、`internal_error`（500）；框架级错误另使用 `not_found`（404）、`method_not_allowed`（405）、`conflict`（409）等通用映射。
- `details`：校验失败时为 `[{"field", "message", "type"}]` 列表（不含被拒绝的输入值）；业务冲突时为 `{"profile_trace_id": "..."}`；其他情况可为对象、列表或 `null`。
- 未捕获异常统一返回 `500`、`code = internal_error`、固定文案 `Internal server error.`、`details = null`；异常堆栈只写入服务端日志，不出现在响应中。

常见失败示例：

```json
{"error":{"code":"company_profile_conflict","message":"A company profile snapshot with this trace_id already exists and cannot be overwritten.","details":{"profile_trace_id":"example-company-profile-001"},"trace_id":"..."}}
```

```json
{"error":{"code":"company_profile_not_found","message":"Company profile snapshot not found.","details":{"profile_trace_id":"no-such-profile"},"trace_id":"..."}}
```

## 6. 日志、隐私与安全说明

- 使用标准库 `logging`，应用日志记录器为 `rag_planner`（请求日志为 `rag_planner.request`），默认输出到标准错误；级别由 `RAG_PLANNER_LOG_LEVEL` 控制。
- 应用请求日志（`rag_planner.request`）只包含元数据：`method`、`path`（不含查询串）、`status`、`duration_ms`、`trace_id`。
- **应用日志不记录**请求体、查询串、请求头、企业别名、项目名称或任何用户输入文本。
- README 中的启动命令带 `--no-access-log`，关闭 uvicorn 默认访问日志；该访问日志通常会记录包含查询串的请求行。若自行移除该参数，请知悉 uvicorn 会额外输出 `method + path?query + status`，但仍不会记录请求体、请求头、企业别名或用户输入文本。
- 未捕获异常的服务端堆栈只写入服务端日志，不写入 HTTP 响应。
- `app/core/html_safety.py` 提供 `escape_html_text`（基于 `html.escape(..., quote=True)`，并拒绝非字符串输入）。本版本不输出 HTML；后续如增加 HTML 响应，必须使用它转义所有用户可控文本。
- 本版本不发起任何外部网络、大模型或云服务调用。

安全约定：

- **仅本地开发使用**：本版本没有认证、授权、HTTPS、限流或 CSRF 防护；请仅绑定 `127.0.0.1`，不要直接暴露到公网或不可信网络。
- **输入文本只作为 JSON 数据**：企业别名、项目名称、“其他”说明等用户文本会按 JSON 原样保存和返回，不会被拼接进 HTML；本版本所有响应均为 `application/json`（`/docs`、`/redoc`、`/openapi.json` 已关闭），不输出 `text/html`。后续任何 HTML 渲染必须先经 `escape_html_text` 转义。
- **不把 `unknown` 当允许**：`TriState`/未知字段保持原值；数据边界未知且使用公共 API 时，快照保留 `unknown` 并要求确认，不能视为合规。
- **`blocked` 草稿不可推荐**：硬冲突快照允许保存以便追溯，但只能作为被阻断的输入草稿，不能进入推荐或规划输出。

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
- 所有 SQL 使用 `?` 参数绑定（`app/db/connection.py`、`app/services/profile_store.py`）。
- 默认数据库文件 `data/rag_planner.sqlite3` 与运行日志不提交到版本库（见 `.gitignore`）；`data/` 目录仅保留 `.gitkeep`。

重置本地数据：停止服务后删除你配置的 SQLite 文件（默认 `data/rag_planner.sqlite3`），再重新执行初始化或启动即可；服务启动时会自动重建表结构。

### 版本、快照与追溯字段约定

- `app_version`：应用版本，当前为 `0.1.0`（见 `app/__init__.py`），由 `/healthz` 返回。
- `schema_version`：当前契约版本 `1.0.0`。`CompanyProfile.schema_version` 必须为 `1.0.0`；`/healthz` 的 `schema_version` 与 `company_profiles.schema_version` 列均记录该值；`InputAssessment.assessment_version` 同样为 `1.0.0`。
- `trace_id`：企业输入的业务标识与落库主键；同时服务端用请求跟踪号贯穿响应头 `X-Request-ID`、错误体 `error.trace_id` 与请求日志。请求跟踪号不等同于 `CompanyProfile.trace_id`。
- `created_at`：输入文档声明的创建时间；`saved_at`：服务端首次保存快照的 UTC 时间（ISO 8601，带 `Z`）。同一 `trace_id` 的快照不可变，重复提交返回 `409`，不会刷新 `saved_at`。
- `source_versions`：输入方标注的来源/规则版本信息，随 `profile_json` 原样保存；`assessment_version` 标识输入评估规则版本。
- 快照由 `profile_json` 与 `assessment_json` 两列共同组成；读取时按当前契约模型重新校验后再返回，因此同一快照的规范化结果可重复、可追溯。

## 8. 契约与版本化数据

- 契约以运行时 Pydantic 模型为唯一真源，`contracts/` 下的 JSON Schema（Draft 2020-12）均由模型导出，不手工维护：
  - [`contracts/company_profile.schema.json`](contracts/company_profile.schema.json)：`CompanyProfile` 输入契约；
  - [`contracts/recommendation.schema.json`](contracts/recommendation.schema.json)：`Recommendation` 输出契约；
  - [`contracts/report.schema.json`](contracts/report.schema.json)：`Report` 输出契约。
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
| `tests/` | 单元测试、契约测试、标准案例测试与端到端 API 测试 |
| `data/` | 本地运行时 SQLite 与日志（不提交，仅 `.gitkeep`） |

当前 `catalogs/`（3 个目录与 `snapshots/catalog-snapshot-initial.json`）、`architectures/`（4 套模板）、`rules/`（15 条约束与 4 条推荐规则）、`cases/`（10 个案例、11 个变体的定义/期望与 `cases/README.md`）均已交付，并可由 `app/services/catalog_loader.py`、`app/services/case_loader.py` 加载校验；`examples/` 提供可直接发送的示例请求体。新增或修改契约后请重新导出并提交 `contracts/` 下对应的 JSON Schema。

## 9. 测试

在项目根目录执行：

```powershell
python -m pytest
```

常用子集：

```powershell
python -m pytest tests/unit tests/contracts -q
python -m pytest tests/e2e/test_company_profiles_api.py -q
```

- pytest 配置见 `pyproject.toml`：`testpaths = ["tests"]`、`pythonpath = ["."]`。
- 所有测试使用 pytest 临时目录（`tmp_path`）创建临时 SQLite 数据库，不会写入或污染项目 `data/`。
- 覆盖范围：配置解析与路径规则、日志初始化与隐私（请求日志不含请求体/查询串/别名/输入文本）、统一错误响应（422/404/405/409/500）、文档端点关闭回归（`/docs`、`/redoc`、`/openapi.json` 返回统一 JSON 404）、`escape_html_text`、`init_db` 幂等与 CLI 输出；`CompanyProfile`、`Recommendation`、`Report` 契约与 JSON Schema 一致性（含 tiers 顺序不敏感的回归）；输入评估（未知字段、硬冲突、确认项、边界值）；企业画像保存/读取端到端（201/409/404/422、SQLite 列值、HTML 文本按 JSON 往返、参数化查询）；4 套架构模板、模型/硬件/价格目录、约束/推荐规则与 CatalogSnapshot 的加载与一致性；10 个标准案例/11 个变体的定义、期望、加载与交叉校验（含负例）。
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
│   │   └── company_profiles.py # CompanyProfile 保存/读取接口
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py           # 环境变量配置与路径解析
│   │   ├── errors.py           # 统一 JSON 错误响应与异常处理器
│   │   ├── logging.py          # 日志初始化、请求日志中间件、X-Request-ID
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
│   │   ├── recommendation.py   # 推荐结果契约模型
│   │   ├── report.py           # 报告契约模型
│   │   └── rules.py            # 约束/推荐规则契约模型
│   └── services/
│       ├── __init__.py
│       ├── case_loader.py      # 标准案例加载与交叉校验
│       ├── catalog_loader.py   # 目录/架构/规则加载与 CatalogSnapshot
│       └── profile_store.py    # SQLite 快照保存/读取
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
│   └── recommendations.yaml
├── cases/
│   ├── README.md
│   ├── definitions/            # 10 个案例定义 JSON
│   └── expected/               # 10 个案例期望 JSON
├── contracts/
│   ├── company_profile.schema.json
│   ├── recommendation.schema.json
│   └── report.schema.json
├── examples/
│   └── company_profile.example.json
├── scripts/
│   └── export_contracts.py     # 契约导出与 --check
├── tests/
│   ├── conftest.py             # 临时数据库 fixtures（tmp_settings 等）
│   ├── unit/                   # 单元测试
│   ├── contracts/              # 契约与 Schema 测试
│   ├── cases/                  # 标准案例测试
│   ├── e2e/                    # 端到端 API 测试
│   └── fixtures/               # 测试数据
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

- 可运行后端骨架：`/healthz`、`POST /api/v1/company-profiles`、`GET /api/v1/company-profiles/{trace_id}`、SQLite 幂等初始化与持久化、统一 JSON 错误响应、请求跟踪号与隐私最小化日志、环境变量配置与 pytest 测试框架；
- 契约与输入评估：`CompanyProfile` 运行时模型与 JSON Schema、`InputAssessment`（`ready` / `blocked`、硬冲突、确认项与 `unknown` 语义）；
- 输出契约：Recommendation、Report 及其 JSON Schema、四类追溯快照与成本 `unknown` 语义（仅为契约与测试，不提供生成/排序接口）；
- 版本化基础数据：4 套架构模板、模型/硬件/价格目录（初始为空，不编造数据）、15 条约束与 4 条推荐规则、确定性初始 CatalogSnapshot，以及加载/快照/引用校验；
- 标准案例：10 个案例、11 个变体的定义/期望结果、加载器、交叉校验与测试。

尚未实现（明确不在本期范围）：

- 完整推荐引擎、排序、方案生成与报告生成接口；正式成本估算/计价计算；
- 八步录入 UI、HTML 页面、OCR、文档分析、自动压测；
- 任何外部大模型/云服务/网络调用；前端框架。

相关接口或页面将在后续迭代中基于当前契约与数据结构扩展。

## 12. 故障排查

- **端口被占用**：更换端口，例如 `python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --no-access-log`。
- **访问 `/docs` 或 `/redoc` 返回 404**：本版本已关闭 FastAPI 自带文档端点与 `/openapi.json`，属预期行为；接口说明见第 5 节与第 8 节。
- **不确定数据库位置**：执行 `python -m app.db.init_db`，它只打印解析后的数据库绝对路径；也可通过 `RAG_PLANNER_DB_PATH` 显式指定。
- **`No module named pytest`**：当前 `python` 不是安装了开发依赖的解释器；激活 `.venv` 或直接使用 `.\.venv\Scripts\python.exe`。
- **`No module named app`**：请在项目根目录（包含 `app/` 的目录）执行命令。
