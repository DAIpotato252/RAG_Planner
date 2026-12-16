# RAG Planner

RAG Planner 是一个**契约优先、规则驱动**的本地 RAG 部署方案规划工具（MVP）。它帮助企业把 RAG 场景的输入信息整理成不可变的企业画像快照，并在不调用外部大模型、不上传文档内容的前提下，完成负载与文档规模估算、确定性成本与偏好评分、三档方案推荐、本地文档分析与统计、PoC 实测校准、HTML/JSON 报告导出和固定命令复算，全过程可追溯。

> 默认安全边界：仅监听本机 `127.0.0.1`、默认零外调、SQLite 本地存储、文档分析只读离线。本项目不包含用户认证、HTTPS 与限流，面向本机单用户/内网评估使用。

## 功能概览

- **八步企业录入向导**（`/wizard`）：草稿创建、分步保存与校验、结构化结果导入、提交生成不可变输入快照；旧版本保留，输入变化后旧推荐/报告标记为过期并可读取原始版本。
- **输入评估与硬约束**：基于 `CompanyProfile` 快照进行规则化输入评估，硬约束优先；`unknown` 按保守分支处理，`blocked` 输入不会生成正式推荐。
- **负载与文档规模估算**：业务负载区间换算、文档分块/Token/存储区间外推；未知项保持 `unknown`，不填 0。
- **确定性成本与评分**：基于版本化目录与价格引擎计算一次性/月度/年度/单位任务成本（区间、币种换算、硬/软预算），使用四维偏好评分；成本未知或价格不适用时显式标记，不以估算或默认值冒充实测。
- **三档方案与无合适方案**：按档位目标排序三档候选，严格遵守硬约束；无可行方案时输出无合适方案并给出逐项排除原因与解除条件，不通过修改价格或评分强行生成方案。
- **本地文档分析器**（`tools/analyze_documents.py`）：纯标准库、离线只读；发现并分层抽样本地 PDF/OOXML/文本/HTML/图片等文档，进行格式与内容检测、固定参数试验分块和统计外推，输出脱敏 `DocumentProfile` 统计 JSON（不含正文、原始 Chunk 或绝对路径）。
- **PoC 校准闭环**：基准协议、评测集、观测结果导入/聚合、模拟与实测结果隔离；只有校验合格的实测结果可用于校准并生成新推荐与报告，模拟结果不参与正式校准。
- **报告与复算**：生成结构化 JSON 报告与全转义、带 CSP 的 HTML 报告；固定快照可追溯；`python -m app.cli.recompute` 使用报告中持久化的快照逐字段复算并显式列出差异。
- **安全与可靠性机制**：HTML 输出转义、路径逃逸与符号链接/重解析点防护、文件大小/数量/深度/解压限制、宏与外部实体不执行、请求体与嵌套限制、统一错误响应、敏感信息最小化日志、数据库异常 fail-closed。

## 架构与数据流

```
企业输入 / 八步向导
      │  草稿保存 → 校验 → 提交不可变快照（输入 / 规则 / 目录 / 价格 / 估算）
      ▼
输入评估与硬约束过滤（unknown 保守分支）
      │
      ├── 本地文档分析器（离线只读 CLI）→ DocumentProfile → 第 7 步导入
      ▼
负载/存储估算 → 确定性成本引擎 → 偏好软评分 → 三档推荐 / 无合适方案
      │
      ▼
Report（JSON/HTML 导出、下载、manifest、过期标记）
      │
      ├── 固定快照复算 CLI / API
      └── PoC 协议 → 观测结果 → 指标聚合 → 合格实测校准 → 新推荐与报告
```

技术栈：**Python 3.12 + FastAPI + Pydantic + SQLite + YAML/JSON + Jinja2 + 原生 JavaScript/CSS + pytest**。

### 目录结构

```
app/
  api/           FastAPI 路由（healthz、company-profiles、recommendations、
                 reports、benchmarks、wizard、pages）
  cli/           固定命令：benchmark（PoC）、recompute（复算）
  core/          配置、校验、日志、错误、请求限制、文档画像校验
  db/            SQLite 连接与表初始化
  schemas/       Pydantic 模型与契约数据形状
  services/      负载、成本、评分、推荐、报告、PoC 校准等业务逻辑
  templates/     向导与结果页 Jinja2 模板
  static/        前端静态资源
  web/           页面路由
architectures/   架构候选与组件模板（YAML）
catalogs/        目录数据：模型、硬件、价格（默认留有版本化空目录/条目）
cases/           标准案例定义与期望结果
contracts/       导出的 JSON Schema 契约与 fixtures
examples/        示例企业画像
rules/           版本化规则、约束与策略
scripts/         契约导出脚本
tools/           本地文档分析器（纯标准库 CLI）
tests/           单元、契约、案例、端到端、安全与演练测试
data/            本地 SQLite 数据目录（不提交数据库文件）
```

## 快速开始

### 环境要求

- Python 3.12
- 无需数据库服务、Node 构建链或外部网络服务；直接使用仓库根目录运行。

### 安装

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

未激活虚拟环境时，将下文 `python` 替换为 `.\.venv\Scripts\python.exe`。

运行时依赖固定在 `requirements.txt`，开发/测试依赖固定在 `requirements-dev.txt`。

### 初始化数据库与启动

```powershell
python -m app.db.init_db
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

- 浏览器打开 <http://127.0.0.1:8000/wizard> 使用八步向导。
- 健康检查：`GET http://127.0.0.1:8000/healthz`。
- 数据库路径默认 `data/rag_planner.sqlite3`，可通过环境变量 `RAG_PLANNER_DB_PATH` 覆盖；`RAG_PLANNER_LOG_LEVEL`、`RAG_PLANNER_ENV` 可选。
- 默认只监听 `127.0.0.1`；请勿直接暴露到不可信网络。

## 使用方式

### 1. 企业画像与推荐

- 通过 `/wizard` 页面或 `/api/v1/wizard/...` 接口完成八步录入、校验、保存、提交和快照查看。
- 旧快照、旧推荐和旧报告保持不可变；输入、文档分析或校准变化会生成新输入版本，旧报告标记为过期。
- 主要接口：
  - `POST /api/v1/company-profiles`、`GET /api/v1/company-profiles/{trace_id}`
  - `POST /api/v1/recommendations`、`GET /api/v1/recommendations/{id}`、`GET /api/v1/recommendations/{id}/trace`
  - `/api/v1/wizard/steps`、`/api/v1/wizard/drafts/{draft_id}/save|validate|submit|snapshot|recommendation`
  - `/api/v1/wizard/drafts/{draft_id}/document-profiles`（第 7 步文档分析导入）

### 2. 本地文档分析（离线只读）

```powershell
python tools\analyze_documents.py `
  --directory D:\samples\docs --output out\document_profile.json `
  --workdir . --strategy stratified --seed 20261215 `
  --source-label kb_docs_sample `
  --max-selected-files 50 --max-file-size-bytes 52428800
```

- 支持 PDF、DOCX/PPTX/XLSX、文本/Markdown/CSV/TSV、HTML 和常见图片（图片与扫描 PDF 仅识别，不做 OCR）。
- 输出统计 JSON，不包含正文、Chunk 原文、文件名或绝对路径；输出不能落在扫描目录内，也不覆盖输入文件。
- 加密、损坏、超限、不支持格式分别记录失败/跳过原因，不伪装为成功，也不把失败计为 0。
- 更多参数与边界见 `tools/document_analyzer/README.md`（如果包含）。

### 3. PoC 协议与实测校准

```powershell
python -m app.cli.benchmark validate-protocol --protocol protocol.json
python -m app.cli.benchmark validate-eval-set --eval-set eval_set.json --protocol protocol.json
python -m app.cli.benchmark run --protocol protocol.json --eval-set eval_set.json --db-path poc.sqlite --run-id run-1
python -m app.cli.benchmark import --protocol protocol.json --eval-set eval_set.json --document results.json --db-path poc.sqlite --price-snapshot price.json
python -m app.cli.benchmark query-run --run-id run-1 --db-path poc.sqlite
python -m app.cli.benchmark compare --run-id-a run-1 --run-id-b run-2 --db-path poc.sqlite
python -m app.cli.benchmark calibrate --mapping mapping.json --protocol protocol.json --run-id run-1 --baseline-report-id <id> --baseline-estimates estimates.json --db-path poc.sqlite
```

- `simulated` 模拟结果只验证链路，不参与校准与正式报告；校准要求合格实测结果、条件可比，并保留 benchmark run 与复算追溯。
- 相关 API 位于 `/api/v1/benchmarks/...`，包括协议/评测集/映射查询、runs、观测、可比性、校准与报告溯源/复算。

### 4. 报告与固定复算

- 报告接口：`POST/GET /api/v1/reports`、`GET /api/v1/reports/{report_id}`、`GET /api/v1/reports/{report_id}/download`、`GET /api/v1/reports/{report_id}/manifest`。
- HTML 报告默认转义所有业务文本并设置 CSP，JSON 导出保持结构化；估算、样本实测、PoC 实测与人工结论在报告语义中区分。

```powershell
python -m app.cli.recompute --report-id <report_id> --db-path data\rag_planner.sqlite3
```

- 复算只读取报告中持久化的输入/规则/目录/价格/公式/计算快照，不读当前目录、规则、价格或时钟。
- 输出 `RecomputeComparison` JSON：`matched` 退出码 0，`mismatched` 退出码 1，错误退出码 2（统一 JSON 错误，不含堆栈或敏感内容）。

## 测试

```powershell
python -m pytest -q
```

测试覆盖单元、契约、标准案例、端到端、安全边界与端到端脱敏流程。测试仅在临时目录或测试数据库上运行，不依赖真实企业数据。

## 默认安全边界与配置

- **零外调**：主流程与文档分析器不发起外部网络请求（不使用大模型、云 OCR、遥测或远程资源）；仅在显式配置并允许的外部服务适配器路径才可能涉及外发，未授权时拒绝运行。
- **输入与数据**：数据出域授权按 raw document / 检索片段 / 用户问题 / 模型输出分别判断；`false` 与 `unknown` 均不视为允许；本地处理授权不替代外部分析授权；外部 OCR/模型/监控服务需分别授权。
- **权限与风险**：部门、角色、个人/文档级隔离需求触发 ACL 前置过滤；高风险决策要求引用、审计与人工复核；实时业务保留业务工具组件；成本与评分不能抵消安全硬约束；`blocked` 输入不生成正式推荐。
- **最小化日志**：应用日志、错误响应与导出文件不包含正文、Chunk 原文、密钥、Cookie、Token、连接串或完整本地路径。
- **默认目录为空**：正式 `catalogs/` 不预置价格或硬件条目，成本在未配置时保持 `unknown`；价格目录需由使用方维护，测试夹具与正式目录隔离。

## 已知限制

- 本项目为方案规划 MVP，不是生产部署系统：不包含认证、授权管理、HTTPS、限流、高可用或多租户，默认定位为本地单用户使用。
- 不执行 OCR、不调用外部大模型进行解释或生成，文档分析为离线统计与规则推断。
- PoC 实测需要人工采集并导入结果；没有外部服务或真实数据时，相关校准只能停留在模拟/待确认状态。
- 目录与价格数据需人工维护并核准；价格缺失或不确定时保持 `unknown`，不会编造数值。
- 真实企业试点、合规认证、生产性能与安全结论需由企业安全、法务、业务与技术负责人人工确认，系统不替代人工验收。
- 如需对外提供服务，必须另行补齐鉴权、网络隔离、审计与部署加固方案。
