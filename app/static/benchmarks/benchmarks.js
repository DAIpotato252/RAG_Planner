"use strict";

/*
 * Stage-7 benchmark workspace script.
 *
 * Every request is same-origin and relative to the API base embedded by the
 * page (``/api/v1/benchmarks`` and ``/api/v1/reports``).  The script never
 * builds an absolute external URL, never loads a remote script or stylesheet
 * and never sends a request unless the user clicks a button or submits the
 * explicit, confirmed calibration form.  All dynamic text is written through
 * ``textContent`` so server data cannot become markup.
 */
(function () {
  var metaElement = document.getElementById("benchmark-meta");
  var meta = {};
  try {
    meta = JSON.parse((metaElement && metaElement.textContent) || "{}");
  } catch (error) {
    meta = {};
  }
  var API = meta.api_base || "/api/v1/benchmarks";
  var REPORTS = meta.reports_base || "/api/v1/reports";
  var statusTimer = null;

  function byId(id) {
    return document.getElementById(id);
  }

  function clear(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function el(tag, text, className) {
    var node = document.createElement(tag);
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    if (className) {
      node.className = className;
    }
    return node;
  }

  function showStatus(message, kind) {
    var bar = byId("benchmark-status");
    if (!bar) {
      return;
    }
    bar.textContent = String(message || "");
    bar.className = "status visible" + (kind ? " " + kind : "");
    if (statusTimer) {
      window.clearTimeout(statusTimer);
      statusTimer = null;
    }
    statusTimer = window.setTimeout(function () {
      bar.className = "status";
      bar.textContent = "";
    }, 6000);
  }

  function describeError(payload, statusCode) {
    var error = new Error("HTTP " + statusCode);
    error.status = statusCode;
    if (payload && payload.error && typeof payload.error === "object") {
      error.code = payload.error.code || "";
      error.details = payload.error.details;
      error.message =
        (error.code ? error.code + "：" : "") +
        (payload.error.message || "请求失败");
      if (
        payload.error.details &&
        typeof payload.error.details === "object" &&
        payload.error.details.reason_code
      ) {
        error.message += "（" + payload.error.details.reason_code + "）";
      }
    } else {
      error.message = "请求失败（HTTP " + statusCode + "）";
    }
    return error;
  }

  async function requestJson(path, options) {
    var init = Object.assign(
      {
        method: "GET",
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      },
      options || {}
    );
    var response = await fetch(path, init);
    var text = await response.text();
    var payload = null;
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch (error) {
        payload = null;
      }
    }
    if (!response.ok) {
      throw describeError(payload, response.status);
    }
    return payload;
  }

  function apiGet(path) {
    return requestJson(path);
  }

  function apiPost(path, body) {
    return requestJson(path, {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body || {}),
    });
  }

  function fmt(value) {
    if (value === null || value === undefined) {
      return "—";
    }
    if (typeof value === "boolean") {
      return value ? "是" : "否";
    }
    if (typeof value === "object") {
      try {
        return JSON.stringify(value);
      } catch (error) {
        return String(value);
      }
    }
    return String(value);
  }

  function fmtEstimate(value) {
    if (value === null || value === undefined) {
      return "—";
    }
    if (typeof value === "object" && "value_status" in value) {
      var status = value.value_status;
      if (status === "known") {
        if (value.lower !== undefined && value.upper !== undefined) {
          var range =
            value.lower === value.upper
              ? String(value.lower)
              : String(value.lower) + "–" + String(value.upper);
          return "known " + range + (value.unit ? " " + value.unit : "");
        }
        if (value.value !== undefined && value.value !== null) {
          return "known " + String(value.value) + (value.unit ? " " + value.unit : "");
        }
      }
      if (status === "unknown") {
        return "unknown（未知）" + (value.unit ? " / " + value.unit : "");
      }
      return fmt(value);
    }
    return fmt(value);
  }

  function sourceLabel(source) {
    if (source === "poc_measured") {
      return "阶段 7 PoC 实测（poc_measured）";
    }
    if (source === "document_sample") {
      return "阶段 5 文档样本（document_sample）";
    }
    if (source === "estimate") {
      return "估算（estimate）";
    }
    return fmt(source);
  }

  function encode(value) {
    return encodeURIComponent(String(value || "").trim());
  }

  function safeHref(href) {
    return typeof href === "string" && href.charAt(0) === "/" ? href : null;
  }

  var LINK_LABELS = {
    self: "当前资源",
    report: "报告 JSON API",
    report_download_json: "下载 JSON 报告",
    report_download_html: "下载 HTML 报告",
    report_provenance: "报告来源追溯",
    report_recompute: "复算报告",
    recommendation: "推荐",
    run: "运行详情",
    metric_sources: "指标来源",
    calibrations: "校准记录",
    baseline_report: "基准报告",
    baseline_report_provenance: "基准报告来源追溯",
    observations: "观测记录",
    protocol: "协议",
    eval_sets: "评测集",
    mappings: "映射",
    protocols: "协议",
    left: "左侧运行",
    right: "右侧运行",
  };

  function renderLinks(container, links) {
    if (!links || typeof links !== "object") {
      return;
    }
    var row = el("div", null, "row");
    Object.keys(links).forEach(function (key) {
      var href = safeHref(links[key]);
      if (!href) {
        return;
      }
      var anchor = el("a", LINK_LABELS[key] || key);
      anchor.setAttribute("href", href);
      row.appendChild(anchor);
    });
    if (row.childNodes.length) {
      container.appendChild(row);
    }
  }

  function renderTable(container, columns, rows) {
    if (!rows || !rows.length) {
      container.appendChild(el("p", "（无记录）", "notice"));
      return;
    }
    var table = el("table");
    var head = el("tr");
    columns.forEach(function (column) {
      head.appendChild(el("th", column.label));
    });
    var thead = el("thead");
    thead.appendChild(head);
    table.appendChild(thead);
    var tbody = el("tbody");
    rows.forEach(function (row) {
      var tr = el("tr");
      columns.forEach(function (column) {
        var cell =
          typeof column.value === "function"
            ? column.value(row)
            : fmt(row[column.key]);
        tr.appendChild(el("td", cell));
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    container.appendChild(table);
  }

  function renderObjectTable(container, rows, maxColumns) {
    if (!rows || !rows.length) {
      container.appendChild(el("p", "（无记录）", "notice"));
      return;
    }
    var keys = [];
    rows.forEach(function (row) {
      if (row && typeof row === "object") {
        Object.keys(row).forEach(function (key) {
          if (keys.indexOf(key) === -1) {
            keys.push(key);
          }
        });
      }
    });
    if (maxColumns && keys.length > maxColumns) {
      keys = keys.slice(0, maxColumns);
    }
    renderTable(
      container,
      keys.map(function (key) {
        return { key: key, label: key };
      }),
      rows
    );
  }

  function badge(text, kind) {
    return el("span", text, "badge" + (kind ? " " + kind : ""));
  }

  function renderJsonBlock(container, title, value) {
    var details = el("details");
    details.appendChild(el("summary", title));
    var pre = el("pre", JSON.stringify(value, null, 2), "json");
    details.appendChild(pre);
    container.appendChild(details);
  }

  function renderNotes(container, notes) {
    (notes || []).forEach(function (note) {
      container.appendChild(el("p", note, "notice"));
    });
  }

  function fillRunInputs(runId) {
    ["sources-run-id", "compare-left", "cal-run-id", "cal-form-run-id"].forEach(
      function (id) {
        var input = byId(id);
        if (input && !input.value) {
          input.value = runId;
        }
      }
    );
  }

  // ------------------------------------------------------------------ //
  // 1. Read-only document library
  // ------------------------------------------------------------------ //

  function renderDocumentList(container, items, emptyText, buttonLabel, onOpen) {
    clear(container);
    if (!items || !items.length) {
      container.appendChild(el("p", emptyText, "notice"));
      return;
    }
    items.forEach(function (item) {
      var box = el("div", null, "item");
      var title =
        item.title ||
        item.protocol_id ||
        item.eval_set_id ||
        item.mapping_id ||
        item.document_id;
      box.appendChild(el("div", title, "title"));
      var metaParts = [];
      ["document_id", "protocol_id", "protocol_version", "eval_set_id", "eval_set_version", "mapping_id", "mapping_version"].forEach(function (key) {
        if (item[key] !== undefined && item[key] !== null) {
          metaParts.push(key + "=" + item[key]);
        }
      });
      if (item.question_count !== undefined) {
        metaParts.push("问题数=" + item.question_count);
      }
      if (item.entry_count !== undefined) {
        metaParts.push("映射条目=" + item.entry_count);
      }
      if (item.candidate_ids && item.candidate_ids.length) {
        metaParts.push("候选=" + item.candidate_ids.join(", "));
      }
      if (item.threshold_count !== undefined) {
        metaParts.push("阈值规则=" + item.threshold_count);
      }
      box.appendChild(el("div", metaParts.join(" | "), "meta"));
      var button = el("button", buttonLabel);
      button.type = "button";
      button.className = "secondary";
      button.addEventListener("click", function () {
        onOpen(item.document_id);
      });
      box.appendChild(button);
      container.appendChild(box);
    });
  }

  function renderProtocolDetail(protocol) {
    var container = byId("protocol-detail");
    clear(container);
    if (!protocol) {
      return;
    }
    container.appendChild(
      el("h3", (protocol.protocol_id || "") + " @ " + (protocol.protocol_version || ""))
    );
    var dataset = protocol.dataset || {};
    var candidates = (protocol.candidates || [])
      .map(function (candidate) {
        return candidate.candidate_id;
      })
      .join(", ");
    var table = el("table");
    var rows = [
      ["标题", protocol.title],
      ["目标", protocol.objective],
      ["评测集", (dataset.eval_set_id || "") + " @ " + (dataset.eval_set_version || "")],
      ["候选", candidates],
      ["环境", fmt(protocol.environment && protocol.environment.summary ? protocol.environment.summary : protocol.environment)],
      ["负载", fmt(protocol.load)],
      ["阈值规则数", fmt((protocol.thresholds && protocol.thresholds.pass_criteria || []).length)],
    ];
    rows.forEach(function (pair) {
      var tr = el("tr");
      tr.appendChild(el("th", pair[0]));
      tr.appendChild(el("td", fmt(pair[1]).slice(0, 600)));
      table.appendChild(tr);
    });
    container.appendChild(table);
    renderJsonBlock(container, "协议完整 JSON", protocol);
    var note = el("p", "协议来自只读文档库或运行快照（同一校验器，无外网请求）。", "notice");
    container.appendChild(note);
  }

  async function loadLibrary() {
    var status = byId("library-status");
    clear(status);
    try {
      var results = await Promise.all([
        apiGet(API + "/protocols"),
        apiGet(API + "/eval-sets"),
        apiGet(API + "/mappings"),
      ]);
      var protocols = results[0];
      var evalSets = results[1];
      var mappings = results[2];
      renderDocumentList(
        byId("protocol-list"),
        protocols.documents,
        "文档库 benchmarks/protocols 为空或不存在；请放入协议 JSON 后刷新。",
        "查看协议",
        async function (documentId) {
          try {
            var protocol = await apiGet(API + "/protocols/" + encode(documentId));
            renderProtocolDetail(protocol);
            showStatus("已加载协议 " + documentId, "ok");
          } catch (error) {
            showStatus(error.message, "error");
          }
        }
      );
      renderDocumentList(
        byId("eval-set-list"),
        evalSets.documents,
        "暂无评测集文档。",
        "查看评测集",
        async function (documentId) {
          try {
            var evalSet = await apiGet(API + "/eval-sets/" + encode(documentId));
            var detail = byId("eval-set-detail");
            clear(detail);
            detail.textContent = JSON.stringify(evalSet, null, 2);
            showStatus("已加载评测集 " + documentId, "ok");
          } catch (error) {
            showStatus(error.message, "error");
          }
        }
      );
      renderDocumentList(
        byId("mapping-list"),
        mappings.documents,
        "暂无映射文档。",
        "查看映射",
        async function (documentId) {
          try {
            var mapping = await apiGet(API + "/mappings/" + encode(documentId));
            var detail = byId("mapping-detail");
            clear(detail);
            detail.textContent = JSON.stringify(mapping, null, 2);
            var mappingInput = byId("cal-form-mapping-id");
            if (mappingInput) {
              mappingInput.value = documentId;
            }
            showStatus("已加载映射 " + documentId, "ok");
          } catch (error) {
            showStatus(error.message, "error");
          }
        }
      );
      var skippedTotal =
        (protocols.skipped || []).length +
        (evalSets.skipped || []).length +
        (mappings.skipped || []).length;
      if (skippedTotal) {
        status.appendChild(
          el(
            "span",
            "有 " + skippedTotal + " 个文档未通过严格校验，已跳过（详情见 API skipped 字段）。",
            "error"
          )
        );
      }
    } catch (error) {
      status.appendChild(el("span", error.message, "error"));
    }
  }

  // ------------------------------------------------------------------ //
  // 2. Runs
  // ------------------------------------------------------------------ //

  function renderRunItems(container, runs, emptyText) {
    clear(container);
    if (!runs || !runs.length) {
      container.appendChild(el("p", emptyText, "notice"));
      return;
    }
    runs.forEach(function (run) {
      var box = el("div", null, "item");
      var line = el("div", null, "title");
      line.appendChild(el("span", run.run_id));
      line.appendChild(document.createTextNode(" "));
      var statusKind = run.status === "complete" ? "ok" : run.status === "failed" || run.status === "invalid" ? "error" : "warn";
      line.appendChild(badge("status=" + fmt(run.status), statusKind));
      line.appendChild(document.createTextNode(" "));
      line.appendChild(badge("verdict=" + fmt(run.verdict_outcome), run.verdict_outcome === "pass" ? "ok" : run.verdict_outcome && run.verdict_outcome !== "unknown" ? "warn" : ""));
      if (run.simulated) {
        line.appendChild(document.createTextNode(" "));
        line.appendChild(badge("simulated 模拟（不参与正式校准）", "warn"));
      }
      box.appendChild(line);
      box.appendChild(
        el(
          "div",
          "trace_id=" + fmt(run.trace_id) + " | protocol=" + fmt(run.protocol_id) + "@" + fmt(run.protocol_version) + " | eval_set=" + fmt(run.eval_set_id) + "@" + fmt(run.eval_set_version) + " | candidate=" + fmt(run.candidate_id) + " | origin=" + fmt(run.origin),
          "meta"
        )
      );
      box.appendChild(
        el(
          "div",
          "requests=" + fmt(run.requests_completed) + "/" + fmt(run.requests_planned) + " | failure_stage=" + fmt(run.failure_stage) + " | limit_reasons=" + fmt(run.limit_reasons) + " | finished_at=" + fmt(run.finished_at),
          "meta"
        )
      );
      var row = el("div", null, "row");
      var detailButton = el("button", "查看运行详情");
      detailButton.type = "button";
      detailButton.addEventListener("click", function () {
        loadRunDetail(run.run_id);
        fillRunInputs(run.run_id);
      });
      row.appendChild(detailButton);
      var sourcesButton = el("button", "查看指标来源");
      sourcesButton.type = "button";
      sourcesButton.className = "secondary";
      sourcesButton.addEventListener("click", function () {
        var input = byId("sources-run-id");
        if (input) {
          input.value = run.run_id;
        }
        loadMetricSources(run.run_id);
      });
      row.appendChild(sourcesButton);
      box.appendChild(row);
      container.appendChild(box);
    });
  }

  async function refreshRuns() {
    var container = byId("run-list");
    try {
      var statusValue = byId("query-status").value;
      var path = API + "/runs?limit=100";
      if (statusValue) {
        path += "&status=" + encode(statusValue);
      }
      var payload = await apiGet(path);
      renderRunItems(container, payload.runs, "暂无 benchmark 运行记录。");
    } catch (error) {
      clear(container);
      container.appendChild(el("p", error.message, "error"));
    }
  }

  async function queryByRunId() {
    var runId = byId("query-run-id").value.trim();
    if (!runId) {
      showStatus("请输入 run_id", "error");
      return;
    }
    try {
      var run = await apiGet(API + "/runs/" + encode(runId));
      fillRunInputs(run.run.run_id);
      await loadRunDetail(run.run.run_id);
      showStatus("已按 run_id 查询 " + run.run.run_id, "ok");
    } catch (error) {
      renderDetailError("run-detail", error);
      showStatus(error.message, "error");
    }
  }

  async function queryTrace() {
    var traceId = byId("query-trace-id").value.trim();
    var container = byId("trace-result");
    clear(container);
    if (!traceId) {
      showStatus("请输入 trace_id", "error");
      return;
    }
    try {
      var payload = await apiGet(API + "/traces/" + encode(traceId));
      container.appendChild(
        el(
          "p",
          "trace_id=" + traceId + "：运行 " + payload.counts.runs + " 个，校准版本 " + payload.counts.calibrations + " 个",
          "notice"
        )
      );
      var runBox = el("div");
      container.appendChild(runBox);
      renderRunItems(runBox, payload.runs, "该 trace_id 没有关联的 benchmark 运行。");
      if (payload.calibrations && payload.calibrations.length) {
        var calBox = el("div");
        container.appendChild(calBox);
        renderCalibrationItems(calBox, payload.calibrations);
      }
      showStatus("已按 trace_id 查询到 " + payload.counts.runs + " 个运行", "ok");
    } catch (error) {
      container.appendChild(el("p", error.message, "error"));
      showStatus(error.message, "error");
    }
  }

  function renderDetailError(containerId, error) {
    var container = byId(containerId);
    clear(container);
    container.appendChild(el("p", error.message, "error"));
  }

  function flattenAggregate(aggregate) {
    var rows = [];
    if (!aggregate || typeof aggregate !== "object") {
      return rows;
    }
    Object.keys(aggregate).sort().forEach(function (name) {
      var value = aggregate[name];
      if (name === "retrieval_metrics" || name === "answer_metrics") {
        (Array.isArray(value) ? value : []).forEach(function (item) {
          var metric = item.value || {};
          rows.push({
            metric: item.metric_name + (item.k != null ? "@" + item.k : ""),
            statistic: "value",
            value: metric.value,
            unit: metric.unit,
            value_status: metric.value_status,
            method_id: item.method_id,
          });
        });
        return;
      }
      if (!value || typeof value !== "object") {
        return;
      }
      if ("value_status" in value) {
        rows.push({
          metric: name,
          statistic: "value",
          value: value.value,
          unit: value.unit,
          value_status: value.value_status,
        });
        return;
      }
      if ("p95" in value || "sample_count" in value) {
        ["p50", "p95", "p99", "mean", "min", "max"].forEach(function (stat) {
          if (value[stat] && typeof value[stat] === "object") {
            rows.push({
              metric: name,
              statistic: stat,
              value: value[stat].value,
              unit: value[stat].unit,
              value_status: value[stat].value_status,
            });
          }
        });
      }
    });
    return rows;
  }

  function renderRunDetail(detail) {
    var container = byId("run-detail");
    clear(container);
    var run = detail.run;
    container.appendChild(el("h3", "运行详情：" + run.run_id));
    var badges = el("div", null, "row");
    badges.appendChild(badge("status=" + fmt(run.status), run.status === "complete" ? "ok" : run.status === "failed" || run.status === "invalid" ? "error" : "warn"));
    var verdictOutcome = detail.failure && detail.failure.verdict_outcome;
    badges.appendChild(badge("verdict=" + fmt(verdictOutcome), verdictOutcome === "pass" ? "ok" : verdictOutcome === "fail" || verdictOutcome === "invalid" ? "error" : ""));
    badges.appendChild(badge("origin=" + fmt(run.origin), run.simulated ? "warn" : ""));
    if (run.simulated) {
      badges.appendChild(badge("simulated 模拟（不参与正式校准）", "warn"));
    }
    container.appendChild(badges);
    renderNotes(container, detail.notes);

    var infoRows = [
      ["run_id", run.run_id],
      ["trace_id", run.trace_id],
      ["protocol", fmt(run.protocol_id) + " @ " + fmt(run.protocol_version)],
      ["eval_set", fmt(run.eval_set_id) + " @ " + fmt(run.eval_set_version)],
      ["eval_set_content_digest", fmt(run.eval_set_content_digest)],
      ["candidate", run.candidate_id],
      ["probe", fmt(run.probe_name) + " / " + fmt(run.probe_version)],
      ["executor", fmt(run.executor)],
      ["requests", fmt(run.requests_completed) + " / " + fmt(run.requests_planned) + "（失败 " + fmt(run.requests_failed) + "）"],
      ["started_at", fmt(run.started_at)],
      ["finished_at", fmt(run.finished_at)],
      ["status / outcome", fmt(run.status) + " / " + fmt(run.outcome)],
      ["failure_stage", fmt(detail.failure.failure_stage)],
      ["limit_reasons", fmt(detail.failure.limit_reasons)],
    ];
    renderTable(
      container,
      [
        { label: "字段", value: function (row) { return row[0]; } },
        { label: "值", value: function (row) { return row[1]; } },
      ],
      infoRows
    );

    var actions = el("div", null, "row");
    var protocolButton = el("button", "查看协议快照");
    protocolButton.type = "button";
    protocolButton.className = "secondary";
    protocolButton.addEventListener("click", async function () {
      try {
        var protocol = await apiGet(API + "/runs/" + encode(run.run_id) + "/protocol");
        renderProtocolDetail(protocol);
        if (byId("protocol-detail").scrollIntoView) {
          byId("protocol-detail").scrollIntoView({ behavior: "smooth" });
        }
      } catch (error) {
        showStatus(error.message, "error");
      }
    });
    actions.appendChild(protocolButton);
    var sourcesButton = el("button", "查看指标来源");
    sourcesButton.type = "button";
    sourcesButton.className = "secondary";
    sourcesButton.addEventListener("click", function () {
      var input = byId("sources-run-id");
      if (input) {
        input.value = run.run_id;
      }
      loadMetricSources(run.run_id);
    });
    actions.appendChild(sourcesButton);
    container.appendChild(actions);
    renderLinks(container, detail.links);

    if (detail.failure.has_failure) {
      container.appendChild(el("h4", "失败原因 / 限制说明"));
      var failureBox = el("div");
      container.appendChild(failureBox);
      if (detail.failure.error_message) {
        failureBox.appendChild(el("p", "error_message：" + detail.failure.error_message, "notice error"));
      }
      if (detail.failure.verdict_reasons && detail.failure.verdict_reasons.length) {
        renderObjectTable(failureBox, detail.failure.verdict_reasons, 8);
      } else if (!detail.failure.error_message) {
        failureBox.appendChild(
          el("p", "failure_stage=" + fmt(detail.failure.failure_stage) + "，详见 limit_reasons / 判定明细。", "notice")
        );
      }
    }

    if (detail.verdict) {
      container.appendChild(el("h4", "通过判定"));
      var verdictBox = el("div");
      container.appendChild(verdictBox);
      verdictBox.appendChild(el("p", "outcome=" + fmt(detail.verdict.outcome), "notice"));
      if (detail.verdict.reasons && detail.verdict.reasons.length) {
        renderObjectTable(verdictBox, detail.verdict.reasons, 8);
      }
      if (detail.verdict.threshold_results && detail.verdict.threshold_results.length) {
        renderTable(
          verdictBox,
          [
            { key: "metric_name", label: "指标" },
            { key: "statistic", label: "统计量" },
            { key: "comparator", label: "比较" },
            { key: "threshold", label: "阈值" },
            {
              key: "observed",
              label: "观测值",
              value: function (row) {
                var observed = row.observed || {};
                return fmt(observed.value) + (observed.unit ? " " + observed.unit : "");
              },
            },
            { key: "outcome", label: "结果" },
            { key: "rule_id", label: "规则" },
          ],
          detail.verdict.threshold_results
        );
      }
    }

    if (detail.aggregate) {
      container.appendChild(el("h4", "聚合结果（实测）"));
      var aggregateBox = el("div");
      container.appendChild(aggregateBox);
      var aggregateRows = flattenAggregate(detail.aggregate);
      if (aggregateRows.length) {
        renderTable(
          aggregateBox,
          [
            { key: "metric", label: "指标" },
            { key: "statistic", label: "统计量" },
            { key: "value", label: "值" },
            { key: "unit", label: "单位" },
            { key: "value_status", label: "状态" },
            { key: "method_id", label: "方法" },
          ],
          aggregateRows
        );
      } else {
        aggregateBox.appendChild(el("p", "聚合结构为空或无法展开，见下方完整 JSON。", "notice"));
      }
      renderJsonBlock(aggregateBox, "完整聚合 JSON", detail.aggregate);
      renderJsonBlock(aggregateBox, "指标元数据 metric_metadata", detail.metric_metadata);
    }

    container.appendChild(el("h4", "观测记录（脱敏摘要）"));
    var observations = detail.observations || {};
    container.appendChild(
      el(
        "p",
        "共 " + fmt(observations.count) + " 条；outcome 计数 " + fmt(observations.outcome_counts) + "；全部为 simulated=" + fmt(observations.all_observations_simulated) + "；不包含回答正文或原始错误文本。",
        "notice"
      )
    );
    if (observations.items && observations.items.length) {
      var obsTable = el("div");
      container.appendChild(obsTable);
      renderTable(
        obsTable,
        [
          { key: "observation_id", label: "observation_id" },
          { key: "question_id", label: "question_id" },
          { key: "repeat_index", label: "repeat" },
          { key: "outcome", label: "outcome" },
          { key: "valid", label: "valid" },
          {
            key: "latency",
            label: "full_answer(ms)",
            value: function (row) {
              return fmt(row.latency && row.latency.full_answer && row.latency.full_answer.value);
            },
          },
          { key: "retrieved_document_count", label: "检索文档数" },
          { key: "usage_source", label: "usage 来源" },
          { key: "simulated", label: "simulated" },
        ],
        observations.items
      );
      if (observations.truncated) {
        container.appendChild(el("p", "仅显示前 " + observations.observation_limit + " 条；完整观测可通过 API 分页获取。", "notice"));
      }
    }
    if (detail.invalid_samples && detail.invalid_samples.length) {
      container.appendChild(el("h4", "无效样本"));
      var invalidBox = el("div");
      container.appendChild(invalidBox);
      renderObjectTable(invalidBox, detail.invalid_samples, 8);
    }
    if (detail.events && detail.events.length) {
      container.appendChild(el("h4", "事件与失败阶段记录"));
      var eventsBox = el("div");
      container.appendChild(eventsBox);
      renderTable(
        eventsBox,
        [
          { key: "recorded_at", label: "时间" },
          { key: "event_type", label: "类型" },
          { key: "stage", label: "阶段" },
          { key: "message", label: "消息" },
        ],
        detail.events.slice(-30)
      );
    }
  }

  async function loadRunDetail(runId) {
    fillRunInputs(runId);
    try {
      var detail = await apiGet(API + "/runs/" + encode(runId));
      renderRunDetail(detail);
      showStatus("已加载运行 " + runId, "ok");
      return detail;
    } catch (error) {
      renderDetailError("run-detail", error);
      showStatus(error.message, "error");
      return null;
    }
  }

  // ------------------------------------------------------------------ //
  // 3. Metric sources
  // ------------------------------------------------------------------ //

  async function loadMetricSources(runId) {
    var container = byId("sources-result");
    clear(container);
    if (!runId) {
      showStatus("请输入 run_id", "error");
      return;
    }
    try {
      var payload = await apiGet(API + "/runs/" + encode(runId) + "/metric-sources");
      container.appendChild(el("h3", "指标来源：" + payload.run_id));
      var badges = el("div", null, "row");
      badges.appendChild(badge("origin=" + fmt(payload.origin), payload.simulated ? "warn" : ""));
      badges.appendChild(badge("verdict=" + fmt(payload.verdict && payload.verdict.outcome)));
      if (payload.simulated) {
        badges.appendChild(badge("simulated 模拟（不参与正式校准）", "warn"));
      }
      container.appendChild(badges);
      renderNotes(container, payload.notes);
      renderLinks(container, payload.links);

      container.appendChild(el("h4", "实测指标（阶段 7 PoC 实测，poc_measured）"));
      var measuredBox = el("div");
      container.appendChild(measuredBox);
      renderTable(
        measuredBox,
        [
          { key: "metric_name", label: "指标" },
          { key: "statistic", label: "统计量" },
          { key: "k", label: "k" },
          { key: "value", label: "值" },
          { key: "unit", label: "单位" },
          { key: "value_status", label: "状态" },
        ],
        payload.measured_metrics || []
      );

      container.appendChild(el("h4", "候选估算字段来源（estimate / document_sample / poc_measured）"));
      var fieldsBox = el("div");
      container.appendChild(fieldsBox);
      if (payload.estimate_fields && payload.estimate_fields.length) {
        renderTable(
          fieldsBox,
          [
            { key: "estimate_field", label: "估算字段" },
            {
              key: "source_before",
              label: "校准前来源",
              value: function (row) {
                return sourceLabel(row.source_before);
              },
            },
            {
              key: "source_after",
              label: "当前来源",
              value: function (row) {
                return sourceLabel(row.source_after);
              },
            },
            { key: "applied", label: "已应用校准" },
            {
              key: "previous_estimate",
              label: "原估算",
              value: function (row) {
                return fmtEstimate(row.previous_estimate);
              },
            },
            {
              key: "measured",
              label: "阶段 7 PoC 实测",
              value: function (row) {
                return fmtEstimate(row.measured);
              },
            },
            {
              key: "new_estimate",
              label: "校准后估算",
              value: function (row) {
                return fmtEstimate(row.new_estimate);
              },
            },
            { key: "rejection_reason", label: "拒绝原因" },
            { key: "calibration_id", label: "校准记录" },
            { key: "calibration_version_id", label: "校准版本" },
          ],
          payload.estimate_fields
        );
      } else {
        fieldsBox.appendChild(
          el("p", "该运行尚无已记录的映射校准；估算字段的基线来源见报告 provenance（旧报告仅含估算/未知）。", "notice")
        );
      }
      if (payload.calibrations && payload.calibrations.length) {
        container.appendChild(el("h4", "关联的校准版本"));
        var calBox = el("div");
        container.appendChild(calBox);
        renderCalibrationItems(calBox, payload.calibrations);
      }
      renderJsonBlock(container, "指标来源完整 JSON", payload);
      showStatus("已加载 " + runId + " 的指标来源", "ok");
    } catch (error) {
      container.appendChild(el("p", error.message, "error"));
      showStatus(error.message, "error");
    }
  }

  // ------------------------------------------------------------------ //
  // 4. Comparability
  // ------------------------------------------------------------------ //

  async function loadComparability() {
    var left = byId("compare-left").value.trim();
    var right = byId("compare-right").value.trim();
    var container = byId("comparability-result");
    clear(container);
    if (!left || !right) {
      showStatus("请填写左侧与右侧 run_id", "error");
      return;
    }
    try {
      var payload = await apiGet(
        API + "/runs/" + encode(left) + "/comparability?other_run_id=" + encode(right)
      );
      container.appendChild(el("h3", "可比较性：" + left + " ↔ " + right));
      var badges = el("div", null, "row");
      badges.appendChild(badge(payload.comparable ? "可比较" : "不可比较（存在警告）", payload.comparable ? "ok" : "warn"));
      container.appendChild(badges);
      if (payload.reasons && payload.reasons.length) {
        container.appendChild(el("h4", "警告（原因）"));
        var warnBox = el("div");
        container.appendChild(warnBox);
        renderTable(
          warnBox,
          [
            { key: "code", label: "原因代码" },
            { key: "field", label: "字段" },
            { key: "message", label: "说明" },
          ],
          payload.reasons
        );
      }
      container.appendChild(el("h4", "身份一致性"));
      var identity = payload.identity || {};
      var identityRows = Object.keys(identity).map(function (key) {
        return [key, fmt(identity[key])];
      });
      renderTable(
        container,
        [
          { label: "检查项", value: function (row) { return row[0]; } },
          { label: "值", value: function (row) { return row[1]; } },
        ],
        identityRows
      );
      renderNotes(container, payload.notes);
      renderLinks(container, payload.links);
      renderJsonBlock(container, "可比较性完整 JSON", payload);
    } catch (error) {
      container.appendChild(el("p", error.message, "error"));
      showStatus(error.message, "error");
    }
  }

  // ------------------------------------------------------------------ //
  // 5. Calibration versions and confirmation
  // ------------------------------------------------------------------ //

  function renderCalibrationItems(container, items) {
    clear(container);
    if (!items || !items.length) {
      container.appendChild(el("p", "暂无校准版本记录。", "notice"));
      return;
    }
    items.forEach(function (item) {
      var box = el("div", null, "item");
      var line = el("div", null, "title");
      line.appendChild(el("span", item.version_id || "（无版本 ID）"));
      line.appendChild(document.createTextNode(" "));
      line.appendChild(
        badge(
          item.status === "calibrated" ? "已校准（calibrated）" : item.status === "needs_new_test" ? "需重新实测（needs_new_test）" : fmt(item.status),
          item.status === "calibrated" ? "ok" : "warn"
        )
      );
      box.appendChild(line);
      box.appendChild(
        el(
          "div",
          "run_id=" + fmt(item.run_id) + " | trace_id=" + fmt(item.trace_id) + " | mapping=" + fmt(item.mapping_id) + "@" + fmt(item.mapping_version) + " | created_at=" + fmt(item.created_at),
          "meta"
        )
      );
      box.appendChild(
        el(
          "div",
          "baseline_report=" + fmt(item.baseline_report_id) + " | new_report=" + fmt(item.new_report_id) + " | new_recommendation=" + fmt(item.new_recommendation_id),
          "meta"
        )
      );
      renderLinks(box, item.links);
      if (item.new_report_id) {
        var reportLink = el("a", "打开新报告 JSON");
        reportLink.setAttribute("href", REPORTS + "/" + encodeURIComponent(item.new_report_id));
        box.appendChild(reportLink);
        var provenanceLink = el("a", "新报告来源追溯");
        provenanceLink.setAttribute("href", API + "/reports/" + encodeURIComponent(item.new_report_id) + "/provenance");
        box.appendChild(document.createTextNode(" "));
        box.appendChild(provenanceLink);
      }
      var row = el("div", null, "row");
      var detailButton = el("button", "查看校准详情");
      detailButton.type = "button";
      detailButton.className = "secondary";
      detailButton.addEventListener("click", function () {
        loadCalibrationDetail(item.version_id, "calibration-result");
      });
      row.appendChild(detailButton);
      var fillButton = el("button", "填入校准表单");
      fillButton.type = "button";
      fillButton.className = "secondary";
      fillButton.addEventListener("click", function () {
        var runInput = byId("cal-form-run-id");
        var reportInput = byId("cal-form-report-id");
        if (runInput && item.run_id) {
          runInput.value = item.run_id;
        }
        if (reportInput && item.baseline_report_id) {
          reportInput.value = item.baseline_report_id;
        }
        if (item.mapping_id) {
          var mappingInput = byId("cal-form-mapping-id");
          if (mappingInput) {
            mappingInput.value = item.mapping_id;
          }
        }
        showStatus("已填入校准表单（仍需勾选确认并显式提交）", "ok");
      });
      row.appendChild(fillButton);
      box.appendChild(row);
      container.appendChild(box);
    });
  }

  async function refreshCalibrations() {
    var container = byId("calibration-list");
    try {
      var runId = (byId("cal-run-id") && byId("cal-run-id").value.trim()) || "";
      var path = API + "/calibrations?limit=20";
      if (runId) {
        path += "&run_id=" + encode(runId);
      }
      var payload = await apiGet(path);
      renderCalibrationItems(container, payload.calibrations || []);
    } catch (error) {
      clear(container);
      container.appendChild(el("p", error.message, "error"));
    }
  }

  function renderCalibrationOutcome(container, payload) {
    clear(container);
    var badges = el("div", null, "row");
    badges.appendChild(
      badge(
        payload.status === "calibrated" ? "校准已应用（calibrated）" : payload.status === "needs_new_test" ? "拒绝应用，需要重新实测（needs_new_test）" : fmt(payload.status),
        payload.status === "calibrated" ? "ok" : "warn"
      )
    );
    badges.appendChild(badge("run=" + fmt(payload.run_id)));
    badges.appendChild(badge("trace=" + fmt(payload.trace_id)));
    container.appendChild(badges);
    container.appendChild(
      el(
        "p",
        "mapping=" + fmt(payload.mapping_id) + "@" + fmt(payload.mapping_version) + " | version=" + fmt(payload.version && payload.version.version_id) + " | created_at=" + fmt(payload.created_at),
        "notice"
      )
    );
    if (payload.reasons && payload.reasons.length) {
      container.appendChild(el("h4", "拒绝/不可用原因（结构化）"));
      var reasonBox = el("div");
      container.appendChild(reasonBox);
      renderObjectTable(reasonBox, payload.reasons, 8);
    }
    if (payload.version) {
      var version = payload.version;
      container.appendChild(el("h4", "校准版本与建议"));
      container.appendChild(
        el(
          "p",
          "applied_fields=" + fmt(version.applied_fields) + " | rejected_fields=" + fmt(version.rejected_fields) + " | new_report_id=" + fmt(version.new_report_id) + " | new_recommendation_id=" + fmt(version.new_recommendation_id),
          "notice"
        )
      );
      if (version.estimate_sources) {
        renderJsonBlock(container, "estimate_sources（字段 → 来源）", version.estimate_sources);
      }
      if (version.estimates) {
        renderJsonBlock(container, "校准后估算 estimates", version.estimates);
      }
    }
    if (payload.records && payload.records.length) {
      container.appendChild(el("h4", "校准记录（原估算 / 实测 / 拒绝原因）"));
      var recordBox = el("div");
      container.appendChild(recordBox);
      renderTable(
        recordBox,
        [
          { key: "estimate_field", label: "估算字段" },
          { key: "applied", label: "已应用" },
          {
            key: "previous_estimate",
            label: "原估算",
            value: function (row) {
              return fmtEstimate(row.previous_estimate);
            },
          },
          {
            key: "measured",
            label: "阶段 7 PoC 实测",
            value: function (row) {
              return fmtEstimate(row.measured);
            },
          },
          {
            key: "new_estimate",
            label: "新估算",
            value: function (row) {
              return fmtEstimate(row.new_estimate);
            },
          },
          { key: "rejection_reason", label: "拒绝原因" },
          { key: "calibration_id", label: "校准记录 ID" },
        ],
        payload.records
      );
    }
    if (payload.recalculation) {
      container.appendChild(el("h4", "复算结果"));
      renderJsonBlock(container, "recalculation JSON（含复算状态与差异）", payload.recalculation);
    }
    renderLinks(container, payload.links);
    renderJsonBlock(container, "校准结果完整 JSON", payload);
  }

  async function loadCalibrationDetail(versionId, targetId) {
    var container = byId(targetId);
    clear(container);
    if (!versionId) {
      showStatus("缺少校准版本 ID", "error");
      return;
    }
    try {
      var payload = await apiGet(API + "/calibrations/" + encode(versionId));
      renderCalibrationOutcome(container, payload);
      showStatus("已加载校准版本 " + versionId, "ok");
    } catch (error) {
      container.appendChild(el("p", error.message, "error"));
      showStatus(error.message, "error");
    }
  }

  async function submitCalibration() {
    var container = byId("calibration-result");
    clear(container);
    var runId = byId("cal-form-run-id").value.trim();
    var reportId = byId("cal-form-report-id").value.trim();
    var mappingId = byId("cal-form-mapping-id").value.trim();
    if (!runId || !reportId || !mappingId) {
      container.appendChild(
        el("p", "run_id、baseline_report_id 与 mapping_id 均为必填；本操作不会在未确认时提交。", "error")
      );
      return;
    }
    var estimates;
    try {
      estimates = JSON.parse(byId("cal-form-estimates").value || "{}");
    } catch (error) {
      container.appendChild(el("p", "baseline_estimates 不是合法 JSON。", "error"));
      return;
    }
    if (!estimates || typeof estimates !== "object" || Array.isArray(estimates)) {
      container.appendChild(el("p", "baseline_estimates 必须是字段 → EstimateValue 的 JSON 对象。", "error"));
      return;
    }
    var scoreTargets = null;
    var rawTargets = byId("cal-form-score-targets").value.trim();
    if (rawTargets) {
      try {
        scoreTargets = JSON.parse(rawTargets);
      } catch (error) {
        container.appendChild(el("p", "score_targets 不是合法 JSON。", "error"));
        return;
      }
    }
    var body = {
      run_id: runId,
      baseline_report_id: reportId,
      mapping_id: mappingId,
      baseline_estimates: estimates,
      confirm: Boolean(byId("cal-form-confirm").checked),
    };
    var template = byId("cal-form-template").value.trim();
    if (template) {
      body.target_template_id = template;
    }
    var versionId = byId("cal-form-version-id").value.trim();
    if (versionId) {
      body.version_id = versionId;
    }
    if (scoreTargets !== null) {
      body.score_targets = scoreTargets;
    }
    try {
      var payload = await apiPost(API + "/calibrations", body);
      renderCalibrationOutcome(container, payload);
      showStatus(
        payload.status === "calibrated"
          ? "校准已应用：已生成新推荐与新报告（旧报告不改写）"
          : "校准确认已处理：结果为 needs_new_test（原估算保留）",
        payload.status === "calibrated" ? "ok" : "error"
      );
      refreshCalibrations();
    } catch (error) {
      container.appendChild(el("p", error.message, "error"));
      showStatus(error.message, "error");
    }
  }

  // ------------------------------------------------------------------ //
  // 6. Report provenance and recompute
  // ------------------------------------------------------------------ //

  function renderProvenance(payload) {
    var container = byId("provenance-result");
    clear(container);
    container.appendChild(el("h3", "报告来源追溯：" + payload.report_id));
    var badges = el("div", null, "row");
    badges.appendChild(
      badge(
        payload.has_provenance ? "含阶段 7 PoC 校准来源" : "旧报告：无 provenance（全部为估算/未知）",
        payload.has_provenance ? "ok" : "warn"
      )
    );
    container.appendChild(badges);
    container.appendChild(el("p", payload.note, "notice"));
    renderLinks(container, payload.links);
    var summary = payload.metric_source_summary || {};
    container.appendChild(el("h4", "指标来源分布"));
    var summaryBox = el("div");
    container.appendChild(summaryBox);
    renderTable(
      summaryBox,
      [
        { label: "来源", value: function (row) { return row[0]; } },
        {
          label: "字段",
          value: function (row) {
            return row[1] && row[1].length ? row[1].join(", ") : "—";
          },
        },
      ],
      [
        ["估算（estimate）", summary.estimate || []],
        ["阶段 5 文档样本（document_sample）", summary.document_sample || []],
        ["阶段 7 PoC 实测（poc_measured）", summary.poc_measured || []],
      ]
    );
    if (payload.provenance) {
      var provenance = payload.provenance;
      container.appendChild(el("h4", "校准链接"));
      container.appendChild(
        el(
          "p",
          "calibration_version_id=" + fmt(provenance.calibration_version_id) + " | calibration_ids=" + fmt(provenance.calibration_ids) + " | run_ids=" + fmt(provenance.run_ids) + " | benchmark_trace_ids=" + fmt(provenance.benchmark_trace_ids) + " | baseline_report_id=" + fmt(provenance.baseline_report_id),
          "notice"
        )
      );
      if (payload.metric_changes && payload.metric_changes.length) {
        container.appendChild(el("h4", "校准前后变化"));
        var changesBox = el("div");
        container.appendChild(changesBox);
        renderTable(
          changesBox,
          [
            { key: "estimate_field", label: "估算字段" },
            { key: "benchmark_metric", label: "实测指标" },
            { key: "aggregate_statistic", label: "统计量" },
            {
              key: "source_before",
              label: "校准前来源",
              value: function (row) {
                return sourceLabel(row.source_before);
              },
            },
            {
              key: "source_after",
              label: "校准后来源",
              value: function (row) {
                return sourceLabel(row.source_after);
              },
            },
            {
              key: "baseline_estimate",
              label: "校准前估算",
              value: function (row) {
                return fmtEstimate(row.baseline_estimate);
              },
            },
            {
              key: "measured",
              label: "阶段 7 PoC 实测",
              value: function (row) {
                return fmtEstimate(row.measured);
              },
            },
            {
              key: "calibrated_estimate",
              label: "校准后估算",
              value: function (row) {
                return fmtEstimate(row.calibrated_estimate);
              },
            },
            { key: "applied", label: "已应用" },
            { key: "rejection_reason", label: "拒绝原因" },
            { key: "run_id", label: "run_id" },
            { key: "trace_id", label: "trace_id" },
          ],
          payload.metric_changes
        );
      }
      var impact = payload.ranking_impact;
      if (impact) {
        container.appendChild(el("h4", "是否影响推荐排序"));
        var impactBox = el("div");
        container.appendChild(impactBox);
        impactBox.appendChild(
          badge(
            impact.affects_ranking ? "影响推荐排序/分档" : "不影响推荐排序/分档",
            impact.affects_ranking ? "warn" : "ok"
          )
        );
        impactBox.appendChild(el("p", impact.summary, "notice"));
        renderTable(
          impactBox,
          [
            { key: "tier", label: "档位" },
            { key: "baseline_template", label: "校准前模板" },
            { key: "calibrated_template", label: "校准后模板" },
            { key: "baseline_status", label: "校准前状态" },
            { key: "calibrated_status", label: "校准后状态" },
          ],
          ["economic", "balanced", "high_quality"].map(function (tier) {
            return {
              tier: tier,
              baseline_template: fmt(impact.baseline_tier_templates && impact.baseline_tier_templates[tier]),
              calibrated_template: fmt(impact.calibrated_tier_templates && impact.calibrated_tier_templates[tier]),
              baseline_status: fmt(impact.baseline_tier_statuses && impact.baseline_tier_statuses[tier]),
              calibrated_status: fmt(impact.calibrated_tier_statuses && impact.calibrated_tier_statuses[tier]),
            };
          })
        );
        impactBox.appendChild(
          el(
            "p",
            "changed_fields=" + fmt(impact.changed_fields) + " | 最小可行档：" + fmt(impact.baseline_minimum_viable_tier) + " → " + fmt(impact.calibrated_minimum_viable_tier),
            "notice"
          )
        );
      }
    }
    if (payload.benchmark_runs && payload.benchmark_runs.length) {
      container.appendChild(el("h4", "关联的 benchmark 运行"));
      var runsBox = el("div");
      container.appendChild(runsBox);
      payload.benchmark_runs.forEach(function (run) {
        var box = el("div", null, "item");
        box.appendChild(
          el(
            "div",
            "run_id=" + fmt(run.run_id) + " | trace_id=" + fmt(run.trace_id) + " | status=" + fmt(run.status) + " | verdict=" + fmt(run.verdict_outcome) + " | origin=" + fmt(run.origin) + (run.simulated ? " | simulated（不参与正式校准）" : ""),
            "meta"
          )
        );
        renderLinks(box, run.links);
        runsBox.appendChild(box);
      });
    }
    if (payload.calibrations && payload.calibrations.length) {
      container.appendChild(el("h4", "关联的校准版本"));
      var calsBox = el("div");
      container.appendChild(calsBox);
      renderCalibrationItems(calsBox, payload.calibrations);
    }
    renderJsonBlock(container, "来源追溯完整 JSON", payload);
  }

  async function loadProvenance() {
    var reportId = byId("prov-report-id").value.trim();
    var container = byId("provenance-result");
    clear(container);
    if (!reportId) {
      showStatus("请输入 report_id", "error");
      return;
    }
    try {
      var payload = await apiGet(API + "/reports/" + encode(reportId) + "/provenance");
      renderProvenance(payload);
      showStatus("已加载报告 " + reportId + " 的来源追溯", "ok");
    } catch (error) {
      container.appendChild(el("p", error.message, "error"));
      showStatus(error.message, "error");
    }
  }

  async function runRecompute() {
    var reportId = byId("prov-report-id").value.trim();
    var container = byId("recompute-result");
    clear(container);
    if (!reportId) {
      showStatus("请输入 report_id", "error");
      return;
    }
    try {
      var payload = await apiPost(API + "/reports/" + encode(reportId) + "/recompute", {});
      container.appendChild(el("h3", "报告复算：" + payload.report_id));
      var badges = el("div", null, "row");
      badges.appendChild(
        badge(
          payload.status === "matched" ? "复算一致（matched）" : fmt(payload.status),
          payload.status === "matched" ? "ok" : "error"
        )
      );
      badges.appendChild(badge("已比较字段数=" + fmt(payload.compared_field_count)));
      badges.appendChild(
        badge(
          payload.calibration_source ? "含校准来源快照" : "无校准来源快照（旧路径）",
          payload.calibration_source ? "ok" : ""
        )
      );
      container.appendChild(badges);
      container.appendChild(
        el(
          "p",
          "report_digest=" + fmt(payload.report_digest) + " | recomputed_digest=" + fmt(payload.recomputed_digest) + " | ignored_fields=" + fmt(payload.ignored_fields),
          "notice"
        )
      );
      if (payload.differences && payload.differences.length) {
        container.appendChild(el("h4", "差异"));
        var diffBox = el("div");
        container.appendChild(diffBox);
        renderObjectTable(diffBox, payload.differences, 8);
      }
      if (payload.calibration_source) {
        container.appendChild(el("h4", "复算使用的校准来源快照"));
        renderJsonBlock(container, "calibration_source JSON", payload.calibration_source);
      }
      renderLinks(container, payload.links);
      renderJsonBlock(container, "复算完整 JSON", payload);
      showStatus(payload.status === "matched" ? "复算一致" : "复算存在差异", payload.status === "matched" ? "ok" : "error");
    } catch (error) {
      container.appendChild(el("p", error.message, "error"));
      showStatus(error.message, "error");
    }
  }

  // ------------------------------------------------------------------ //
  // Wiring
  // ------------------------------------------------------------------ //

  function bind(id, handler) {
    var node = byId(id);
    if (node) {
      node.addEventListener("click", handler);
    }
  }

  function initialize() {
    bind("library-refresh", loadLibrary);
    bind("query-run", queryByRunId);
    bind("query-trace", queryTrace);
    bind("runs-refresh", refreshRuns);
    bind("sources-load", function () {
      loadMetricSources(byId("sources-run-id").value.trim());
    });
    bind("compare-run", loadComparability);
    bind("cal-list-refresh", refreshCalibrations);
    bind("cal-submit", submitCalibration);
    bind("prov-load", loadProvenance);
    bind("prov-recompute", runRecompute);
    var statusSelect = byId("query-status");
    if (statusSelect) {
      statusSelect.addEventListener("change", refreshRuns);
    }
    loadLibrary();
    refreshRuns();
    refreshCalibrations();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initialize);
  } else {
    initialize();
  }
})();
