# 阶段 7 体验路径演示（PoC 实测与合格校准）

本文档对应可运行脚本 [`docs/demo_stage7.py`](demo_stage7.py)，覆盖阶段 7 的两条主线：

1. **路径 A：离线模拟探针** — 协议/评测集严格校验 → 模拟执行 → 指标聚合 → 可比较性检查 → 尝试校准被拒（模拟结果永不参与正式校准）。
2. **路径 B：合格实测结果导入（合成测试夹具）** — 外部结果口径校验 → 导入并判定 → 合格校准 → 生成新推荐/新报告 → 固定复算。
3. **路径 C：被拒校准案例** — 部分覆盖（partial）与未达标（fail）的合成夹具运行均被拒，估算不归零。

全程**默认零外网、零付费调用**，只使用临时目录中的 SQLite 数据库与 `tests/fixtures/stage6/test_only_catalogs`（test-only 价格/目录快照），不改动 `data/` 与正式目录。

## 运行

在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -X utf8 docs\demo_stage7.py
```

脚本退出码为 0 表示全部断言通过；任何一步不满足都会抛出 `AssertionError` 并以非 0 退出。

## 路径 A：离线模拟探针

### 流程

```
protocol.json / eval_set.json / mapping.json
        │  load_protocol / load_eval_set / load_metric_mapping（严格校验）
        ▼
SimulatedAdapter(seed=7).run_benchmark(...)   origin=simulated, simulated=True
        │  原始观测落库（只写一次，禁止 UPDATE/DELETE 覆盖）
        ▼
aggregate_benchmark：Recall@2 / Hit Rate@2 / MRR / 首字与完整时延 P50/P95
                     / 成功率 / 失败率 / 无效比例 / 单位成本
        ▼
check_comparability：同协议 comparable=True；换模型/换硬件 comparable=False
        ▼
apply_calibration(run-demo-sim) → needs_new_test（simulated_origin），
                                   不生成新报告/新推荐，基线估算原样保留
```

### 本次实际输出（节选）

```
协议/评测集/映射严格校验通过（版本 1.0.0，无 NaN/重复键/超限）
模拟运行 run-demo-sim: status=complete outcome=pass origin=simulated simulated=True
聚合结果: recall@2=1.0 hit_rate@2=1.0 mrr=1.0
时延(ms): first_token P50=33.5 P95=35.7 | full_answer P50=70.1 P95=70.5
成功率=1.00 失败率=0.00 无效比例=0.00 单位成本(每成功任务)=0.4
模拟运行所有指标标记 simulated=True，绝不参与正式校准/正式报告。
可比较性(同协议): comparable=True reasons=0
可比较性(更换生成模型): comparable=False reasons=['candidates_mismatch']
可比较性(更换硬件): comparable=False reasons=['environment_mismatch']
模拟运行申请校准: status=needs_new_test reasons=['simulated_origin/run_eligibility ×2 [candidate.lightweight_api.full_answer_latency_p95, candidate.lightweight_api.recall_at_k]'] new_report=None
模拟运行被拒，基线估算原样保留（不归零），未生成新报告/新推荐。
```

### 要点

- 模拟探针只验证**链路与口径**：运行状态、原始观测、聚合指标、判定、可比较性、报告来源标记。它不是、也不能成为正式实测证据。
- 所有模拟运行的 `metric_metadata.simulated=True`、`origin="simulated"`、`simulated=True`，并带 `trace_id` 与 `run_id`。
- 时延：记录中没有时延的请求（超时/失败）不参与时延统计，也**不补 0**；首字时延与完整回答时延是两个独立统计量，互不替代。
- 成本：没有价格快照时为 `not_configured`、成本字段为 `null`；usage 缺失时为 `unknown`，都不写成 0。
- 聚合指标与基线报告/推荐互不影响；旧报告 ID/digest/字节保持不变。

## 路径 B：合格实测结果导入（合成测试夹具）

> **声明**：路径 B 的 `observations` / `external_real` run 是为验证「导入 → 校准 → 重新推荐 → 复算」链路而构造的**合成测试夹具**。`origin=external_measured` 仅用于契约/链路验证，**不是真实模型或企业实测数据，不得作为真实 PoC/校准依据**。

### 流程

```
external_results 合成测试夹具（origin=external_measured，全部 observation simulated=false）
        │  validate_external_results_document（严格 schema、重复键/深度/NaN/敏感材料拒绝）
        ▼
import_external_benchmark_run(run-demo-real)   origin=external_real
        │  覆盖度/身份/评测集版本核对 → status=complete, outcome=pass
        ▼
apply_calibration(mapping=map-demo, run_id=run-demo-real, ...)
        │  实测值替换映射字段（P95=100ms，Recall@2=1.0）
        ▼
CalibrationEstimateVersion（新版本，只追加）
        ▼
新推荐 rec_... / 新报告 rep-...（带 provenance：run:/trace:/calibration:）
        ▼
recompute_report(新报告) = matched；旧报告行字节不变
```

### 本次实际输出（节选）

```
【声明】路径 B 的 observations/external_real run 是为验证导入→校准→重新推荐→复算链路而构造的合成测试夹具；origin=external_measured 仅用于契约/链路验证，不是真实模型或企业实测数据，不得作为真实 PoC/校准依据。
导入文档校验通过: origin=external_measured simulated=False observations=2 (合成测试夹具；origin=external_measured 仅用于链路验证，非真实实测数据)
导入运行 run-demo-real: status=complete outcome=pass origin=external_real simulated=False
校准: status=calibrated reasons=0 applied_fields=['candidate.lightweight_api.full_answer_latency_p95', 'candidate.lightweight_api.recall_at_k']
实测校准后: candidate.lightweight_api.full_answer_latency_p95 lower/upper=100.0/100.0 unit=ms
实测校准后: candidate.lightweight_api.recall_at_k lower/upper=1.0/1.0
未映射字段保留基线: capacity=... lower=50.0 upper=80.0 unit='gb' ... unknown=unknown
重新推荐/报告: new_recommendation=rec_... new_report=rep-... recompute=matched differences=0
新报告 provenance: run_ids=['run-demo-real'] trace_ids=['trace-demo-1'] calibration_version_id=calver-demo-real baseline_report_id=report_... metric_changes=['candidate.lightweight_api.full_answer_latency_p95', 'candidate.lightweight_api.recall_at_k']
新报告固定复算: status=matched
旧报告/旧推荐字节未变（基线报告 digest 与复算结果保持一致）。
```

### 合格校准条件（缺一不可）

1. 运行来源为 `external_real`（`external_measured` 导入且非模拟）；`simulated` 永不接受。
2. 运行 `status=complete`、`outcome=pass`；`partial`、`invalid`、`fail`、`unknown` 均拒绝（原因码如 `run_partial`、`verdict_not_pass`）。
3. 协议/评测集身份与版本一致；原始观测与聚合摘要（sha256）可追溯校验一致。
4. 映射条件满足：候选组件/配置、硬件、模型、精度、上下文、并发条件、指标定义/单位/币种与当前估算一致。
5. 至少一个映射字段可被合格实测替换；否则不生成新报告。
6. 被更新、更晚的合格运行取代的旧运行（stale）拒绝。

### 溯源与不可变

- 新校准版本只追加，保存估算、估算来源、新推荐 ID、新报告 ID、复算结果。
- 新报告 provenance 含 `run_ids`、`benchmark_trace_ids`、`calibration_version_id`、`baseline_report_id`、`mapping_id`、`metric_changes`（估算前后值/实测值）等；旧报告/旧推荐不变。
- 校准后的 score evidence 带 `run:` / `trace:` / `calibration:` 来源，报告固定复算可追溯到具体 run 与 trace_id。

## 路径 C：被拒校准案例

### C1 部分覆盖（partial）

只导入 `q-1` 的观测，而评测集要求 `q-1` 与 `q-2`：

```
C1 部分覆盖导入: status=partial limit_reasons=('incomplete_measurement',)
C1 校准被拒: status=needs_new_test reasons=['run_partial/run_eligibility ×2 [candidate.lightweight_api.full_answer_latency_p95, candidate.lightweight_api.recall_at_k]'] new_report=None
```

导入运行被标为 `partial` 并记录 `limit_reasons`，`apply_calibration` 返回 `needs_new_test`，`new_report_id=None`，基线估算完全保留。

### C2 未达标（verdict=fail）

合成透传夹具运行（`origin=external_real` 仅用于链路验证，非真实实测数据）检索只命中 `doc-1`，而期望文档为 `doc-1`、`doc-2`，`recall@2=0.5`，低于协议阈值 `0.9`：

```
C2 未达标合成透传夹具运行: status=complete outcome=fail (recall@2=0.5 < 0.9)
C2 校准被拒: status=needs_new_test reasons=['verdict_not_pass/run_eligibility ×2 [candidate.lightweight_api.full_answer_latency_p95, candidate.lightweight_api.recall_at_k]'] new_report=None
```

失败绝不把估算写成 0：基线估算字段原样保留，不生成新报告/新推荐。

## 安全边界小结

```
限额运行(max_requests=1): status=partial limit_reasons=('max_requests_reached', 'incomplete_measurement') simulated=True
未授权外部适配器被拒: code=adapter_not_authorized，未创建 run
全程零外网、零付费调用；simulated 结果只存在于模拟运行记录中。
```

- 默认执行只走 `SimulatedAdapter`；`ExternalRealAdapter` 默认禁用，未授权在 preflight 直接拒绝且不创建 run。
- 结果导入全程离线、严格校验：重复键、超深、超大、NaN/Infinity、模拟冒充真实（`simulated_marked_as_real`）、敏感材料/路径/密钥均拒绝；外部运行不落 answer 正文。
- 输出脱敏：错误/路径/密钥/Cookie 统一脱敏，命令行不回显正文。

## 相关测试与验收入口

| 测试/脚本 | 覆盖 |
| --- | --- |
| `tests/unit/test_stage7_qa.py`（18 条） | 手算 Recall@K / Hit Rate@K / MRR、P50/P95/吞吐/成功率/单位成本、首字与完整时延、超时/失败/空/partial、分母辨别力、simulated/partial/invalid/fail 不可校准且不归零、协议/模型/硬件不可比、旧报告/推荐不可变、原始观测可重复聚合、合格校准后新推荐/新报告/固定复算、零外网与脱敏 |
| `docs/demo_stage7.py` | 本文两条体验路径 + 被拒校准案例的可运行脚本 |
| `tests/unit/test_stage7_{contracts,metrics,runtime,calibration,cli}.py`、`tests/e2e/test_benchmark_api.py` | 各阶段 7 模块的单元/端到端测试 |
| `docs/stage7-contracts.md`、`docs/stage7-cli.md` | 契约字段/口径与 CLI 用法 |

## 限制与阶段 8 接入点

- 当前只提供本地 `SimulatedAdapter` 与外部结果导入；`ExternalRealAdapter` 仅保留显式授权边界与 transport 接口，真实探针对接（真实检索/生成服务、异步任务、限流重试）属于阶段 8 的接入点。
- 本地模拟时延带 `simulated=True` 且受保护，只用于链路验证，不进入正式校准。
- 校准只替换显式 `MetricToEstimateMapping` 声明的字段，不发明新估算字段；未映射字段保持阶段 3/5 来源。
- 报告/推荐身份仍由阶段 6 的固定生成与复算校验保障，阶段 7 只增量附加校准来源快照与 provenance。
- 阶段 8 可在现有 `EvaluationAdapter` 接口上实现真实 adapter（提交任务、轮询、采集原始观测与 usage），沿用本阶段的不可覆盖存储、严格导入、通过判定与校准合格条件，无需放宽现有阈值。
