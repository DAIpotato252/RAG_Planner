# 阶段 8 安全证据：HTML/报告注入、文件与 API 输入（t3 / injection）

- 日期：2026-12-16
- 范围：离线安全测试与最小兼容修复；不访问外部网络/服务，不使用真实企业数据，不修改需求口径、不删除既有案例、不放宽既有断言。
- 新增测试：`tests/security/` 下 5 个文件、29 个用例（`test_html_injection.py`、`test_pages_injection.py`、`test_api_inputs.py`、`test_file_security.py`、`test_negative_controls.py`）。
- 产品代码最小修复：1 处（见“最小兼容修复”）。

## 1. 审计结论（按阶段 8 第五、六节）

### 1.1 HTML/报告注入

- HTML 报告导出对动态文本统一 `html.escape(..., quote=True)`，并在报告 `<head>` 中保持 `Content-Security-Policy` 的 `default-src 'none'`；标题、项目/企业别名、其他选项、自定义设备、样本路径等字段中的 `<script>`、事件属性、`javascript:` 均不会成为可执行标记或属性。
- 向导/结果页面不把草稿数据直接拼进 HTML：列表/元信息仅通过 Jinja `tojson` 注入 `<script type="application/json">`（`<` 被转义为 `\u003c`）；详情页仅为脚本外壳，仅携带 `data-draft-id`，数据由前端按 JSON 读取后以文本节点渲染。
- 静态 JS 审计未发现 `innerHTML` / `outerHTML` / `insertAdjacentHTML` / `document.write` / `eval` 等不可信 HTML 汇；模板未使用 `|safe`。
- JSON 导出保持结构化 `Report` 文档：恶意文本只作为 JSON 字符串存在，不包含 HTML 文档壳，`<`、`>`、`&` 不产生可执行内容；下载响应 `Content-Type` 为 `application/json`。

### 1.2 文件与文档安全

- 路径逃逸：目录扫描与输出路径使用解析后的真实路径校验，拒绝 `..` 逃逸、输出目录落在输入目录内、输入/输出重叠；符号链接/Windows junction 不跟随（`links_skipped`）；超过最大深度时记录 `directory_depth_limit_reached` 并停止下钻。
- 压缩/大小限制：ZIP 炸弹受压缩比、条目数、单条解压上限与总解压上限约束；OOXML XML 嵌套过深、非法条目名、损坏/加密容器均 fail-closed，不产生部分文档。
- 编码绕过最小修复：`_Package.xml` 原先仅对原始字节做 DTD/ENTITY 正则，ElementTree 接受 UTF-16/UTF-32（ASCII 字符间夹 NUL），可绕过预检。现同时扫描去除 NUL 字节后的视图，覆盖 UTF-8 / UTF-16 / UTF-16LE / UTF-16BE，拒绝 `ooxml_dtd_rejected`。
- 外部实体/DTD/XXE：拒绝 DTD/ENTITY 声明；含 `file:///` 外部实体的文档不会读取本地文件，输出与异常均不泄露哨兵内容。
- 宏/公式/脚本/嵌入对象：`.docm` 仅提取文本并标记 `macros_detected_not_executed`；`.xlsx` 公式仅记录 `formulas_not_evaluated`，不执行；恶意 HTML/SVG 的脚本、事件属性、iframe 等不进入抽取文本（SVG 按既有策略跳过）。
- 源文件只读：扫描结束前后校验源文件 SHA-256 与 `mtime_ns` 不变、文件仍存在；任何修改/删除都会失败。

### 1.3 JSON/API 输入

- 请求体上限、超深嵌套、超长数组/字符串由请求限制层在进入业务前 fail-closed（413/422 统一错误）。
- JSON 解析拒绝 `NaN`/`Infinity`/`-Infinity`；未知字段（含嵌套未知字段）、非法枚举、负数/倒置范围均返回 422 `validation_error`，错误详情不反射恶意值。
- 非法 `trace_id`、重复提交（幂等/冲突）、非法状态迁移、引用不存在/blocked/过期快照均按统一错误结构拒绝；过期快照下载需显式 `allow_stale=true`。
- 类 SQL 注入查询参数通过参数化查询处理，不产生注入语义；不存在的 ID 正常返回未找到。
- API 错误统一 JSON 外壳，不泄露堆栈、内部路径、SQL 或异常原文。

## 2. 最小兼容修复

- 文件：`tools/document_analyzer/office_parser.py:105-113`（`_Package.xml`）
- 变更：在原有 `DTD_PATTERN.search(raw)` 基础上增加 `or DTD_PATTERN.search(raw.replace(b"\x00", b""))`，原因见上（UTF-16/32 编码绕过）。
- 最小复现（修复前）：UTF-16 编码、含内部实体的 DOCX 运行 `analyze` 时会成功解析并把实体展开为文本（测试探针确认 `HELLO_ENTITY` 出现在结果中）；修复后进入 `ooxml_dtd_rejected` 失败分支，且输出/异常不含哨兵。
- 回归用例：`tests/security/test_file_security.py::test_dtd_entity_declarations_rejected_in_every_encoding`（4 编码参数化）、`test_external_entity_reference_never_reads_local_file`；负控见下。
- 说明：`tools/` 目录当前在工作区为未跟踪状态，该修改为唯一产品代码改动；未改动需求口径、API/Schema/规则/评分/报告契约。

## 3. 负控（仅在测试内 monkeypatch，产品代码不留破坏）

命令：

```powershell
.venv/Scripts/python.exe -m pytest tests/security/test_negative_controls.py -q --disable-warnings
```

结果：`3 passed`（每个用例内部先故意破坏防护断言失败/红，再恢复断言通过/绿；monkeypatch 在进程内自动还原，测试结束复核产品行为仍为安全默认）。

| 负控 | 故意破坏（仅测试内 monkeypatch） | 红（辨别力） | 绿（恢复后） |
|---|---|---|---|
| HTML 转义 | 将报告导出内部转义函数 `app.services.report_export._e` 替换为恒等函数 | 渲染结果出现原始 `<script>`，安全断言失败 | 恢复后 `<script>` 被转义、无原始标记、CSP 仍为 `default-src 'none'` |
| UTF-16 DTD 绕过 | 将 `office_parser._Package.xml` 的 DTD 预检替换为修复前的仅原始字节扫描 | UTF-16 docx 不再失败，结果含 `HELLO_ENTITY` | 恢复后失败 `ooxml_dtd_rejected`，哨兵不出现 |
| 输出目录包含 | 将 `analyzer_config._same_or_inside` 替换为恒 `False` | 输出目录位于输入目录内被接受 | 恢复后抛安全错误，拒绝输出落在输入目录内 |

另做过的独立探针：修复前 DTD 编码文档解析成功且展开实体；修复后 U+0000 去噪视图命中 `ooxml_dtd_rejected`。

## 4. 测试命令与结果

| 命令 | 结果 |
|---|---|
| `.venv/Scripts/python.exe -m pytest tests/security -q --disable-warnings` | `29 passed, 1 warning in 8.40s` |
| `.venv/Scripts/python.exe -m pytest tests/unit/test_document_analysis.py tests/unit/test_document_analyzer.py tests/unit/test_document_profile_contract.py tests/e2e/test_document_analysis_api.py tests/e2e/test_document_analysis_flow.py tests/unit/test_report_engine.py tests/unit/test_report_export.py tests/unit/test_report_store.py tests/unit/test_report_store_failclosed.py tests/e2e/test_report_api.py tests/contracts/test_report_contract.py tests/unit/test_request_limits.py tests/unit/test_reliability.py tests/e2e/test_wizard_api.py tests/e2e/test_wizard_integration.py tests/e2e/test_wizard_pages.py tests/unit/test_wizard_store.py tests/unit/test_wizard_web.py tests/security -q --disable-warnings --maxfail=5` | `339 passed, 1 warning in 55.73s` |
| `.venv/Scripts/python.exe -m pytest -q --disable-warnings --tb=short --durations=15`（全量回归） | 见下方“全量回归记录” |

### 全量回归记录

- 命令：`.venv/Scripts/python.exe -m pytest -q --disable-warnings --tb=short --durations=15`
- 结果：`2055 passed, 1 warning in 192.78s (0:03:12)`，退出码 0，0 failed / 0 skipped。
- 最慢用例 4.12s（`tests/unit/test_recompute.py::test_cli_mismatched_exit_code_and_error_paths`）。
- 说明：首轮全量运行曾出现 3 个 recommendation_engine 瞬时失败，单独重跑（60 passed，连续 3 次）及本节全量重跑均全部通过，与本次安全改动（仅涉及安全测试与 `tools/document_analyzer/office_parser.py`）无因果关系；保留记录供复核。

## 5. 剩余问题与说明

- 向导/结果页面目前是脚本外壳 + JSON API，文件名/失败原因等文档分析字段通过 JSON 返回并由前端以文本节点渲染；无浏览器 DOM 环境下以静态 JS 汇审计 + JSON 响应断言覆盖，未做真实浏览器 CSP/DOM 执行验证（阶段 8 离线范围）。
- 安全测试只验证防护行为与错误契约，不替代功能回归；已额外运行 339 个相关既有测试，无回归。
- 既有 `tests/unit/test_request_limits.py` 明确约定请求体大小中间件只覆盖向导写路径（如 `POST /api/v1/company-profiles` 不走该限制）；本次安全测试对非向导接口的 5MB 超大请求体验证的是“最终被 Schema 校验拒绝（422）、响应受限且错误结构统一”，未新增全局请求体上限。若后续要求所有写接口在读取阶段即拒绝超大 body（413），需另行评审并修改该既有契约测试。
