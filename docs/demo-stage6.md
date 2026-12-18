# 阶段 6 体验路径（可复现 demo：A/B/C）

本文件对应 `docs/demo_stage6.py`，覆盖阶段 6 的端到端体验路径：

- **路径 A（完整链路）**：企业输入 → 负载/文档估算 → 成本与软评分 → 三档方案对比 → JSON/HTML 导出 → 报告 API 下载/清单 → 固定 CLI 复算。
  - **A2（预算判定）**：用 `case_01` + 显式已知工作量 + test-only 价格，演示硬上限满足、硬上限区间跨界、硬上限超预算与软上限超支（软上限保留候选并标记 `overspend_risk`）。
- **路径 B（成本数据不完整/未知/预算边界）**：正式目录无价格、夹具缺单价、硬预算为 0、预算与外部服务授权为 `unknown`、成本已知但月度预算 `unknown`。
- **路径 C（stale 语义）**：同一 trace 先后生成两个快照报告 → 旧报告 `stale`；列表默认排除、`include_stale=true` 包含；`download`/`manifest` 对过期报告默认 `409 report_stale`，`allow_stale=true` 放行且响应头仍声明 `X-Report-Stale: true`。

脚本只在临时目录创建 SQLite 与导出文件，不会写入项目 `data/` 或修改夹具；价格一律来自
`tests/fixtures/stage6/test_only_catalogs`（导出清单 `test_only=true`），正式 `catalogs/pricing.yaml`
与 `catalogs/hardware.yaml` 仍为空。

## 运行

在项目根目录执行（PowerShell）：

```powershell
.\.venv\Scripts\python.exe -X utf8 docs\demo_stage6.py
# 可选：指定输出目录（保存 sqlite 与导出文件，便于手动检查）
.\.venv\Scripts\python.exe -X utf8 docs\demo_stage6.py --out-dir .\tmp\stage6-demo
```

脚本以退出码 0 结束并打印 `DEMO OK（临时目录：...）`。已验证结果（2026-12-16，修复后最终树）：

- 路径 A（`case_09` default，test-only 测试目录）导出：JSON 372,721 字节、HTML 394,456 字节；报告 API 的 `download`（json/html）与 `manifest` 均为 200，下载字节与本地导出一致。
- 路径 A 固定 CLI 复算：`exit=0`、`status=matched`、`compared_field_count=6448`、`differences=[]`、`ignored_fields=['$.created_at']`。
- 路径 A2 预算判定：硬上限满足 → `within/satisfied=True`；硬上限区间跨界 → `crosses/satisfied=False/overspend_risk=True`；硬上限超预算 → `exceeds/satisfied=False/overspend_risk=True`；软上限超支 → `exceeds/satisfied=False/overspend_risk=True` 且候选保留（`budget_exceeded` 排除数 0）。
- 路径 B 的 B1–B5 全部断言通过；路径 C 的 stale 列表/下载/清单断言全部通过。

## 路径 A 输出摘录

```text
== 路径 A：企业输入 → 负载估算 → 成本/评分 → 三档 → 导出 → 复算 ==
trace_id=case-09-default 项目=出域边界未知但希望使用公共模型 API 的知识库 案例=case_09(default)
负载/文档换算：doc_pages={"lower": 2684.35456, "upper": 357913.9413333333, ...}，formula_registry_version=1.0.0
成本：status=unknown currency={'code': 'CNY', 'other_text': None} one_time=unknown(...) monthly=unknown(...)
  成本快照 cost_snapshot_id=cost-snapshot-21f1d62ad40c price_snapshot_id=stage6-demo-test-snapshot formula=annual_cost_aggregation@1.0.0
  成本预算判定：one_time_budget[硬上限/one_time] 预算 50000.0–200000.0 CNY vs 成本 unknown（未估算/未知，不按 0） → status=cost_unknown satisfied=False overspend_risk=True；monthly_budget[硬上限/monthly] 预算 5000.0–20000.0 CNY vs 成本 unknown → status=cost_unknown satisfied=False overspend_risk=True
  单位请求成本：unknown（月请求量；来源：阶段 4 负载估算 request_volume.monthly_requests；value_status=unknown，不按 0 计算）
  单位任务成本：未估算（unknown；本阶段 profile/wizard 未提供每月成功任务量输入，不按 0 计算）
  - private_single_node-construction: unknown | basis=5000-8000 CNY/per_project ... x 1-1 project; period=one_time
  - private_single_node-hardware: unknown | basis=line '本地推理硬件采购' not priced: quantity is unknown ...
  - private_single_node-storage: unknown | basis=0.2-0.4 CNY/per_gb_month ... x 0.004015-5.319378 gb; period=monthly
  - private_single_node-retrieval: unknown | basis=line '检索/重排请求' not priced: quantity is unknown ...
  - private_single_node-operations: unknown | basis=500-1000 CNY/per_month ... x 1-1 month; period=monthly
 方案成本[economic/balanced/high_quality] status=unknown；预算判定均为 cost_unknown / satisfied=False / overspend_risk=True
软评分：
  - lightweight_api: value_status=unknown weighted_score=None tie_break_key=lightweight_api
    preference_order=['quality', 'cost', 'latency', 'ops_simplicity'] dimensions={'quality': ('known', 0.6, 0.4), 'cost': ('known', 0.5, 0.3), 'latency': ('unknown', None, 0.2), 'ops_simplicity': ('known', 0.85, 0.1)}
  - ... private_single_node / hybrid / distributed 同样保持 latency=unknown（部分方案 cost 也为 unknown）、weighted_score=None
三档对比：
  - economic: generated；template=private_single_node
  - balanced: generated；template=hybrid
  - high_quality: generated；template=distributed
不可确定/待确认：unknowns=1 confirmations=1 missing_information=1
排除项=[(None, 'fail_closed_on_unknown_data_boundary')]
导出：
  json: file=report_c17ed48b06d45c9f91d74ac0a595d8e5.json bytes=372721 sha256=00ce0db252b34ac641d32f62f045bce391bdbaa1024908331a6a3380212029d7 export_id=export_dbce08f2d8ad5b3f441131fe48369070 test_only=True
  html: file=report_c17ed48b06d45c9f91d74ac0a595d8e5.html bytes=394456 sha256=aba2092bf78d51bb241ac5a492db65cad106bf3bd066948b8b772ad1e0b7208c export_id=export_c6356f3cc9b612543803d23f36c18077 test_only=True
  报告 API：download json=200 html=200 manifest=200 json_digest_matches=True html_digest_matches=True
固定 CLI 复算：
  command=--report-id report_c17ed48b06d45c9f91d74ac0a595d8e5 --db-path <临时目录>\path_a.sqlite
  exit=0 status=matched compared_field_count=6448 digests_equal=True
  ignored_fields=['$.created_at'] test_only=True cost_snapshot_id=cost-snapshot-21f1d62ad40c
```

说明：

- 选 `case_09_unknown_boundary_public_api`（default）是为了让三档同时生成，展示经济型/均衡型/高质量型的目标排序差异；其数据边界为 `unknown`，因此报告保留 1 条待确认与 `fail_closed_on_unknown_data_boundary` 排除项。
- 成本汇总为 `unknown` 不是 0：该案例缺少「月请求量」「每月工作天数」等必填数量证据，检索与月度 Token 等成本行保持 `unknown`（上下限 `null`）。`cost_items` 在整体 `status=unknown` 时按 `CostEstimate` 契约统一为 `unknown`，逐行已具备依据的金额仍保留在成本快照 `lines` 中。预算判定因此为 `cost_unknown`（未证明满足，不按 0 处理）。
- `unit_request` 由每月请求量驱动：`case_09` 的月请求量为 `unknown`，故单位请求成本为 `unknown`（`value_status=unknown`，不按 0）；`unit_task` 在本阶段 profile/wizard 不提供「每月成功任务数」输入，主链路保持 `null`（未估算，不按 0），直接调用 `cost_engine` 显式传入 `successful_tasks_per_month` 时才可计算。
- 软评分 `weighted_score=null` 是因为四维中 `latency` 无证据（`unknown`）；`unknown` 不按 0 分、不参与数值排序，硬约束不可抵消。三档的目标排序为 `economic=(cost, ops_simplicity)`、`balanced=weighted_score`、`high_quality=(quality, capability_completeness)`。
- 固定的 `created_at`（2026-12-16T00:00:00Z）确保两次运行得到相同 id/字节。

## 路径 A2：预算判定输出摘录

```text
== 路径 A 补充：预算判定（case_01 + 显式已知工作量 + test-only 价格）==
[A2-hard-within] 硬上限满足；profile=case-01-default
  月度成本：502.9–1006.012775 CNY；一次性：0.0–0.0 CNY；status=estimated
  推荐方案预算判定：one_time_budget[硬上限/one_time] 预算 100.0–200.0 CNY vs 成本 0.0–0.0 CNY → status=within satisfied=True overspend_risk=False；monthly_budget[硬上限/monthly] 预算 2000.0–3000.0 CNY vs 成本 502.9–1006.012775 CNY → status=within satisfied=True overspend_risk=False
  生成方案数=2 report.status=partial_with_rationale budget_exceeded 排除数=0
[A2-hard-cross] 硬上限区间跨界；profile=case-01-default
  月度成本：502.9–1006.012775 CNY；一次性：0.0–0.0 CNY；status=estimated
  推荐方案预算判定：one_time_budget[硬上限/one_time] 预算 100.0–200.0 CNY vs 成本 0.0–0.0 CNY → status=within satisfied=True overspend_risk=False；monthly_budget[硬上限/monthly] 预算 0.0–5000.0 CNY vs 成本 502.9–1006.012775 CNY → status=crosses satisfied=False overspend_risk=True
  生成方案数=2 report.status=partial_with_rationale budget_exceeded 排除数=0
[A2-hard-exceed] 硬上限超预算；profile=case-01-default
  月度成本：502.9–1006.012775 CNY；一次性：0.0–0.0 CNY；status=estimated
  推荐方案预算判定：one_time_budget[硬上限/one_time] 预算 100.0–200.0 CNY vs 成本 0.0–0.0 CNY → status=within satisfied=True overspend_risk=False；monthly_budget[硬上限/monthly] 预算 100.0–200.0 CNY vs 成本 502.9–1006.012775 CNY → status=exceeds satisfied=False overspend_risk=True
  生成方案数=2 report.status=partial_with_rationale budget_exceeded 排除数=0
[A2-soft-overspend] 软上限超支（保留候选并标记风险）；profile=case-01-default
  月度成本：502.9–1006.012775 CNY；一次性：0.0–0.0 CNY；status=estimated
  推荐方案预算判定：one_time_budget[软上限/one_time] 预算 100.0–200.0 CNY vs 成本 0.0–0.0 CNY → status=within satisfied=True overspend_risk=False；monthly_budget[软上限/monthly] 预算 100.0–200.0 CNY vs 成本 502.9–1006.012775 CNY → status=exceeds satisfied=False overspend_risk=True
  生成方案数=2 report.status=partial_with_rationale budget_exceeded 排除数=0
```

说明：

- 标准案例故意保留部分数量证据为 `unknown`；A2 用脚本内辅助函数 `_known_workload` 把月请求量（1000）、月输入 Token（1,000,000）与月输出 Token（100,000）固定为 `known`，以演示预算判定；不修改任何案例 JSON 或目录文件。
- 预算判定口径：硬上限仅当成本上限 ≤ 预算下界时 `within/satisfied=True`；区间跨界为 `crosses`；成本下界 > 预算上限为 `exceeds`；成本未知为 `cost_unknown`；预算金额未知为 `budget_unknown`。`cost_unknown`/`budget_unknown`/`crosses` 均不算满足，不按 0 或无限预算处理。
- 预算判定用于展示与提示：软上限超支保留候选并标 `overspend_risk`，不产生 `budget_exceeded` 排除；硬约束/可行性排除仍由规则引擎权威决定，预算不用于恢复被排除候选。
- `report.status=partial_with_rationale` 与「生成方案数=2」来自 `case_01` 的既有规则/待确认（非预算导致）；预算评估字段同时出现在推荐结果 `cost_estimate.budget_assessments` 与报告 `cost_summary.budget_assessments`。

## 路径 B 输出摘录

```text
== 路径 B：成本数据不完整 / 未知 / 预算边界 ==
[B1] 正式 catalogs 无价格（case_01 default）
  report.status=partial_with_rationale cost_summary.status=unknown one_time=unknown(...) monthly=unknown(...)
  test_only=False soft_scores=0 unknowns=1 missing_information=2
  预算判定：无评估记录（未执行预算判定；不视为满足，也不按 0 计算）（正式目录无已知价格 → 阶段 6 成本/评分整体回退阶段 3）
  单位请求成本：未估算（缺少每月请求量输入；不按 0 计算）
  单位任务成本：未估算（unknown；本阶段 profile/wizard 未提供每月成功任务量输入，不按 0 计算）
[B2] test-only 夹具移除 `stage6-test-retrieval-requests` 单价（case_01 default）
  report.status=partial_with_rationale cost_summary.status=unknown one_time=unknown(...) monthly=unknown(...)
  unknown cost items=5 of 5
  注：cost_summary.status=unknown 时，按 CostEstimate 契约 cost_items 金额统一为 unknown；逐行已知值仍保留在成本快照的 lines 中。
    - lightweight_api-storage amount=unknown lower=None upper=None basis=0.2-0.4 CNY/per_gb_month ... x 0-0.531938 gb; period=monthly
    - lightweight_api-retrieval amount=unknown lower=None upper=None basis=line '检索/重排请求' not priced: pricing item 'stage6-unavailable-retrieval' not found in catalog snapshot
  soft_scores=[('lightweight_api', 'unknown', None), ('private_single_node', 'unknown', None)] ...
  confirmations=0 missing_information=2
  成本预算判定：one_time_budget[硬上限/one_time] 预算 0.0–50000.0 CNY vs 成本 unknown → status=cost_unknown satisfied=False overspend_risk=True；monthly_budget[硬上限/monthly] 预算 0.0–5000.0 CNY vs 成本 unknown → status=cost_unknown satisfied=False overspend_risk=True
  方案预算判定[economic]：无评估记录（未执行预算判定；不视为满足，也不按 0 计算）
  方案预算判定[balanced/high_quality]：one_time_budget/monthly_budget 均为 cost_unknown / satisfied=False / overspend_risk=True
[B3] case_10 hard_budget_no_candidate（一次性/月度预算 0、hard_cap=true）
  report.status=no_solution no_solution_present=True reasons=10 minimum_viable_tier=None tiers=[('economic', 'not_generated'), ('balanced', 'not_generated'), ('high_quality', 'not_generated')]
[B4] case_10 severe_missing_information（预算与外部服务授权 unknown）
  report.status=no_solution no_solution_present=True confirmations=5 missing_information=3
  预算待确认：预算边界存在 unknown：budget_preferences.one_time_budget、budget_preferences.monthly_budget、budget_preferences.budget_is_hard_cap。未知预算只能给出条件化方案，不得当作 0 或无限预算。
  预算判定：no_solution 无成本估算，不显示“预算内”；unknown 预算仅作待确认。
[B5] case_01 + 已知工作量/测试价；一次性预算 100–200、月度预算 unknown
  成本 status=estimated；预算判定：one_time_budget[硬上限/one_time] 预算 100.0–200.0 CNY vs 成本 0.0–0.0 CNY → status=within satisfied=True overspend_risk=False；monthly_budget[硬上限/monthly] 预算 unknown（未估算/未知，不按 0） vs 成本 502.9–1006.012775 CNY → status=budget_unknown satisfied=False overspend_risk=True
  待确认：True
```

路径 B 断言的关键语义：

- **B1**：正式目录无任何价格 → 成本与金额上下限为 `null`、`status=unknown`，报告不出现 `test_only` 标记、不把未知金额写成 0。由于没有可用的阶段 6 价格，推荐与报告回退阶段 3，`budget_assessments` 为空数组（报告渲染为「无评估记录…不视为满足，也不按 0 计算」），不显示「预算内」；`unit_request`/`unit_task` 均为 `null`（未估算）。
- **B2**：test-only 夹具缺少 `stage6-test-retrieval-requests` → `stage6-unavailable-retrieval` 在快照中查不到时在 `basis` 中写明 `not priced: pricing item ... not found in catalog snapshot`；成本汇总与软评分保持 `unknown`，待确认/缺失信息保留；成本预算判定为 `cost_unknown`（`satisfied=False`、`overspend_risk=True`），渲染写明「未证明满足」。`economic` 档无成本估算条目（无评估记录），`balanced`/`high_quality` 显示 `cost_unknown`。
- **B3**：预算硬上限 0 的案例由规则判定 `budget_exceeded` 等 10 条原因，无合适方案，三档均为 `not_generated`，`minimum_viable_tier=null`。
- **B4**：预算边界/外部服务授权 `unknown` 时输出条件化方案说明和待确认项（含 `不得当作 0 或无限预算`），不视为允许、不伪造方案；无成本估算、不显示「预算内」。
- **B5**：成本已知（502.9–1006.012775 CNY/月）但月度预算金额 `unknown` 时，预算判定为 `budget_unknown`（`satisfied=False`、`overspend_risk=True`，不按 0/无限预算），并保留 `unknown_budget_boundary_confirmation` 待确认；一次性预算 100–200 对一次性成本 0–0 判定为 `within`。

## 路径 C：旧报告 stale 语义输出摘录

```text
== 路径 C：旧报告 stale 语义（列表 / download / manifest）==
  GET /reports 默认：['report_b09078677a7c00d2df59fd449b0ef08c'] （只含最新报告）
  GET /reports include_stale=true：[('report_b09078677a7c00d2df59fd449b0ef08c', False, None), ('report_071012ae3834ff77ee8ed5bae7ac7a29', True, 'superseded_by_newer_input')]
  过期报告 report_071012ae3834ff77ee8ed5bae7ac7a29：download 无 allow_stale=409/report_stale；manifest 无 allow_stale=409/report_stale
  allow_stale=true：download=200 manifest=200 headers={'X-Report-Stale': 'true', 'X-Report-Freshness': 'stale', 'X-Report-Stale-Reason': 'superseded_by_newer_input', 'Cache-Control': 'no-store'}
```

- 同一 trace 先后用两个不同的目录快照版本生成报告：`report_b090…`（最新）与 `report_0710…`（旧，`stale_reason=superseded_by_newer_input`，旧报告仍可读、可追溯）。
- `GET /api/v1/reports?trace_id=...` 默认只返回未过期报告；`include_stale=true` 才包含 stale 报告（响应项 `freshness.stale=true`）。
- `download` 与 `manifest` 对过期报告默认均返回 `409`（`error.code=report_stale`，details 含 `report_id`、`stale_reason`、`current_input_trace_id` 等）；显式 `allow_stale=true` 才返回 200 并带 `X-Report-Stale: true`、`X-Report-Freshness: stale`、`X-Report-Stale-Reason`、`Cache-Control: no-store`；过期报告不会被冒充为最新。

## 报告 API 与固定复算 CLI（手动复现）

启动服务后（数据库由 `RAG_PLANNER_DB_PATH` 指向 demo 的 `path_a.sqlite`，以保留 demo 生成的数据）：

```powershell
$env:RAG_PLANNER_DB_PATH = ".\tmp\stage6-demo\path_a.sqlite"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

```powershell
# 用 demo 的 report_id 生成/读取；脚本已生成过，重复 POST 同 trace_id 幂等
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/reports `
  -ContentType 'application/json' -Body '{"trace_id":"case-09-default"}'

# 读取/列出（列表默认排除 stale；include_stale=true 才包含过期报告）
Invoke-RestMethod http://127.0.0.1:8000/api/v1/reports?trace_id=case-09-default
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/reports?trace_id=case-09-default&include_stale=true"
Invoke-RestMethod http://127.0.0.1:8000/api/v1/reports/report_c17ed48b06d45c9f91d74ac0a595d8e5

# 下载/清单 JSON/HTML（过期报告默认 409 report_stale；需要 allow_stale=true 显式放行，响应头仍带 X-Report-Stale: true）
Invoke-WebRequest "http://127.0.0.1:8000/api/v1/reports/report_c17ed48b06d45c9f91d74ac0a595d8e5/download?format=json" -OutFile report.json
Invoke-WebRequest "http://127.0.0.1:8000/api/v1/reports/report_c17ed48b06d45c9f91d74ac0a595d8e5/download?format=html" -OutFile report.html
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/reports/report_c17ed48b06d45c9f91d74ac0a595d8e5/manifest?format=html"
# 过期报告下载/读取清单同样默认 409；显式放行：
# Invoke-WebRequest "http://127.0.0.1:8000/api/v1/reports/<report_id>/manifest?format=json&allow_stale=true"
```

```powershell
# 固定 CLI 复算：只读保存的快照，不读当前目录/规则/价格，不读时钟
.\.venv\Scripts\python.exe -m app.cli.recompute `
  --report-id report_c17ed48b06d45c9f91d74ac0a595d8e5 `
  --db-path .\tmp\stage6-demo\path_a.sqlite
```

退出码：`0` = `matched`、`1` = `mismatched`（差异列在 `differences`）、`2` = 错误（stderr 输出
`{"error":{"code":...,"report_id":...}}`，如 `report_not_found`、`snapshot_missing`、`snapshot_invalid`、
`recompute_failed`、`invalid_arguments`）。下载与 `manifest` 端点对过期报告默认均返回 409（显式
`allow_stale=true` 才返回 200 并以 `X-Report-Stale: true` 标记其过期）。

## 自动化验证

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\export_contracts.py --contract all --check
.\.venv\Scripts\python.exe -m pytest tests\unit\test_stage6_contracts.py tests\unit\test_cost_engine.py tests\unit\test_scoring_engine.py tests\unit\test_tier_selection.py tests\unit\test_report_engine.py tests\unit\test_report_export.py tests\unit\test_report_store.py tests\unit\test_recompute.py tests\e2e\test_report_api.py -q
```

全量数量与通过情况见 `README.md` 第 9 节（本次最终 QA 实测 1712 passed）。
