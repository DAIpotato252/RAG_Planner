# 阶段 8 安全证据：权限、隐私、数据边界与日志最小化（t2 / privacy）

- 日期：2026-12-16
- 范围：阶段 8 第四、六节安全审计与离线可复现测试。所有测试离线、脱敏，不访问外部网络/服务，不使用真实企业数据，不修改需求口径、API/Schema/规则/评分/报告契约，不放宽既有断言。
- 新增测试：`tests/security/` 下 6 个文件（`conftest.py` + 5 个测试文件），共 54 个用例。
- 产品代码改动：无（审计未发现需要修改的产品代码；所有断言均对现有实现通过）。
- 完成任务：t2（attempt `d53b4aa3-1622-465c-b797-809e69d51ee4`）。

## 1. 审计结论

### 1.1 数据出域（raw document / 检索片段 / 用户问题 / 模型输出）

- 四个出域字段 `raw_documents_egress_allowed`、`retrieval_chunks_egress_allowed`、`user_question_egress_allowed`、`model_output_egress_allowed` 任一为显式 `false` 且部署方式为 `public_model_api` 时：评估 `blocked`（`data_egress_public_api_conflict`），触发规则 `block_public_llm_for_private_data`，推荐 `blocked_by_hard_conflict`、0 个方案生成。
- 任一字段为 `unknown` 时绝不当作允许：触发 `fail_closed_on_unknown_data_boundary`，已生成的方案不含 `public_llm_api` 且无任何 `external_service` 放置组件；`public_model_api` 部署下要求确认 `unknown_data_boundary_public_api_confirmation`，其他需外部模式（`public_cloud`/`hybrid`）要求 `unknown_data_boundary_confirmation`；本地/私有部署下 unknown 同样要求 `unknown_data_boundary_confirmation`。
- 外部服务区域限制不能覆盖数据出域禁令：`allowed_specific` + `domestic_only`/明确区域且出域为 `false` 时外部组件仍被排除，不因区域“合规”放行；`unrestricted` 区域叠加 `false` 出域产生硬冲突 `unrestricted_region_egress_conflict`（评估 blocked）。
- 本地处理授权不能替代外部分析授权：`sample.local_processing_acknowledged=true`（含 `sample_provided=import_now`）只对本地分析有效，不改变 `external_analysis_authorized`，也不放宽任何出域确认；`external_analysis_authorized` 为必填独立三态（默认关闭）；`true` 时必须给出 `external_analysis_authorization_details`（含 provider/范围/数据类别/目的地等），且 details 出现密钥样式值会被拒绝；`details` 非空必须 `authorized=true`；文档分析结果导入（`merge_measured_into_sample`）只写 `local_processing_acknowledged=True`，不会写外部分析授权。
- 外部 OCR、模型、监控服务授权边界（按现有架构目录实测）：
  - 架构模板中仅有的 `external_service` 组件：`public_llm_api`（hybrid 可选、lightweight_api 必需）与 `embedding_model`（lightweight_api 必需）；`private_single_node`、`distributed` 无任何外部放置组件；`monitoring` 始终为 local / distributed_nodes，从不是 external。
  - 目录中**不存在外部 OCR 组件**（文档解析 `document_parser` 在所有模板中均为本地放置），因此没有外部 OCR 授权通道；测试断言“目录中不存在名为/角色含 ocr 且 placement=external_service 的组件”。
  - 外部权限 `not_allowed`：排除 `public_llm_api`、排除架构 `lightweight_api`/`hybrid`，阻断外部部署模式（`external_service_not_allowed_conflict`）；本地模式仍可生成且不含外部组件。
  - 外部权限 `unknown`：`fail_closed_on_unknown_external_service_permission` 排除 `public_llm_api` 并要求 `unknown_external_service_confirmation`；`not_allowed` 之外区域为空/`unknown` 区域同理保守确认。
  - 允许外部且区域为明确范围时才出现外部模型组件，且必须伴随权限/区域一致性（`allowed_specific` 必须提供非空区域并在允许范围内；非 `allowed_specific` 不得携带区域）。

### 1.2 权限与风险

- ACL 前置过滤：`acl_granularity` 为 `department` / `role` / `document_or_individual` 时即使 `must_acl_prefilter=false` 也触发 `require_acl_prefilter`，所有已生成方案包含 `acl_policy_service`；`must_acl_prefilter=true` + `acl_granularity=none` 产生硬冲突 `acl_prefilter_conflict` 且 0 方案。
- ACL 未知保守分支：`acl_granularity=unknown` 或 `must_acl_prefilter=unknown` 触发 `fail_closed_on_unknown_acl_requirement`，方案仍带 `acl_policy_service`，推荐/评估要求确认 `unknown_security_rule_confirmation`。
- 高风险决策：`query_types` 含 `high_risk_decision_support` 时触发 `require_high_risk_safeguards`，所有生成方案（balanced/high_quality）均含 `citation_service`、`audit_log_service`、`human_review_console`；任一保障字段显式 `false` → 硬冲突 `high_risk_safeguards_conflict` 且 0 方案；任一为 `unknown` → 要求 `unknown_high_risk_safeguards_confirmation`，且三个组件仍全部保留（unknown 不等于满足要求，也不等于可省略）。
- 实时业务：`query_types` 含 `realtime_business_query` 或 `needs_realtime_business_systems=true` 时，即使 `query_types` 仅静态问答，也触发 `require_business_tool_for_realtime_order`，所有已生成方案保留 `business_api_tool`；`needs_realtime_business_systems=unknown` 触发 `fail_closed_on_unknown_realtime_integration` 并要求 `unknown_realtime_integration_confirmation`。
- 错误风险接受度、成本/预算偏好不能抵消安全硬约束：在相同安全输入下（高风险、敏感数据、ACL 要求）将 `acceptable_error_risk` 改为 high、`cost_preference` 改为 lowest_cost / `budget_preference` 改为低成本，规则命中、方案组件集合与排除结果完全一致；不可在 `public_model_api` + 出域 false 下因偏好高成本/低错误风险放行外部模型。
- blocked 输入不得生成正式推荐：评估 blocked 的 profile 可保存（201），但 `POST /api/v1/recommendations` 返回 409 `company_profile_blocked`，details 仅含 `profile_trace_id` 与 `hard_conflict_codes`，且推荐表 0 行；`load_profile_for_recommendation` 直接抛出 `ProfileBlockedError`；向导草稿 blocked 提交同样不产生快照/推荐。
- unknown 保守分支：`unknown` 边界输入仍可生成，但只走可确认的本地方案（排除 `public_llm_api` 及全部外部组件），并带明确确认码。

### 1.3 默认零外调

- 静态审计：`app/` 与 `tools/` 全部 Python 源文件不导入 `socket`/`urllib`/`http`/`requests`/`httpx`/`ftplib`/`smtplib`/`subprocess`/`ssl` 等网络或子进程模块，不调用 `os.system`/`popen`/`exec*`/`spawn*`；不含 telemetry/analytics/sentry/auto-update 等隐式上报或更新标记。
- 静态前端资源仅使用同源相对地址 `fetch(...)` 与 `X-Request-ID`/`same-origin`，无外部 URL/遥测。
- 在 `offline_guard`（拦截 `socket.socket.connect` 非回环地址、`socket.create_connection`、`socket.getaddrinfo`、`urllib.request.urlopen`、`http.client.HTTP(S)Connection.connect`）下：
  - 主流程零外调：`POST /api/v1/company-profiles` → `POST /api/v1/recommendations` → `GET` 推荐 → `POST /api/v1/reports` → 报告读取/JSON 下载/HTML 下载/manifest → `GET /healthz`，外调尝试计数为 0；
  - 本地文档分析（含引用远程 CDN/脚本/图片链接的 HTML/Markdown 语料）运行 CLI 后外调尝试为 0，profile `config_snapshot.offline=true`、`external_calls_enabled=false`。
  - 说明：`offline_guard` 仅放行回环地址上的本地 IPC（Windows asyncio proactor 自管道），非回环地址一律记录并抛错；任何 `getaddrinfo`/`create_connection` 或 `urlopen` 调用即使目标是回环也被拒绝。测试收尾断言 guard 记录为空。
- 外部适配器未授权必须拒绝运行：
  - `ExternalRealAdapter()` 默认 `authorization=None` → `preflight`/`evaluate` 抛 `AdapterNotAuthorizedError`，可注入 transport 回调一次都不会被调用；benchmark store 无运行记录。
  - `ExternalAuthorization(enabled=True)` 缺 `authorized_by`/`authorization_ref` 或缺少 `allow_network`/`allow_remote_endpoint` 之一 → Pydantic 校验拒绝。
  - 授权完整但无 transport → `AdapterNotConfiguredError` fail-closed，无运行记录。
  - benchmark CLI `_build_adapter`：外部适配器未带 `--authorize-external` → `external_requires_authorization`；授权不完整 → `external_authorization_incomplete`；授权完整时构造的 `ExternalRealAdapter` 仍为 `transport=None`，preflight 抛 `AdapterNotConfiguredError`（当前无真实外发传输），保持 fail-closed。

### 1.4 日志与数据最小化

- 请求日志仅记录元数据：格式固定为 `request method=%s path=%s status=%s duration_ms=%.2f trace_id=%s`，只含方法、URL path（不含查询串）、状态码、耗时、trace_id；日志中不出现请求体、查询参数、Cookie、`Authorization`、`X-Api-Key`、企业别名、自定义敏感标记。
- 不安全 `X-Request-ID`（含空格/路径/敏感片段）被替换为新生成的合法 trace id，且原值不回显到响应头、错误体或日志；合法 trace 头被保留并贯穿错误体与日志。
- 校验错误（422）响应 `details` 每项仅含 `field`/`message`/`type`，`field` ≤ 200 字符、`message` ≤ 500 字符，不回显字段原值；带 `sk-...` 样式敏感值的 `external_analysis_authorization_details` 被拒绝且响应/日志均无该值。
- 资源不存在（404）与未处理异常（500）：404 `company_profile_not_found` 的 details 仅回显调用方为找资源提供的 `profile_trace_id`（既有契约元数据），不回显 URL 中任意其他片段；500 返回统一 `internal_error`、`message="Internal server error."`、`details=null`，不泄露堆栈/异常原文/本地路径，服务端日志只记 `unhandled_exception trace_id=...` 元数据。
- 数据库与导出文件：完整流程后 SQLite 数据库文件（含 WAL 副本原始字节）不含请求头/查询/Cookie/Bearer/Api-Key 等秘密标记，也不含数据库目录、项目根目录、`AppData\Local` 等完整本地路径；报告 JSON/HTML/manifest 与下载 `Content-Disposition` 文件名仅使用报告 ID（`{report_id}.json`/`.html`），不含请求秘密、路径、`Bearer ` 或脚本标签；报告正文仅包含契约要求的提交结构化输入（业务设计如此）。
- 文件名/企业别名最小化：`source_label` 校验接受简短中文别名（如 `客户别名-样本-01`），拒绝含路径（`C:\Users\...`、`企业别名/子目录`、`..\escape`）或密钥样式（`api_key=sk-...`、`token-...`）的标签，错误 `invalid_source_label` 仅返回 `{"setting": "source_label"}`，不回显原值。

## 2. 已知边界与剩余问题（不阻塞本任务）

1. `offline_guard` 放行回环地址上的本地 IPC 以适配 Windows asyncio 自管道；任何 DNS、连接（含回环）与 HTTP 客户端调用均被拒绝；非回环连接被记录并拒绝。该放行仅存在于测试夹具，未进入产品代码。
2. 当前 `ExternalRealAdapter` 没有内置传输实现，CLI/API 均构造 `transport=None`；因此“授权完整后的真实外发”无法也无需离线测试，实际行为是 fail-closed `adapter_not_configured`。
3. 404 `company_profile_not_found` 的 `details` 按既有 API 契约回显调用方传入的 `profile_trace_id`（路径参数），属于资源定位元数据而非敏感正文；测试仅约束不回显路径中其他任意敏感片段。
4. 请求日志按路由设计记录 URL `path`，因此路径参数（如 profile/report/draft id）会作为访问元数据出现；未记录查询串与请求头。如需隐藏路径参数，需要调整共享日志契约，超出本任务范围。
5. 报告 JSON/HTML 有意包含用户提交的结构化输入（需求口径），不属于请求秘密泄露；测试已验证请求头/查询引用的秘密标记不进入数据库与导出。
6. `unknown_security_rule_confirmation` 在 `acl_granularity=unknown` 且 `must_acl_prefilter=false` 时只出现在推荐 `required_confirmations` 与规则命中中，评估层 `required_confirmations` 为空（评估层仅对 `must_acl_prefilter=unknown` 且给出具体粒度时要求该确认）；两处均由现有规则显式落码，测试按现有契约覆盖。
7. 未发现外部 OCR 组件或外部监控组件；若后续架构目录新增外部组件，需同步扩展本证据文件中的授权边界测试。

## 3. 测试文件与用例数（共 54 个）

- `tests/security/conftest.py`（夹具 `offline_guard`，非测试用例）
- `tests/security/test_privacy_data_egress.py`（11 个测试函数 / 2 组参数化）：显式 false 出域阻断、unknown 不视为允许、unknown 无外部方案、区域限制不覆盖出域禁令、domestic_only 仍排除外部、unrestricted+false 冲突、domestic 区域下 unknown 需确认、本地处理确认不设置外部分析授权、外部分析授权独立必填、无授权却给 details 被拒、仅本地确认不能满足 import_now。
- `tests/security/test_external_service_boundary.py`（6 个测试函数）：架构目录外部组件模型（仅模型服务；无外部 OCR/监控）、外部权限 not_allowed 阻断外部模式、not_allowed 排除外部组件但不阻断本地模式、unknown 外部权限对模型组件保守、仅授权区域允许外部模型组件、权限与区域一致性校验。
- `tests/security/test_acl_and_safeguard_boundary.py`（12 个测试函数 / 2 组参数化）：ACL 粒度触发前置过滤与组件、must true + none 冲突、unknown ACL 保守确认与组件、高风险三保障组件、高风险 false 保障阻断、高风险 unknown 保障仍需三组件、实时业务保留业务工具组件、实时 unknown 确认、错误风险/成本偏好不能抵消硬约束、成本/高风险偏好不能突破出域禁令、blocked profile API 409 且不生成推荐、unknown 分支只生成可确认本地方案。
- `tests/security/test_offline_zero_external.py`（9 个测试函数）：Python 源无网络/子进程导入、无遥测/隐式更新标记、静态资源仅同源、profile→recommendation→report→export 全流程零外调、本地文档分析在远程链接下仍零外调、ExternalRealAdapter 默认拒绝且不调用 transport、仅 enabled 授权被拒、已授权但无 transport fail-closed、CLI `_build_adapter` 显式完整授权门槛。
- `tests/security/test_log_data_minimization.py`（7 个测试函数）：请求日志仅元数据、非法 trace 头被替换、422 仅字段级信息、404 不回显任意路径秘密、500 通用错误体且无堆栈/路径、数据库与报告导出不存请求秘密/路径、source_label 拒绝路径与密钥且不回显。

## 4. 运行命令与结果

| 命令 | 结果 |
|---|---|
| `.\.venv\Scripts\python.exe -m pytest tests/security/test_log_data_minimization.py tests/security/test_offline_zero_external.py tests/security/test_privacy_data_egress.py tests/security/test_external_service_boundary.py tests/security/test_acl_and_safeguard_boundary.py -q` | `54 passed, 1 warning in 5.98s` |
| `.\.venv\Scripts\python.exe -m pytest -q`（全量回归） | `2113 passed, 1 warning in 159.93s (0:02:39)` |

- 复现 trace_id / run id（测试内确定性标识）：blocked API 流程 `privacy-blocked-e2e-001`；unknown 保守分支流程 `privacy-unknown-branch-e2e-001`；日志/访问日志 `trace-priv-log-001`、404 `trace-priv-404`、500 `trace-priv-500`；离线 guard 断言 `offline_guard.attempts == []`（0 次外调尝试）。推荐/报告 ID 由实现按输入确定性生成，随测试夹具临时目录而变。
- 测试环境：Windows，`.venv\Scripts\python.exe`（Python 3.12，pytest 8.3.4）；无外部服务。

## 5. 修改文件

- 新增：`tests/security/conftest.py`
- 新增：`tests/security/test_privacy_data_egress.py`
- 新增：`tests/security/test_external_service_boundary.py`
- 新增：`tests/security/test_acl_and_safeguard_boundary.py`
- 新增：`tests/security/test_offline_zero_external.py`
- 新增：`tests/security/test_log_data_minimization.py`
- 新增：`docs/evidence/privacy-boundary.md`
- 清理：删除临时探针脚本 `tmp_probe_priv.py`（不入库）。
- 产品代码：无改动；共享契约/规则/架构版本：无改动。

## 6. 编写过程中的测试修正（非放宽断言）

- `test_local_processing_acknowledgement_does_not_set_external_authorisation`：初版在全部出域均为 true 的基线上断言 unknown 确认码，与输入不符；改为在该用例中显式保留一个 `retrieval_chunks_egress_allowed=unknown` 边界后断言 `unknown_data_boundary_public_api_confirmation`、`fail_closed_on_unknown_data_boundary` 命中、生成方案无 `public_llm_api` 且无外部组件。
- `test_unknown_acl_fails_closed_with_prefilter_component`：`acl_granularity=unknown` 且 `must_acl_prefilter=false` 时评估层不产生 `unknown_security_rule_confirmation`（现有评估逻辑仅在 `must_acl_prefilter=unknown` 且给出具体粒度时产生该确认），推荐层确认、规则命中与 `acl_policy_service` 组件均存在；断言改为对齐既有契约的推荐层确认码，并保留 `acl_policy_service` 必含与生成方案非空断言。
