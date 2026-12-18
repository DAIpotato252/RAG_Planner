/* RAG Planner — eight-step enterprise wizard (vanilla JS, schema-driven).
 *
 * The form metadata (steps, fields, controls, options, conditions, ranges and
 * presets) is embedded by the server page from app/web/forms.py and comes
 * from the Pydantic models' x-ui metadata. This file only renders controls
 * and talks to the JSON API under /api/v1/wizard.
 */
(function () {
  'use strict';

  var metaScript = document.getElementById('wizard-meta');
  var draftsScript = document.getElementById('wizard-drafts');
  var meta = metaScript ? JSON.parse(metaScript.textContent) : { steps: [], field_index: {}, group_labels: {}, envelope: {}, labels: {} };
  var initialDrafts = draftsScript ? JSON.parse(draftsScript.textContent || '[]') : [];

  var TIER_ORDER = ['economic', 'balanced', 'high_quality'];

  var state = {
    view: 'landing',
    draftId: document.body.dataset.draftId || '',
    draft: null,
    data: {},
    drafts: Array.isArray(initialDrafts) ? initialDrafts : [],
    step: 1,
    loadingDraft: false,
    bootError: null,
    dirty: false,
    saveStatus: 'idle',
    saving: false,
    savePending: false,
    saveTimer: null,
    saveError: null,
    conflict: null,
    message: null,
    stepValidation: {},
    finalValidation: null,
    stepStatus: {},
    result: null,
    resultError: null,
    report: null,
    reportLoading: false,
    reportError: null,
    reportTraceId: '',
    reportHistory: [],
    busy: false,
    landTitle: '',
    landError: null,
    creating: false,
    localErrors: {},
    modeOverrides: {},
    customDrafts: {},
    quantityModes: {},
    quantityDrafts: {},
    analysisDraftText: '',
    docProfile: {
      list: null,
      listLoading: false,
      listError: null,
      selectedId: '',
      detail: null,
      detailLoading: false,
      detailError: null,
      pendingText: '',
      pendingName: '',
      pendingSize: 0,
      importing: false,
      pendingError: null,
      uploadFiles: [],
      uploading: false,
      uploadError: null,
      uploadLabel: 'uploaded_documents',
      uploadRepresentativeness: 'temporary_sample',
      notice: null
    },
    pendingScrollTop: false
  };

  var saveChain = Promise.resolve();

  function emptyDocProfileState() {
    return {
      list: null,
      listLoading: false,
      listError: null,
      selectedId: '',
      detail: null,
      detailLoading: false,
      detailError: null,
      pendingText: '',
      pendingName: '',
      pendingSize: 0,
      importing: false,
      pendingError: null,
      uploadFiles: [],
      uploading: false,
      uploadError: null,
      uploadLabel: 'uploaded_documents',
      uploadRepresentativeness: 'temporary_sample',
      notice: null
    };
  }

  // --------------------------------------------------------------------
  // Small utilities
  // --------------------------------------------------------------------
  function deepClone(value) {
    return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  }

  function el(tag, attrs) {
    var node = document.createElement(tag);
    var children = Array.prototype.slice.call(arguments, 2);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var value = attrs[key];
        if (value === null || value === undefined || value === false) return;
        if (key === 'class') node.className = value;
        else if (key === 'text') node.textContent = value;
        else if (key === 'dataset') Object.assign(node.dataset, value);
        else if (key === 'style' && typeof value === 'object') Object.assign(node.style, value);
        else if (key.indexOf('on') === 0 && typeof value === 'function') node.addEventListener(key.slice(2), value);
        else if (key === 'checked' || key === 'disabled' || key === 'readOnly' || key === 'selected') node[key] = !!value;
        else if (key === 'value') node.value = value;
        else node.setAttribute(key, value);
      });
    }
    appendChildren(node, children);
    return node;
  }

  function appendChildren(node, children) {
    children.forEach(function (child) {
      if (child === null || child === undefined || child === false) return;
      if (Array.isArray(child)) { appendChildren(node, child); return; }
      node.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
    });
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function button(label, onClick, opts) {
    opts = opts || {};
    var cls = 'btn' + (opts.variant ? ' btn-' + opts.variant : '') + (opts.extra ? ' ' + opts.extra : '');
    var b = el('button', { type: 'button', class: cls, disabled: !!opts.disabled, title: opts.title || null }, label);
    if (onClick) b.addEventListener('click', onClick);
    return b;
  }

  function hasLocalErrors() {
    return Object.keys(state.localErrors).length > 0;
  }

  function clampStep(value) {
    var n = parseInt(value, 10);
    if (!Number.isFinite(n)) return 1;
    return Math.min(8, Math.max(1, n));
  }

  // --------------------------------------------------------------------
  // Unified API client
  // --------------------------------------------------------------------
  async function api(method, url, body, options) {
    var raw = !!(options && options.raw);
    var isForm = typeof FormData !== 'undefined' && body instanceof FormData;
    var init = { method: method, headers: { 'Accept': 'application/json' } };
    if (body !== undefined && method !== 'GET') {
      if (isForm) {
        init.body = body;
      } else {
        init.headers['Content-Type'] = 'application/json';
        init.body = raw && typeof body === 'string' ? body : JSON.stringify(body);
      }
    }
    var response;
    try {
      response = await fetch(url, init);
    } catch (err) {
      var netErr = new Error('网络请求失败：' + (err && err.message ? err.message : String(err)));
      netErr.code = 'network_error';
      netErr.status = 0;
      throw netErr;
    }
    var text = '';
    try { text = await response.text(); } catch (e) { text = ''; }
    var data = null;
    if (text) { try { data = JSON.parse(text); } catch (e) { data = null; } }
    if (!response.ok) {
      var envelope = data && typeof data === 'object' && data.error ? data.error : null;
      var err = new Error((envelope && envelope.message) || ('请求失败（HTTP ' + response.status + '）'));
      err.code = envelope && envelope.code ? envelope.code : 'http_' + response.status;
      err.details = envelope && envelope.details ? envelope.details : null;
      err.trace_id = (envelope && envelope.trace_id) || response.headers.get('X-Request-ID') || null;
      err.status = response.status;
      throw err;
    }
    return data;
  }

  function extractDetailErrors(err) {
    if (err && err.details && Array.isArray(err.details.errors)) return err.details.errors;
    return [];
  }

  // --------------------------------------------------------------------
  // Path helpers
  // --------------------------------------------------------------------
  function getValueByPath(data, path, indices) {
    var segs = String(path).split('.');
    var cur = data;
    var idxPos = 0;
    for (var i = 0; i < segs.length; i++) {
      var seg = segs[i];
      if (!seg) continue;
      if (cur === null || cur === undefined || typeof cur !== 'object') return undefined;
      if (seg.length > 2 && seg.slice(-2) === '[]') {
        var key = seg.slice(0, -2);
        cur = cur[key];
        if (!Array.isArray(cur)) return undefined;
        if (idxPos >= indices.length) return undefined;
        cur = cur[indices[idxPos]];
        idxPos += 1;
        if (cur === null || cur === undefined) return undefined;
      } else {
        if (Array.isArray(cur)) return undefined;
        cur = cur[seg];
        if (cur === null || cur === undefined) return undefined;
      }
    }
    return cur;
  }

  function setValueByPath(data, path, indices, value) {
    var segs = String(path).split('.').filter(function (s) { return s.length > 0; });
    var cur = data;
    var idxPos = 0;
    for (var i = 0; i < segs.length; i++) {
      var seg = segs[i];
      var last = i === segs.length - 1;
      var isList = seg.length > 2 && seg.slice(-2) === '[]';
      var key = isList ? seg.slice(0, -2) : seg;
      if (last && !isList) {
        if (!cur || typeof cur !== 'object' || Array.isArray(cur)) return;
        if (value === undefined) { delete cur[key]; }
        else { cur[key] = value; }
        return;
      }
      if (isList) {
        var index = indices[idxPos];
        idxPos += 1;
        if (index === undefined) return;
        if (!cur || typeof cur !== 'object' || Array.isArray(cur)) return;
        if (!Array.isArray(cur[key])) {
          if (value === undefined) return;
          cur[key] = [];
        }
        var arr = cur[key];
        if (last) {
          if (value === undefined) arr.splice(index, 1);
          else arr[index] = value;
          return;
        }
        if (arr[index] === undefined || arr[index] === null || typeof arr[index] !== 'object' || Array.isArray(arr[index])) {
          if (value === undefined) return;
          arr[index] = {};
        }
        cur = arr[index];
      } else {
        if (!cur || typeof cur !== 'object' || Array.isArray(cur)) return;
        if (cur[key] === undefined || cur[key] === null || typeof cur[key] !== 'object' || Array.isArray(cur[key])) {
          if (value === undefined) return;
          cur[key] = {};
        }
        cur = cur[key];
      }
    }
  }

  function displayPath(path, indices) {
    var pos = 0;
    return String(path).replace(/\[\]/g, function () {
      if (pos < indices.length) {
        var value = indices[pos];
        pos += 1;
        return '[' + value + ']';
      }
      return '[]';
    });
  }

  function fieldLabel(path) {
    if (!path) return '';
    var index = meta.field_index || {};
    if (index[path]) return index[path];
    var bracketless = String(path).replace(/\[\d+\]/g, '[]');
    if (index[bracketless]) return index[bracketless] + '（' + path + '）';
    if (bracketless.length > 2 && bracketless.slice(-2) === '[]') {
      var base = bracketless.slice(0, -2);
      if (base && base.indexOf('.') > 0) {
        var dot = base.lastIndexOf('.');
        var container = base.slice(0, dot) + '[]';
        if (index[container]) return index[container] + '（' + path + '）';
      }
    }
    return path;
  }

  // --------------------------------------------------------------------
  // Conditions / visibility / pruning
  // --------------------------------------------------------------------
  function conditionSatisfied(cond, indices) {
    if (!cond) return true;
    var actual = getValueByPath(state.data, cond.path, indices || []);
    if (Object.prototype.hasOwnProperty.call(cond, 'equals')) return actual === cond.equals;
    if (Object.prototype.hasOwnProperty.call(cond, 'in')) return Array.isArray(cond.in) && cond.in.some(function (v) { return v === actual; });
    if (Object.prototype.hasOwnProperty.call(cond, 'contains')) return Array.isArray(actual) && actual.some(function (v) { return v === cond.contains; });
    if (Object.prototype.hasOwnProperty.call(cond, 'contains_any')) {
      if (!Array.isArray(actual) || !Array.isArray(cond.contains_any)) return false;
      return cond.contains_any.some(function (v) { return actual.indexOf(v) >= 0; });
    }
    if (Object.prototype.hasOwnProperty.call(cond, 'not_equals')) return actual !== cond.not_equals;
    return true;
  }

  function fieldRequired(f, indices) {
    if (f.required) return true;
    if (f.required_when && conditionSatisfied(f.required_when, indices)) return true;
    return false;
  }

  function cleanupEmpty(node) {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      node.forEach(function (item) { if (item && typeof item === 'object') cleanupEmpty(item); });
      return;
    }
    Object.keys(node).forEach(function (key) {
      var value = node[key];
      if (value && typeof value === 'object') {
        cleanupEmpty(value);
        if (!Array.isArray(value) && Object.keys(value).length === 0) delete node[key];
      }
    });
  }

  function pruneFields(fields, indices) {
    (fields || []).forEach(function (f) {
      if (f.system_managed) return;
      if (!conditionSatisfied(f.show_when, indices)) {
        setValueByPath(state.data, f.path, indices, undefined);
        return;
      }
      if (f.kind === 'model_list' && f.fields) {
        var arr = getValueByPath(state.data, f.path, indices);
        if (Array.isArray(arr)) {
          for (var j = 0; j < arr.length; j++) pruneFields(f.fields, indices.concat([j]));
          arr.forEach(function (item) { if (item && typeof item === 'object') cleanupEmpty(item); });
        }
      } else if ((f.kind === 'model' || f.kind === 'quantity') && f.fields) {
        pruneFields(f.fields, indices);
      }
    });
  }

  function pruneHidden() {
    (meta.steps || []).forEach(function (stepDef) {
      if (!stepDef.group) return;
      if (!state.data[stepDef.group] || typeof state.data[stepDef.group] !== 'object') return;
      pruneFields(stepDef.fields, []);
    });
    cleanupEmpty(state.data);
  }

  // --------------------------------------------------------------------
  // Defaults / normalisation before save
  // --------------------------------------------------------------------
  function ensureStepDefaults() {
    if (state.step !== 6) return false;
    var bp = state.data.budget_preferences;
    if (!bp || typeof bp !== 'object' || Array.isArray(bp)) {
      state.data.budget_preferences = { currency: 'CNY' };
      return true;
    }
    if (!bp.currency) { bp.currency = 'CNY'; return true; }
    return false;
  }

  function currencySpecFromPreferences() {
    var bp = state.data.budget_preferences;
    if (!bp || typeof bp !== 'object') return null;
    var code = bp.currency;
    if (code === 'OTHER') {
      var other = String(bp.currency_other || '').trim();
      if (!other || other.length > 20) return null;
      return { code: 'OTHER', other_text: other };
    }
    if (code === 'CNY' || code === 'USD') return { code: code };
    return null;
  }

  function syncBudgetCurrency() {
    var bp = state.data.budget_preferences;
    if (!bp || typeof bp !== 'object') return false;
    if (!bp.currency) return false;
    var spec = currencySpecFromPreferences();
    var changed = false;
    ['one_time_budget', 'monthly_budget'].forEach(function (key) {
      var range = bp[key];
      if (!range || typeof range !== 'object' || Array.isArray(range)) return;
      if (spec) {
        var same = range.currency && range.currency.code === spec.code && (range.currency.other_text || null) === (spec.other_text || null);
        if (!same) { range.currency = Object.assign({}, spec); changed = true; }
      } else if (range.currency) {
        delete range.currency;
        changed = true;
      }
    });
    return changed;
  }

  function attachCurrency(f, range) {
    if (!f.currency_required) return range;
    var spec = currencySpecFromPreferences();
    if (spec) range.currency = spec;
    else delete range.currency;
    return range;
  }

  function normalizePeakWindow() {
    var wl = state.data.workload;
    if (!wl || typeof wl !== 'object') return;
    var peak = wl.peak_hours;
    if (!peak || typeof peak !== 'object' || Array.isArray(peak)) return;
    var allowed = [1, 2, 4, 8];
    if (peak.duration_hours !== undefined && peak.duration_hours !== null && allowed.indexOf(peak.duration_hours) < 0) {
      delete peak.duration_hours;
    }
  }

  function normalizeBeforeSave() {
    pruneHidden();
    ensureStepDefaults();
    syncBudgetCurrency();
    normalizePeakWindow();
  }

  // --------------------------------------------------------------------
  // Time helpers
  // --------------------------------------------------------------------
  function toMinutes(value) {
    if (typeof value !== 'string') return null;
    var m = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(value);
    if (!m) return null;
    return parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
  }

  function fromMinutes(total) {
    var v = ((total % 1440) + 1440) % 1440;
    var h = Math.floor(v / 60);
    var m = v % 60;
    return (h < 10 ? '0' : '') + h + ':' + (m < 10 ? '0' : '') + m;
  }

  function syncPeakWindow(changedPath) {
    if (!changedPath || changedPath.indexOf('workload.peak_hours') !== 0) return;
    var wl = state.data.workload;
    if (!wl || typeof wl !== 'object') return;
    var peak = wl.peak_hours;
    if (!peak || typeof peak !== 'object' || Array.isArray(peak)) return;
    var start = typeof peak.start === 'string' ? peak.start : null;
    var end = typeof peak.end === 'string' ? peak.end : null;
    var allowed = [1, 2, 4, 8];
    var dur = allowed.indexOf(peak.duration_hours) >= 0 ? peak.duration_hours : null;
    if (peak.duration_hours !== undefined && peak.duration_hours !== null && dur === null) delete peak.duration_hours;
    var startMin = toMinutes(start);
    var endMin = toMinutes(end);
    if (changedPath.slice(-15) === '.duration_hours') {
      if (dur !== null && startMin !== null) peak.end = fromMinutes(startMin + dur * 60);
    } else if (changedPath.slice(-6) === '.start') {
      if (dur !== null && startMin !== null) {
        peak.end = fromMinutes(startMin + dur * 60);
      } else if (startMin !== null && endMin !== null) {
        var diff = ((endMin - startMin) % 1440 + 1440) % 1440;
        if (allowed.indexOf(diff / 60) >= 0) peak.duration_hours = diff / 60;
        else if (peak.duration_hours !== undefined) delete peak.duration_hours;
      }
    } else if (changedPath.slice(-4) === '.end') {
      if (startMin !== null && endMin !== null) {
        var diff2 = ((endMin - startMin) % 1440 + 1440) % 1440;
        if (allowed.indexOf(diff2 / 60) >= 0) peak.duration_hours = diff2 / 60;
        else if (peak.duration_hours !== undefined) delete peak.duration_hours;
      }
    }
  }

  // --------------------------------------------------------------------
  // Save lifecycle
  // --------------------------------------------------------------------
  function saveStatusText() {
    if (hasLocalErrors()) return '有输入待修正（未保存）';
    switch (state.saveStatus) {
      case 'dirty': return '有未保存的修改';
      case 'saving': return '保存中…';
      case 'saved': return '已保存';
      case 'error': return '保存失败';
      default: return state.dirty ? '有未保存的修改' : '';
    }
  }

  function submissionStatusInfo() {
    var draft = state.draft;
    if (!draft) return { text: '', cls: 'badge-muted' };
    var sub = draft.submission;
    var stale = state.dirty || (sub && sub.stale) || (state.result && state.result.stale);
    if (draft.status === 'submitted' && sub && !stale) return { text: '已提交 · 当前结果有效', cls: 'badge-ok' };
    if (sub) return { text: '草稿已修改 · 旧结果已过期', cls: 'badge-warn' };
    return { text: '草稿编辑中', cls: 'badge-muted' };
  }

  function updateSaveBadge() {
    var node = document.getElementById('save-status');
    if (node) {
      node.textContent = saveStatusText();
      node.className = 'save-state state-' + state.saveStatus + (hasLocalErrors() ? ' state-local' : '');
    }
    var errNode = document.getElementById('save-error');
    if (errNode) {
      if (state.saveStatus === 'error' && state.saveError) {
        errNode.textContent = '保存失败：' + (state.saveError.message || state.saveError.code || '未知错误');
        errNode.classList.remove('is-hidden');
      } else {
        errNode.textContent = '';
        errNode.classList.add('is-hidden');
      }
    }
    var badge = document.getElementById('draft-status-badge');
    if (badge) {
      var info = submissionStatusInfo();
      badge.textContent = info.text;
      badge.className = 'badge ' + info.cls;
    }
    var rev = document.getElementById('draft-revision-label');
    if (rev && state.draft) rev.textContent = '第 ' + state.draft.revision + ' 版';
  }

  function scheduleSave() {
    if (!state.draft) return;
    state.dirty = true;
    state.saveStatus = 'dirty';
    updateSaveBadge();
    if (state.saveTimer) clearTimeout(state.saveTimer);
    if (hasLocalErrors()) { state.saveTimer = null; return; }
    state.saveTimer = setTimeout(function () { state.saveTimer = null; saveDraft(); }, 700);
  }

  function saveDraft() {
    if (state.saveTimer) { clearTimeout(state.saveTimer); state.saveTimer = null; }
    state.savePending = true;
    saveChain = saveChain.then(async function () {
      if (!state.savePending) return;
      state.savePending = false;
      await performSave();
    }).catch(function () { /* errors are handled in performSave */ });
    return saveChain;
  }

  async function performSave() {
    if (!state.draft || !state.draftId) return;
    if (hasLocalErrors()) { state.saveStatus = 'dirty'; updateSaveBadge(); return; }
    normalizeBeforeSave();
    var sent = JSON.stringify(state.data);
    state.saving = true;
    state.saveStatus = 'saving';
    updateSaveBadge();
    var body = {
      draft_data: state.data,
      current_step: state.step,
      expected_revision: state.draft.revision
    };
    try {
      var res = await api('PUT', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId), body);
      state.conflict = null;
      state.saveError = null;
      var unchanged = JSON.stringify(state.data) === sent;
      state.draft = res;
      if (state.result && res.submission && res.submission.stale) {
        state.result = Object.assign({}, state.result, {
          state: 'stale',
          stale: true,
          stale_reason: res.submission.stale_reason || state.result.stale_reason
        });
      }
      if (unchanged) {
        state.dirty = false;
        state.saveStatus = 'saved';
      } else {
        state.saveStatus = 'dirty';
      }
    } catch (err) {
      state.saveStatus = 'error';
      state.saveError = err;
      if (err && err.code === 'wizard_revision_conflict') state.conflict = err;
    } finally {
      state.saving = false;
      updateSaveBadge();
    }
    if (state.conflict) render();
    else if (state.saveStatus === 'dirty' && !state.savePending && !state.saveTimer && !hasLocalErrors()) {
      state.saveTimer = setTimeout(function () { state.saveTimer = null; saveDraft(); }, 400);
    }
  }

  function flushSave() {
    if (state.saveTimer) { clearTimeout(state.saveTimer); state.saveTimer = null; }
    if (hasLocalErrors()) return Promise.resolve();
    if (state.dirty || state.saveStatus === 'error' || state.savePending || state.saving) {
      return saveDraft();
    }
    return saveChain;
  }

  function afterEdit(opts) {
    opts = opts || {};
    state.dirty = true;
    state.saveStatus = 'dirty';
    if (!opts.envelope) {
      delete state.stepValidation[state.step];
      state.finalValidation = null;
      state.stepStatus[state.step] = 'unchecked';
    }
    pruneHidden();
    if (opts.changedPath) syncPeakWindow(opts.changedPath);
    syncBudgetCurrency();
    scheduleSave();
    if (opts.rerender) {
      render();
    } else {
      updateSaveBadge();
    }
  }

  // --------------------------------------------------------------------
  // Validation helpers
  // --------------------------------------------------------------------
  function currentIssueContext(step) {
    var result = null;
    if (state.finalValidation && Array.isArray(state.finalValidation.step_results)) {
      result = state.finalValidation.step_results.find(function (s) { return s.step === step; }) || null;
    }
    if (!result) result = state.stepValidation[step] || null;
    var missing = new Set((result && result.missing_fields) || []);
    var errors = new Map();
    ((result && result.errors) || []).forEach(function (e) {
      if (!e || !e.field) return;
      if (!errors.has(e.field)) errors.set(e.field, []);
      var msg = e.message || e.type || '格式错误';
      if (errors.get(e.field).indexOf(msg) < 0) errors.get(e.field).push(msg);
    });
    return { result: result, missing: missing, errors: errors };
  }

  async function refreshFinalValidation() {
    if (!state.draftId) return;
    try {
      var res = await api('POST', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId) + '/validate', {});
      state.finalValidation = res;
      (res.step_results || []).forEach(function (sr) { state.stepStatus[sr.step] = sr.status; });
    } catch (err) {
      state.message = { type: 'error', text: '整体校验失败：' + (err.message || err.code || '未知错误'), error: err };
    }
  }

  async function validateCurrentStep() {
    if (!state.draft || state.busy) return;
    if (hasLocalErrors()) {
      state.message = { type: 'error', text: '有输入未通过本地校验，请先修正后再校验。' };
      render();
      return;
    }
    await flushSave();
    if (state.saveStatus === 'error' || state.conflict) { render(); return; }
    try {
      var res = await api('POST', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId) + '/validate/step/' + state.step, {});
      state.stepValidation[state.step] = res;
      state.stepStatus[state.step] = res.status;
      state.message = null;
    } catch (err) {
      state.message = { type: 'error', text: '校验失败：' + (err.message || err.code || '未知错误'), error: err };
    }
    render();
  }

  async function reloadDraftFromServer() {
    if (!state.draftId) return;
    if (state.saveTimer) { clearTimeout(state.saveTimer); state.saveTimer = null; }
    state.savePending = false;
    try {
      var fresh = await api('GET', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId));
      state.conflict = null;
      state.localErrors = {};
      state.modeOverrides = {};
      state.customDrafts = {};
      state.quantityModes = {};
      state.quantityDrafts = {};
      state.stepValidation = {};
      state.finalValidation = null;
      state.result = null;
      state.report = null;
      state.reportLoading = false;
      state.reportError = null;
      state.reportTraceId = '';
      state.docProfile = emptyDocProfileState();
      state.draft = fresh;
      state.data = fresh.draft_data && typeof fresh.draft_data === 'object' ? fresh.draft_data : {};
      state.stepStatus = {};
      (fresh.steps || []).forEach(function (s) { state.stepStatus[s.step] = s.status; });
      state.dirty = false;
      state.saveStatus = 'idle';
      state.saveError = null;
      state.message = { type: 'success', text: '已重新加载服务器上的最新草稿。' };
      await saveChain;
      if (state.step === 8) {
        await refreshFinalValidation();
        await loadExistingResult();
      }
      render();
    } catch (err) {
      state.message = { type: 'error', text: '重新加载草稿失败：' + (err.message || err.code || '未知错误'), error: err };
      render();
    }
  }

  async function loadExistingResult() {
    if (!state.draft) return;
    var sub = state.draft.submission;
    if (!sub || !sub.snapshot_trace_id) return;
    if (state.result) return;
    try {
      var id = encodeURIComponent(state.draftId);
      var q = '?snapshot_trace_id=' + encodeURIComponent(sub.snapshot_trace_id);
      var res = await api('GET', '/api/v1/wizard/drafts/' + id + '/recommendation' + q);
      if (!res.snapshot || !res.workload_profile) {
        try {
          var snap = await api('GET', '/api/v1/wizard/drafts/' + id + '/snapshot' + q);
          res.snapshot = res.snapshot || snap.snapshot;
          if (!res.workload_profile) res.workload_profile = snap.workload_profile;
          if (!res.recommendation) res.recommendation = snap.recommendation;
        } catch (e) { /* keep the recommendation payload as-is */ }
      }
      state.result = res;
      state.resultError = null;
    } catch (err) {
      if (err && err.code === 'wizard_recommendation_not_found') return;
      state.resultError = err;
    }
  }

  // --------------------------------------------------------------------
  // Stage 6 report loading (deterministic report + freshness + exports)
  // --------------------------------------------------------------------
  function rememberReportHistory(view) {
    if (!view || !view.report_id) return;
    state.reportHistory = (state.reportHistory || []).filter(function (item) {
      return item && item.report_id !== view.report_id;
    });
    state.reportHistory.unshift(view);
    if (state.reportHistory.length > 5) state.reportHistory = state.reportHistory.slice(0, 5);
  }

  function ensureReportLoaded() {
    if (!state.result) return;
    var traceId = state.result.snapshot_trace_id;
    if (!traceId) return;
    if (state.reportTraceId === traceId) {
      if (state.report || state.reportLoading || state.reportError) return;
    } else {
      if (state.report) rememberReportHistory(state.report);
      state.report = null;
      state.reportError = null;
    }
    state.reportTraceId = traceId;
    state.reportLoading = true;
    state.reportError = null;
    loadStage6Report(traceId);
  }

  async function loadStage6Report(traceId) {
    try {
      var view = await api('POST', '/api/v1/reports', { trace_id: traceId });
      if (!view || !view.report || !view.report_id) {
        var invalid = new Error('报告响应缺少报告内容或报告标识。');
        invalid.code = 'report_payload_invalid';
        throw invalid;
      }
      if (state.reportTraceId !== traceId) return;
      state.report = view;
      state.reportError = null;
    } catch (err) {
      if (state.reportTraceId !== traceId) return;
      state.reportError = err;
    } finally {
      if (state.reportTraceId === traceId) {
        state.reportLoading = false;
        if (state.step === 8) render();
      }
    }
  }

  function retryStage6Report() {
    if (!state.result || !state.result.snapshot_trace_id) return;
    state.reportTraceId = '';
    state.report = null;
    state.reportError = null;
    state.reportLoading = false;
    render();
  }

  function isCurrentSubmission() {
    var draft = state.draft;
    return !!(draft && draft.status === 'submitted' && draft.submission && draft.submission.stale === false && !state.dirty);
  }

  async function submitDraft() {
    if (state.busy || !state.draft) return;
    if (hasLocalErrors()) {
      state.message = { type: 'error', text: '有输入未通过本地校验，请先修正后再提交。' };
      render();
      return;
    }
    state.busy = true;
    state.message = null;
    render();
    try {
      await flushSave();
      if (state.saveStatus === 'error' || state.conflict) { return; }
      await refreshFinalValidation();
      if (!state.finalValidation || !state.finalValidation.can_submit) {
        state.message = { type: 'info', text: '当前还不满足提交条件，请先处理校验结果中的问题。' };
        return;
      }
      var res = await api('POST', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId) + '/submit', {
        expected_revision: state.draft.revision
      });
      state.result = res;
      state.resultError = null;
      state.dirty = false;
      state.saveStatus = 'saved';
      state.message = { type: 'success', text: '输入快照已固定，方案已生成。' };
      try {
        var fresh = await api('GET', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId));
        state.draft = fresh;
      } catch (e) { /* keep response-derived state */ }
      await refreshFinalValidation();
    } catch (err) {
      state.message = { type: 'error', text: describeSubmitError(err), error: err };
      if (err && err.code === 'wizard_draft_blocked') {
        saveConflictAssessment(err);
        try { await refreshFinalValidation(); } catch (e) { /* shown in message */ }
      } else if (err && err.code === 'wizard_draft_incomplete') {
        try { await refreshFinalValidation(); } catch (e) { /* shown in message */ }
      } else if (err && err.code === 'wizard_already_submitted') {
        try {
          var fresh2 = await api('GET', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId));
          state.draft = fresh2;
          await loadExistingResult();
        } catch (e) { /* shown in message */ }
      }
    } finally {
      state.busy = false;
      state.pendingScrollTop = false;
      render();
    }
  }

  function saveConflictAssessment(err) {
    /* Reserved for displaying blocked assessment directly; the final
     * validation refresh already carries assessment.hard_conflicts. */
    if (!err || !err.details) return;
  }

  function describeSubmitError(err) {
    var code = err && err.code;
    if (code === 'wizard_draft_blocked') return '存在硬冲突，草稿被阻塞，未生成快照与推荐。请先处理下方列出的硬冲突。';
    if (code === 'wizard_draft_incomplete') return '草稿信息不完整，请补全所有必填项后再提交。';
    if (code === 'wizard_already_submitted') return '当前版本已提交且未修改，无需重复提交。';
    if (code === 'wizard_revision_conflict') return '草稿版本冲突，请重新加载草稿后再试。';
    return '提交失败：' + (err && (err.message || err.code) || '未知错误');
  }

  // --------------------------------------------------------------------
  // Error / message rendering
  // --------------------------------------------------------------------
  function textOf(value) {
    if (value === null || value === undefined) return '';
    if (typeof value === 'string') return value;
    if (typeof value === 'number' || typeof value === 'boolean') return String(value);
    if (typeof value === 'object') {
      if (typeof value.message === 'string') return value.message;
      if (typeof value.summary === 'string') return value.summary;
      if (typeof value.description === 'string') return value.description;
      try { return JSON.stringify(value); } catch (e) { return String(value); }
    }
    return String(value);
  }

  function issueNode(issue) {
    var li = el('li', { class: 'issue-item' });
    if (typeof issue === 'string') { li.textContent = issue; return li; }
    li.appendChild(el('div', { class: 'issue-text' }, textOf(issue)));
    var paths = Array.isArray(issue.field_paths) ? issue.field_paths : (issue.field ? [issue.field] : []);
    if (paths.length) li.appendChild(el('div', { class: 'issue-meta' }, '相关字段：' + paths.map(fieldLabel).join('、')));
    if (issue.suggestion) li.appendChild(el('div', { class: 'issue-meta' }, '建议：' + issue.suggestion));
    if (issue.severity && issue.severity !== 'None') {
      var sevLabel = (meta.labels.severity || {})[issue.severity] || issue.severity;
      li.appendChild(el('div', { class: 'issue-meta' }, '严重程度：' + sevLabel));
    }
    if (issue.code && !issue.message) li.appendChild(el('div', { class: 'issue-meta' }, '代码：' + issue.code));
    return li;
  }

  function buildIssueListNodes(issues) {
    var ul = el('ul', { class: 'issue-list' });
    (issues || []).forEach(function (issue) { ul.appendChild(issueNode(issue)); });
    return ul;
  }

  function buildIssueList(title, issues, cls) {
    var box = el('div', { class: 'issue-box ' + (cls || 'issue-info') });
    if (title) box.appendChild(el('div', { class: 'issue-title' }, title));
    box.appendChild(buildIssueListNodes(issues));
    return box;
  }

  function buildBulletList(title, items) {
    if (!items || !items.length) return null;
    var box = el('div', { class: 'bullet-block' });
    if (title) box.appendChild(el('div', { class: 'bullet-title' }, title));
    var ul = el('ul', { class: 'bullet-list' });
    items.forEach(function (item) { ul.appendChild(el('li', {}, textOf(item))); });
    box.appendChild(ul);
    return box;
  }

  function buildKvTable(rows) {
    var table = el('table', { class: 'kv-table' });
    var tbody = el('tbody', {});
    rows.forEach(function (row) {
      if (!row) return;
      var tr = el('tr', {});
      tr.appendChild(el('th', {}, row[0]));
      tr.appendChild(el('td', {}, row[1] === null || row[1] === undefined || row[1] === '' ? '—' : String(row[1])));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    return table;
  }

  function buildErrorBox(err) {
    if (!err) return null;
    var box = el('div', { class: 'error-box', role: 'alert' });
    box.appendChild(el('div', { class: 'error-title' }, '操作未完成'));
    box.appendChild(el('div', { class: 'error-message' }, (err.code ? '[' + err.code + '] ' : '') + (err.message || '请求失败')));
    if (err.trace_id) box.appendChild(el('div', { class: 'error-meta' }, 'trace_id：' + err.trace_id));
    var errs = extractDetailErrors(err);
    if (errs.length) {
      var ul = el('ul', { class: 'error-list' });
      errs.slice(0, 40).forEach(function (e) {
        ul.appendChild(el('li', {}, (e.field ? fieldLabel(e.field) + '：' : '') + (e.message || e.type || '')));
      });
      box.appendChild(ul);
      if (errs.length > 40) box.appendChild(el('div', { class: 'small' }, '…共 ' + errs.length + ' 条错误'));
    }
    var assessment = err.details && err.details.assessment;
    if (assessment && Array.isArray(assessment.hard_conflicts) && assessment.hard_conflicts.length) {
      box.appendChild(el('div', { class: 'error-subtitle' }, '硬冲突'));
      box.appendChild(buildIssueListNodes(assessment.hard_conflicts));
    }
    return box;
  }

  function buildMessageBanner() {
    var msg = state.message;
    if (!msg) return null;
    var cls = msg.type === 'success' ? 'banner-ok' : msg.type === 'error' ? 'banner-error' : 'banner-info';
    var banner = el('div', { class: 'banner ' + cls });
    var row = el('div', { class: 'banner-row' });
    row.appendChild(el('div', {}, msg.text));
    row.appendChild(button('关闭', function () { state.message = null; render(); }, { variant: 'ghost', extra: 'btn-small' }));
    banner.appendChild(row);
    if (msg.error) {
      var box = buildErrorBox(msg.error);
      if (box) banner.appendChild(box);
    }
    return banner;
  }

  // --------------------------------------------------------------------
  // Field rendering
  // --------------------------------------------------------------------
  function fieldHeader(f, required) {
    var head = el('div', { class: 'field-head' });
    head.appendChild(el('span', { class: 'field-label' }, f.label || f.key));
    if (required) head.appendChild(el('span', { class: 'req' }, '必填'));
    if (f.unit_label) head.appendChild(el('span', { class: 'unit-tag' }, '单位：' + f.unit_label));
    return head;
  }

  function validateTextValue(f, raw) {
    var unparsed = String(raw === null || raw === undefined ? '' : raw);
    var value = unparsed.trim();
    if (value === '') return { empty: true };
    if (f.max_length !== null && f.max_length !== undefined && unparsed.length > f.max_length) {
      return { error: '不能超过 ' + f.max_length + ' 个字符' };
    }
    if (f.min_length !== null && f.min_length !== undefined && value.length < f.min_length) {
      return { error: '不能少于 ' + f.min_length + ' 个字符' };
    }
    if (f.pattern) {
      try {
        if (!new RegExp(f.pattern).test(value)) return { error: '输入格式不符合要求' };
      } catch (e) { /* ignore malformed pattern */ }
    }
    return { value: value };
  }

  function parseNumericInput(f, raw) {
    var s = String(raw === null || raw === undefined ? '' : raw).trim();
    if (s === '') return { empty: true };
    var n = Number(s);
    if (!Number.isFinite(n)) return { error: '请输入有效的数字' };
    var allowed = f.allowed_range || {};
    var integer = f.integer !== null && f.integer !== undefined ? !!f.integer : !!allowed.integer;
    var min = f.min_value !== null && f.min_value !== undefined ? f.min_value : (allowed.min !== null && allowed.min !== undefined ? allowed.min : null);
    var max = f.max_value !== null && f.max_value !== undefined ? f.max_value : (allowed.max !== null && allowed.max !== undefined ? allowed.max : null);
    if (integer && !Number.isInteger(n)) return { error: '请输入整数' };
    if (min !== null) {
      if (f.min_exclusive ? n <= min : n < min) return { error: '不能小于 ' + min + (f.min_exclusive ? '（不含）' : '') };
    }
    if (max !== null) {
      if (f.max_exclusive ? n >= max : n > max) return { error: '不能大于 ' + max + (f.max_exclusive ? '（不含）' : '') };
    }
    if (allowed.allow_zero === false && n === 0) return { error: '必须大于 0' };
    return { value: n };
  }

  function parseBound(raw) {
    var s = String(raw === null || raw === undefined ? '' : raw).trim();
    if (s === '') return { empty: true };
    var n = Number(s);
    if (!Number.isFinite(n)) return { error: '请输入有效数字' };
    return { value: n };
  }

  function buildCustomRange(f, draft) {
    var pl = parseBound(draft.lower);
    var pu = parseBound(draft.upper);
    if (pl.error || pu.error) return { error: pl.error || pu.error };
    var lower = pl.empty ? null : pl.value;
    var upper = pu.empty ? null : pu.value;
    if (lower === null && upper === null) return { empty: true };
    var allowed = f.allowed_range || {};
    var integer = allowed.integer !== null && allowed.integer !== undefined ? !!allowed.integer : !!f.integer;
    var min = allowed.min !== null && allowed.min !== undefined ? allowed.min : null;
    var max = allowed.max !== null && allowed.max !== undefined ? allowed.max : null;
    var allowZero = allowed.allow_zero !== false;
    var errors = [];
    if (min !== null && lower !== null && lower < min) errors.push('下限不能小于 ' + min);
    if (max !== null && upper !== null && upper > max) errors.push('上限不能大于 ' + max);
    if (integer && ((lower !== null && !Number.isInteger(lower)) || (upper !== null && !Number.isInteger(upper)))) errors.push('请输入整数');
    if ((lower !== null && lower < 0) || (upper !== null && upper < 0)) errors.push('数值不能为负数');
    if (!allowZero && upper === 0) errors.push('上限必须大于 0');
    if (lower !== null && upper !== null && lower > upper) errors.push('下限不能大于上限');
    if (errors.length) return { error: errors[0] };
    var lowerInc = lower !== null ? draft.lower_inclusive !== false : false;
    var upperInc = upper !== null ? draft.upper_inclusive !== false : false;
    if (lower === 0 && !allowZero) lowerInc = false;
    if (lower !== null && upper !== null && lower === upper && !(lowerInc && upperInc)) return { error: '下限与上限不能相等（区间需有意义）' };
    var range = {
      value_status: 'known',
      preset: null,
      lower: lower,
      upper: upper,
      lower_inclusive: lowerInc,
      upper_inclusive: upperInc,
      unit: f.unit
    };
    attachCurrency(f, range);
    return { range: range };
  }

  function rangeDisplayMode(fullPath, current) {
    if (Object.prototype.hasOwnProperty.call(state.modeOverrides, fullPath)) return state.modeOverrides[fullPath];
    if (!current || typeof current !== 'object') return '';
    if (current.value_status === 'unknown') return 'unknown';
    if (current.preset) return 'preset:' + current.preset;
    return 'custom';
  }

  function ensureCustomDraft(fullPath, current) {
    if (state.customDrafts[fullPath]) return state.customDrafts[fullPath];
    var seed = { lower: '', upper: '', lower_inclusive: true, upper_inclusive: true };
    if (current && current.value_status === 'known' && !current.preset) {
      seed.lower = current.lower !== null && current.lower !== undefined ? String(current.lower) : '';
      seed.upper = current.upper !== null && current.upper !== undefined ? String(current.upper) : '';
      seed.lower_inclusive = current.lower_inclusive !== false;
      seed.upper_inclusive = current.upper_inclusive !== false;
    }
    state.customDrafts[fullPath] = seed;
    return seed;
  }

  function buildRangeControl(f, indices, fullPath, refresh) {
    var current = getValueByPath(state.data, f.path, indices);
    var presets = f.presets || [];
    var mode = rangeDisplayMode(fullPath, current);
    if (mode.indexOf('preset:') === 0 && !presets.some(function (p) { return 'preset:' + p.id === mode; })) mode = 'custom';
    var box = el('div', { class: 'range-widget' });
    var sel = el('select', { class: 'input input-narrow' });
    sel.appendChild(el('option', { value: '' }, '未填写'));
    presets.forEach(function (p) { sel.appendChild(el('option', { value: 'preset:' + p.id }, p.label)); });
    sel.appendChild(el('option', { value: 'custom' }, presets.length ? '自定义范围' : '填写范围'));
    if (f.unknown_handling === 'value_status') sel.appendChild(el('option', { value: 'unknown' }, '不确定 / 暂不清楚'));
    sel.value = mode;
    box.appendChild(sel);

    if (mode === 'custom') {
      var draft = ensureCustomDraft(fullPath, current);
      var lowerInput = el('input', { type: 'number', class: 'input input-num', value: draft.lower, step: 'any', inputmode: 'decimal', placeholder: '下限' });
      var upperInput = el('input', { type: 'number', class: 'input input-num', value: draft.upper, step: 'any', inputmode: 'decimal', placeholder: '上限' });
      var onInput = function () {
        var d = state.customDrafts[fullPath];
        d.lower = lowerInput.value;
        d.upper = upperInput.value;
        var built = buildCustomRange(f, d);
        if (built.error) {
          state.localErrors[fullPath] = built.error;
          setValueByPath(state.data, f.path, indices, undefined);
          state.modeOverrides[fullPath] = 'custom';
          refresh();
          state.dirty = true;
          state.saveStatus = 'dirty';
          updateSaveBadge();
          return;
        }
        delete state.localErrors[fullPath];
        if (built.empty) {
          setValueByPath(state.data, f.path, indices, undefined);
          state.modeOverrides[fullPath] = 'custom';
          refresh();
          afterEdit({ changedPath: fullPath });
          return;
        }
        setValueByPath(state.data, f.path, indices, built.range);
        delete state.modeOverrides[fullPath];
        refresh();
        afterEdit({ changedPath: fullPath });
      };
      lowerInput.addEventListener('input', onInput);
      upperInput.addEventListener('input', onInput);
      var customRow = el('div', { class: 'range-custom' },
        el('label', { class: 'range-bound' }, el('span', {}, '下限'), lowerInput),
        el('label', { class: 'range-bound' }, el('span', {}, '上限'), upperInput),
        el('span', { class: 'range-unit' }, f.unit_label || '')
      );
      box.appendChild(customRow);
    }

    sel.addEventListener('change', function () {
      var v = sel.value;
      if (!v) {
        setValueByPath(state.data, f.path, indices, undefined);
        delete state.modeOverrides[fullPath];
        delete state.customDrafts[fullPath];
        delete state.localErrors[fullPath];
        afterEdit({ rerender: true, changedPath: fullPath });
        return;
      }
      if (v === 'unknown') {
        delete state.modeOverrides[fullPath];
        delete state.customDrafts[fullPath];
        delete state.localErrors[fullPath];
        var unknownRange = attachCurrency(f, {
          value_status: 'unknown', preset: null, lower: null, upper: null,
          lower_inclusive: false, upper_inclusive: false, unit: f.unit
        });
        setValueByPath(state.data, f.path, indices, unknownRange);
        afterEdit({ rerender: true, changedPath: fullPath });
        return;
      }
      if (v.indexOf('preset:') === 0) {
        var id = v.slice('preset:'.length);
        var p = presets.find(function (x) { return x.id === id; });
        if (!p) return;
        delete state.modeOverrides[fullPath];
        delete state.customDrafts[fullPath];
        delete state.localErrors[fullPath];
        var presetRange = attachCurrency(f, {
          value_status: 'known', preset: p.id, lower: p.lower, upper: p.upper,
          lower_inclusive: !!p.lower_inclusive, upper_inclusive: !!p.upper_inclusive, unit: f.unit
        });
        setValueByPath(state.data, f.path, indices, presetRange);
        afterEdit({ rerender: true, changedPath: fullPath });
        return;
      }
      if (v === 'custom') {
        delete state.localErrors[fullPath];
        var seed = { lower: '', upper: '', lower_inclusive: true, upper_inclusive: true };
        if (current && current.value_status === 'known') {
          seed.lower = current.lower !== null && current.lower !== undefined ? String(current.lower) : '';
          seed.upper = current.upper !== null && current.upper !== undefined ? String(current.upper) : '';
          seed.lower_inclusive = current.lower_inclusive !== false;
          seed.upper_inclusive = current.upper_inclusive !== false;
        }
        state.customDrafts[fullPath] = seed;
        if (current && current.value_status === 'known') {
          var built = buildCustomRange(f, seed);
          if (built.range) {
            setValueByPath(state.data, f.path, indices, built.range);
            delete state.modeOverrides[fullPath];
          } else {
            setValueByPath(state.data, f.path, indices, undefined);
            state.modeOverrides[fullPath] = 'custom';
          }
        } else {
          setValueByPath(state.data, f.path, indices, undefined);
          state.modeOverrides[fullPath] = 'custom';
        }
        afterEdit({ rerender: true, changedPath: fullPath });
      }
    });
    return box;
  }

  function buildPriorityControl(f, indices, fullPath) {
    var current = getValueByPath(state.data, f.path, indices);
    var mode = current === null || current === undefined ? '' : (current.value_status === 'unknown' ? 'unknown' : 'known');
    var box = el('div', { class: 'priority-widget' });
    var sel = el('select', { class: 'input input-narrow' });
    [['', '未填写'], ['known', '已知（自定义排序）'], ['unknown', '不确定']].forEach(function (pair) {
      sel.appendChild(el('option', { value: pair[0] }, pair[1]));
    });
    sel.value = mode;
    sel.addEventListener('change', function () {
      if (!sel.value) {
        setValueByPath(state.data, f.path, indices, undefined);
        afterEdit({ rerender: true, changedPath: fullPath });
      } else if (sel.value === 'unknown') {
        setValueByPath(state.data, f.path, indices, { value_status: 'unknown', order: null });
        afterEdit({ rerender: true, changedPath: fullPath });
      } else {
        var order = current && Array.isArray(current.order) ? current.order.slice() : (f.default_order || []).slice();
        setValueByPath(state.data, f.path, indices, { value_status: 'known', order: order });
        afterEdit({ rerender: true, changedPath: fullPath });
      }
    });
    box.appendChild(sel);
    if (mode === 'known') {
      var order = current && Array.isArray(current.order) ? current.order.slice() : [];
      var labelOf = function (v) {
        var o = (f.options || []).find(function (x) { return x.value === v; });
        return o ? o.label : v;
      };
      var list = el('ol', { class: 'rank-list' });
      order.forEach(function (v, i) {
        var li = el('li', { class: 'rank-item' });
        li.appendChild(el('span', { class: 'rank-label' }, labelOf(v)));
        var up = button('↑', function () {
          if (i <= 0) return;
          var o = order.slice();
          var tmp = o[i - 1]; o[i - 1] = o[i]; o[i] = tmp;
          setValueByPath(state.data, f.path, indices, { value_status: 'known', order: o });
          afterEdit({ rerender: true, changedPath: fullPath });
        }, { variant: 'ghost', extra: 'btn-small', disabled: i === 0, title: '上移' });
        var down = button('↓', function () {
          if (i >= order.length - 1) return;
          var o = order.slice();
          var tmp = o[i + 1]; o[i + 1] = o[i]; o[i] = tmp;
          setValueByPath(state.data, f.path, indices, { value_status: 'known', order: o });
          afterEdit({ rerender: true, changedPath: fullPath });
        }, { variant: 'ghost', extra: 'btn-small', disabled: i === order.length - 1, title: '下移' });
        li.appendChild(up);
        li.appendChild(down);
        list.appendChild(li);
      });
      box.appendChild(list);
      box.appendChild(button('恢复默认排序', function () {
        setValueByPath(state.data, f.path, indices, { value_status: 'known', order: (f.default_order || []).slice() });
        afterEdit({ rerender: true, changedPath: fullPath });
      }, { variant: 'ghost', extra: 'btn-small' }));
    }
    return box;
  }

  function buildQuantityControl(f, indices, fullPath, refresh) {
    var current = getValueByPath(state.data, f.path, indices);
    var mode = state.quantityModes[fullPath];
    if (mode === undefined) {
      if (current && current.value_status === 'unknown') mode = 'unknown';
      else if (current && current.value_status === 'known') mode = 'known';
      else mode = '';
    }
    var box = el('div', { class: 'quantity-widget' });
    var sel = el('select', { class: 'input input-narrow' });
    [['', '未填写'], ['known', '已知数值'], ['unknown', '不确定']].forEach(function (pair) {
      sel.appendChild(el('option', { value: pair[0] }, pair[1]));
    });
    sel.value = mode;
    sel.addEventListener('change', function () {
      if (!sel.value) {
        delete state.quantityModes[fullPath];
        delete state.quantityDrafts[fullPath];
        delete state.localErrors[fullPath];
        setValueByPath(state.data, f.path, indices, undefined);
        afterEdit({ rerender: true, changedPath: fullPath });
      } else if (sel.value === 'unknown') {
        delete state.quantityModes[fullPath];
        delete state.quantityDrafts[fullPath];
        delete state.localErrors[fullPath];
        setValueByPath(state.data, f.path, indices, { value_status: 'unknown', value: null, unit: f.unit });
        afterEdit({ rerender: true, changedPath: fullPath });
      } else {
        state.quantityModes[fullPath] = 'known';
        if (current && current.value_status === 'unknown') setValueByPath(state.data, f.path, indices, undefined);
        afterEdit({ rerender: true, changedPath: fullPath });
      }
    });
    box.appendChild(sel);
    if (mode === 'known') {
      var raw = Object.prototype.hasOwnProperty.call(state.quantityDrafts, fullPath)
        ? state.quantityDrafts[fullPath]
        : (current && current.value_status === 'known' && current.value !== null && current.value !== undefined ? String(current.value) : '');
      var input = el('input', { type: 'number', class: 'input input-num', value: raw, step: 'any', inputmode: 'decimal' });
      var numF = { allowed_range: f.allowed_range || {}, integer: null, min_value: null, max_value: null, min_exclusive: false, max_exclusive: false };
      input.addEventListener('input', function () {
        state.quantityDrafts[fullPath] = input.value;
        var parsed = parseNumericInput(numF, input.value);
        if (parsed.empty) {
          delete state.localErrors[fullPath];
          setValueByPath(state.data, f.path, indices, undefined);
          refresh();
          afterEdit({ changedPath: fullPath });
          return;
        }
        if (parsed.error) {
          state.localErrors[fullPath] = parsed.error;
          setValueByPath(state.data, f.path, indices, undefined);
          refresh();
          state.dirty = true;
          state.saveStatus = 'dirty';
          updateSaveBadge();
          return;
        }
        delete state.localErrors[fullPath];
        setValueByPath(state.data, f.path, indices, { value_status: 'known', value: parsed.value, unit: f.unit });
        refresh();
        afterEdit({ changedPath: fullPath });
      });
      box.appendChild(input);
      box.appendChild(el('span', { class: 'range-unit' }, f.unit_label || ''));
    }
    return box;
  }

  // --------------------------------------------------------------------
  // Stage 5: document analysis profile panel (local stats file → API)
  // --------------------------------------------------------------------
  var DOC_SOURCE_MODE_LABELS = {
    directory: '本机目录抽样（仅保存脱敏标签）',
    files: '本机文件列表抽样'
  };
  var DOC_REPRESENTATIVENESS_LABELS = {
    covers_main_types: '覆盖主要文件类型',
    partial_types: '仅覆盖部分类型',
    temporary_sample: '临时样本',
    unknown: '代表性未知'
  };
  var DOC_SELECTION_METHOD_LABELS = {
    enterprise_selected: '企业指定样本',
    stratified_sampling: '分层抽样',
    full_small_directory: '小目录全量样本'
  };
  var DOC_COMPLETION_LABELS = {
    complete: '完成',
    partial_failure: '部分失败',
    failed: '失败'
  };
  var DOC_DRAFT_STATUS_LABELS = {
    editing: '编辑中',
    submitted: '已提交'
  };
  var DOC_FAILURE_REASON_LABELS = {
    unreadable: '无法读取',
    permission_denied: '无权限',
    encrypted: '已加密',
    corrupt: '文件损坏',
    unsupported_format: '未知 / 不支持的格式',
    too_large: '文件过大',
    parse_timeout: '解析超时',
    parser_error: '解析错误',
    skipped_by_rule: '规则跳过',
    other: '其他失败'
  };
  var DOC_READ_STATUS_LABELS = {
    parsed: '已解析（成功）',
    failed: '失败',
    skipped: '跳过'
  };
  var DOC_BASIS_LABELS = {
    measured: '实测',
    inferred: '推断',
    unknown: '未知'
  };
  var DOC_FORMAT_LABELS = {
    pdf: 'PDF',
    word: 'Word',
    ppt: 'PPT',
    excel: 'Excel',
    txt_markdown: '纯文本 / Markdown',
    html: 'HTML',
    image_scan: '图片 / 扫描件',
    email: '邮件',
    other: '其他'
  };
  var DOC_ANALYSIS_FIELD_ORDER = [
    ['file_formats', '文件格式'],
    ['languages', '语言'],
    ['scan_ratio', '扫描件占比'],
    ['table_ratio', '复杂版面占比'],
    ['page_count', '页数'],
    ['text_density_chars_per_page', '文字密度'],
    ['failed_file_count', '失败文件数']
  ];

  function staleReasonText(reason) {
    if (reason === 'document_analysis_imported') return '已导入新的文档画像（新输入版本）';
    if (reason === 'draft_modified') return '草稿内容已修改';
    if (reason === 'draft_not_submitted') return '草稿尚未重新提交';
    return '当前草稿已修改（或尚未重新提交）';
  }

  function docLabelText(map, value, fallback) {
    if (value === null || value === undefined || value === '') return fallback || '—';
    return map[value] || String(value);
  }

  function docKvTable(rows) {
    var table = el('table', { class: 'kv-table doc-profile-table' });
    var tbody = el('tbody', {});
    rows.forEach(function (row) {
      var tr = el('tr', {});
      tr.appendChild(el('th', {}, row[0]));
      var td = el('td', {});
      var value = row[1];
      if (value && typeof value === 'object' && value.nodeType) td.appendChild(value);
      else td.textContent = value === null || value === undefined || value === '' ? '—' : String(value);
      tr.appendChild(td);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    return table;
  }

  function docMetaList(items) {
    var list = el('ul', { class: 'doc-meta-list' });
    items.forEach(function (item) {
      if (item && typeof item === 'object') {
        var code = item.code ? String(item.code) : '';
        var message = item.message ? String(item.message) : '';
        var severity = item.severity ? '（' + String(item.severity) + '）' : '';
        list.appendChild(el('li', {}, (code ? '[' + code + '] ' : '') + (message || '（无说明）') + severity));
      } else {
        list.appendChild(el('li', {}, String(item)));
      }
    });
    return list;
  }

  function analysisFieldMeta(containerKey) {
    var stepDef = (meta.steps || []).find(function (s) { return s.step === 7; });
    if (!stepDef) return null;
    var top = (stepDef.fields || []).find(function (x) { return x.path === 'sample.analysis_result_confirmation'; });
    if (!top) return null;
    return (top.fields || []).find(function (x) { return x.key === containerKey; }) || null;
  }

  function analysisFieldDef(key) {
    var containers = [analysisFieldMeta('measured'), analysisFieldMeta('manual_estimate')];
    for (var i = 0; i < containers.length; i++) {
      var c = containers[i];
      if (!c) continue;
      var found = (c.fields || []).find(function (x) { return x.key === key; });
      if (found) return found;
    }
    return null;
  }

  function analysisValueText(key, value) {
    if (value === null || value === undefined) return null;
    var f = analysisFieldDef(key);
    if (Array.isArray(value)) {
      return value.map(function (v) {
        var opt = f ? (f.options || []).find(function (o) { return String(o.value) === String(v); }) : null;
        if (opt) return String(opt.label || opt.value);
        return String(v);
      }).join('、');
    }
    if (typeof value === 'object') {
      if (value.value_status === 'unknown') return '不确定';
      var unitText = (f && f.unit_label) || value.unit || '';
      var rangeText = fmtRange({
        lower: value.lower,
        upper: value.upper,
        lower_inclusive: value.lower_inclusive,
        upper_inclusive: value.upper_inclusive
      });
      return (rangeText || '—') + (unitText ? ' ' + unitText : '');
    }
    if (typeof value === 'number') {
      return fmtNumber(value) + (f && f.unit_label ? ' ' + f.unit_label : '');
    }
    return String(value);
  }

  function buildAnalysisSummaryBlock(kind, summary, title, hint) {
    var block = el('div', { class: 'analysis-source-block analysis-source-' + kind });
    var head = el('div', { class: 'analysis-source-head' });
    head.appendChild(el('span', { class: 'badge ' + (kind === 'measured' ? 'badge-ok' : 'badge-muted') },
      kind === 'measured' ? '实测（measured）' : '手工修正（manual）'));
    head.appendChild(el('span', { class: 'analysis-source-title' }, title));
    block.appendChild(head);
    if (hint) block.appendChild(el('p', { class: 'field-hint' }, hint));
    var table = el('table', { class: 'kv-table analysis-summary-table' });
    var tbody = el('tbody', {});
    var shown = 0;
    var known = {};
    DOC_ANALYSIS_FIELD_ORDER.forEach(function (pair) {
      known[pair[0]] = true;
      if (!summary || !Object.prototype.hasOwnProperty.call(summary, pair[0])) return;
      var text = analysisValueText(pair[0], summary[pair[0]]);
      if (text === null) return;
      var tr = el('tr', {});
      tr.appendChild(el('th', {}, pair[1]));
      tr.appendChild(el('td', {}, text));
      tbody.appendChild(tr);
      shown += 1;
    });
    if (summary && typeof summary === 'object') {
      Object.keys(summary).forEach(function (key) {
        if (known[key]) return;
        var extra = summary[key];
        if (extra === null || extra === undefined) return;
        var tr = el('tr', {});
        tr.appendChild(el('th', {}, key));
        tr.appendChild(el('td', {}, typeof extra === 'object' ? JSON.stringify(extra) : String(extra)));
        tbody.appendChild(tr);
        shown += 1;
      });
    }
    if (!shown) {
      var emptyTr = el('tr', {});
      emptyTr.appendChild(el('th', {}, '内容'));
      emptyTr.appendChild(el('td', {}, '（空）'));
      tbody.appendChild(emptyTr);
    }
    table.appendChild(tbody);
    block.appendChild(table);
    return block;
  }

  function cloneAnalysisFieldForManual(key, manualBasePath) {
    var src = analysisFieldDef(key);
    if (!src) return null;
    var clone = deepClone(src);
    var rewrite = function (node) {
      if (!node || typeof node !== 'object') return;
      if (typeof node.path === 'string') node.path = manualBasePath + '.' + key;
      if (node.show_when) node.show_when = null;
      if (node.required_when) node.required_when = null;
      if (Object.prototype.hasOwnProperty.call(node, 'required')) node.required = false;
      if (Object.prototype.hasOwnProperty.call(node, 'system_managed')) node.system_managed = false;
      if (Object.prototype.hasOwnProperty.call(node, 'read_only')) node.read_only = false;
      if (typeof node.label === 'string') node.label = node.label.replace(/^分析结果-/, '手工修正-');
      (node.fields || []).forEach(rewrite);
    };
    rewrite(clone);
    return clone;
  }

  function textByteLength(text) {
    try {
      if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(text).length;
    } catch (e) { /* fall through */ }
    return String(text).length;
  }

  function fetchDocProfileList() {
    var dp = state.docProfile;
    var request = api('GET', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId) + '/document-profiles');
    return request.then(function (res) {
      if (state.docProfile !== dp) return;
      dp.list = res;
      dp.listError = null;
    }).catch(function (err) {
      if (state.docProfile !== dp) return;
      dp.listError = err;
    }).then(function () {
      if (state.docProfile !== dp) return;
      dp.listLoading = false;
      render();
    });
  }

  function ensureDocProfileList() {
    var dp = state.docProfile;
    if (!state.draftId || dp.list !== null || dp.listLoading || dp.listError) return;
    dp.listLoading = true;
    fetchDocProfileList();
  }

  function loadDocProfileList() {
    var dp = state.docProfile;
    if (!state.draftId || dp.listLoading) return Promise.resolve();
    dp.listError = null;
    dp.listLoading = true;
    render();
    return fetchDocProfileList();
  }

  function fetchDocProfileDetail(id) {
    var dp = state.docProfile;
    dp.selectedId = id;
    dp.detail = null;
    dp.detailError = null;
    dp.detailLoading = true;
    var request = api('GET', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId) + '/document-profiles/' + encodeURIComponent(id));
    request.then(function (res) {
      if (state.docProfile !== dp || dp.selectedId !== id) return;
      dp.detail = res;
    }).catch(function (err) {
      if (state.docProfile !== dp || dp.selectedId !== id) return;
      dp.detailError = err;
    }).then(function () {
      if (state.docProfile !== dp || dp.selectedId !== id) return;
      dp.detailLoading = false;
      render();
    });
  }

  function loadDocProfileDetail(id) {
    if (!state.draftId || !id) return;
    var dp = state.docProfile;
    if (dp.detailLoading && dp.selectedId === id) return;
    dp.selectedId = id;
    dp.detail = null;
    dp.detailError = null;
    dp.detailLoading = true;
    render();
    fetchDocProfileDetail(id);
  }

  function buildDocProfileDetail(detail) {
    var box = el('div', { class: 'doc-profile-detail' });
    var completion = (detail && detail.completion) || {};
    var profile = detail && detail.profile && typeof detail.profile === 'object' ? detail.profile : null;
    box.appendChild(el('h5', {}, '画像详情：' + (detail.analysis_id || '—')));
    box.appendChild(docKvTable([
      ['样本来源（脱敏标签）', detail.source_label || '—'],
      ['来源模式', docLabelText(DOC_SOURCE_MODE_LABELS, detail.source_mode)],
      ['代表性', docLabelText(DOC_REPRESENTATIVENESS_LABELS, detail.representativeness)],
      ['选择方式', docLabelText(DOC_SELECTION_METHOD_LABELS, detail.selection_method)],
      ['处理状态', docLabelText(DOC_COMPLETION_LABELS, detail.completion_status)],
      ['置信度', confidenceLabel(detail.confidence) + '（置信度受样本覆盖率与失败文件影响，仅为规划参考）'],
      ['analysis_id', detail.analysis_id || '—'],
      ['trace_id', detail.trace_id || '—'],
      ['导入版本 / 时间', '草稿第 ' + (detail.draft_revision !== null && detail.draft_revision !== undefined ? detail.draft_revision : '—') + ' 版 · ' + (detail.imported_at || '—')],
      ['schema / 工具版本', (detail.schema_version || '—') + ' / ' + (detail.tool_version || '—')]
    ]));
    box.appendChild(el('h5', {}, '样本处理结果计数'));
    var countText = [
      '成功（已解析）' + (completion.succeeded_files !== undefined ? completion.succeeded_files : '—'),
      '失败 ' + (completion.failed_files !== undefined ? completion.failed_files : '—'),
      '跳过 ' + (completion.skipped_files !== undefined ? completion.skipped_files : '—'),
      '选中 ' + (completion.selected_files !== undefined ? completion.selected_files : '—'),
      '告警 ' + (completion.warnings_count !== undefined ? completion.warnings_count : '—') + ' 条',
      '限制 ' + (completion.limitations_count !== undefined ? completion.limitations_count : '—') + ' 条'
    ].join(' / ');
    box.appendChild(el('p', { class: 'field-hint' }, countText));
    if (detail.summary && typeof detail.summary === 'object') {
      box.appendChild(buildAnalysisSummaryBlock('measured', detail.summary, '导入映射的实测摘要（来源：measured，只读）', '该摘要由 DocumentProfile 映射而来，独立保存在 measured；手工修正保存在 manual_estimate，互不覆盖。'));
    }
    if (profile) {
      var counts = profile.counts || {};
      box.appendChild(el('h5', {}, '画像发现 / 抽样计数（发现只读，不修改本机文件）'));
      box.appendChild(docKvTable([
        ['发现文件数', counts.discovered],
        ['选中文件数', counts.selected],
        ['成功文件数', counts.succeeded],
        ['失败文件数', counts.failed],
        ['跳过文件数', counts.skipped]
      ]));
      var files = Array.isArray(profile.files) ? profile.files : [];
      var statusCounts = {};
      var failureCounts = {};
      files.forEach(function (rec) {
        if (!rec || typeof rec !== 'object') return;
        var st = rec.read_status || 'unknown';
        statusCounts[st] = (statusCounts[st] || 0) + 1;
        if (rec.failure_reason) failureCounts[rec.failure_reason] = (failureCounts[rec.failure_reason] || 0) + 1;
      });
      box.appendChild(el('h5', {}, '成功 / 失败 / 加密 / 损坏 / 未知格式计数（来自画像文件记录）'));
      box.appendChild(docKvTable([
        ['成功（已解析）', statusCounts.parsed || 0],
        ['失败', statusCounts.failed || 0],
        ['已加密（encrypted）', failureCounts.encrypted || 0],
        ['文件损坏（corrupt）', failureCounts.corrupt || 0],
        ['未知 / 不支持格式（unsupported_format）', failureCounts.unsupported_format || 0],
        ['跳过（skipped）', statusCounts.skipped || 0]
      ]));
      var otherFailures = Object.keys(failureCounts).filter(function (key) {
        return ['encrypted', 'corrupt', 'unsupported_format'].indexOf(key) < 0;
      }).map(function (key) {
        return docLabelText(DOC_FAILURE_REASON_LABELS, key) + ' ' + failureCounts[key];
      });
      if (otherFailures.length) box.appendChild(el('p', { class: 'field-hint' }, '其他失败 / 跳过原因：' + otherFailures.join('；')));
      var formats = Array.isArray(profile.format_distribution) ? profile.format_distribution : [];
      if (formats.length) {
        box.appendChild(el('h5', {}, '格式分布（发现阶段元数据）'));
        var fmtTable = el('table', { class: 'kv-table doc-profile-table' });
        var fmtHead = el('tr', {}, el('th', {}, '格式'), el('th', {}, '文件数'), el('th', {}, '总字节数'));
        fmtTable.appendChild(el('thead', {}, fmtHead));
        var fmtBody = el('tbody', {});
        formats.forEach(function (row) {
          if (!row || typeof row !== 'object') return;
          var tr = el('tr', {});
          tr.appendChild(el('td', {}, docLabelText(DOC_FORMAT_LABELS, row.format)));
          tr.appendChild(el('td', {}, row.file_count !== undefined ? String(row.file_count) : '—'));
          tr.appendChild(el('td', {}, row.total_bytes !== undefined ? String(row.total_bytes) : '—'));
          fmtBody.appendChild(tr);
        });
        fmtTable.appendChild(fmtBody);
        box.appendChild(fmtTable);
      }
      var trial = profile.chunk_trial && typeof profile.chunk_trial === 'object' ? profile.chunk_trial : null;
      box.appendChild(el('h5', {}, '样本分块试验（实测，尚未外推到全量）'));
      if (trial) {
        var params = trial.parameters || {};
        var tokenEst = trial.token_estimate || {};
        var lengthStats = trial.length_chars || {};
        box.appendChild(docKvTable([
          ['分块依据', docLabelText(DOC_BASIS_LABELS, trial.basis)],
          ['参与试验文件数', trial.sampled_file_count],
          ['样本 Chunk 总数', trial.total_chunks],
          ['样本每文件平均 Chunk', trial.chunks_per_file_mean],
          ['分块策略 / 目标字符 / 重叠', (params.strategy || '—') + ' / ' + (params.target_chars !== undefined ? params.target_chars : '—') + ' / ' + (params.overlap_chars !== undefined ? params.overlap_chars : '—')],
          ['样本 Token 估计（下 / 估 / 上）', (tokenEst.total_tokens_lower !== undefined ? tokenEst.total_tokens_lower : '—') + ' / ' + (tokenEst.total_tokens_estimate !== undefined ? tokenEst.total_tokens_estimate : '—') + ' / ' + (tokenEst.total_tokens_upper !== undefined ? tokenEst.total_tokens_upper : '—')],
          ['Chunk 长度（min / p50 / p90 / mean / max）', [lengthStats.min_chars, lengthStats.p50_chars, lengthStats.p90_chars, lengthStats.mean_chars, lengthStats.max_chars].map(function (v) { return v !== null && v !== undefined ? String(v) : '—'; }).join(' / ')]
        ]));
      } else {
        box.appendChild(el('p', { class: 'field-hint' }, '画像未提供分块试验数据。'));
      }
      var extrapolation = profile.extrapolation && typeof profile.extrapolation === 'object' ? profile.extrapolation : null;
      if (extrapolation) {
        box.appendChild(el('h5', {}, '画像外推参数与假设（全量估算在提交后由工作负载外推生成）'));
        var coverage = extrapolation.coverage || {};
        var rows = [
          ['外推公式', (extrapolation.formula_id || '—') + '（v' + (extrapolation.formula_version || '—') + '）'],
          ['覆盖率', (coverage.candidate_files !== undefined ? coverage.candidate_files : '—') + ' 候选 / ' + (coverage.sampled_files !== undefined ? coverage.sampled_files : '—') + ' 抽样' + (typeof coverage.coverage_ratio === 'number' ? '（' + fmtNumber(coverage.coverage_ratio * 100) + '%）' : '')]
        ];
        box.appendChild(docKvTable(rows));
        if (extrapolation.expression) box.appendChild(el('p', { class: 'field-hint' }, '表达式：' + String(extrapolation.expression)));
        var paramsList = Array.isArray(extrapolation.parameters) ? extrapolation.parameters : [];
        if (paramsList.length) {
          box.appendChild(el('p', { class: 'field-hint' }, '参数：' + paramsList.map(function (p) {
            return (p && p.name ? String(p.name) : '?') + '=' + (p && p.value !== undefined ? String(p.value) : '?') + (p && p.unit ? ' ' + String(p.unit) : '');
          }).join('；')));
        }
      }
      var limitations = Array.isArray(profile.limitations) ? profile.limitations : [];
      box.appendChild(el('h5', {}, '置信度限制与已知局限（' + limitations.length + ' 条）'));
      if (limitations.length) box.appendChild(docMetaList(limitations));
      else box.appendChild(el('p', { class: 'field-hint' }, '画像未声明额外限制；置信度仍受样本覆盖率影响。'));
      var warnings = Array.isArray(profile.warnings) ? profile.warnings : [];
      box.appendChild(el('h5', {}, '分析告警（' + warnings.length + ' 条）'));
      if (warnings.length) box.appendChild(docMetaList(warnings));
      else box.appendChild(el('p', { class: 'field-hint' }, '无告警。'));
      box.appendChild(el('details', { class: 'doc-profile-raw' },
        el('summary', {}, '原始统计 JSON（脱敏，仅供核对）'),
        el('pre', { class: 'json-preview' }, JSON.stringify(profile, null, 2))));
    } else {
      box.appendChild(el('p', { class: 'field-hint' }, '该记录未返回完整 profile JSON。'));
    }
    return box;
  }

  async function applyDocumentProfileImportResult(res, noticePrefix) {
    var dp = state.docProfile;
    var nextDraft = res.draft && typeof res.draft === 'object' ? res.draft : state.draft;
    var keepStep = state.step;
    state.draft = nextDraft;
    state.data = nextDraft.draft_data && typeof nextDraft.draft_data === 'object' ? nextDraft.draft_data : {};
    state.stepStatus = {};
    (nextDraft.steps || []).forEach(function (s) { state.stepStatus[s.step] = s.status; });
    state.step = keepStep;
    state.dirty = false;
    state.saveStatus = 'idle';
    state.saveError = null;
    state.conflict = null;
    state.stepValidation = {};
    state.finalValidation = null;
    state.localErrors = {};
    state.modeOverrides = {};
    state.customDrafts = {};
    state.quantityModes = {};
    state.quantityDrafts = {};
    if (state.result && nextDraft.submission && nextDraft.submission.stale) {
      state.result = Object.assign({}, state.result, {
        state: 'stale',
        stale: true,
        stale_reason: nextDraft.submission.stale_reason || 'document_analysis_imported'
      });
    }
    dp.selectedId = res.analysis_id || '';
    dp.detail = null;
    dp.detailError = null;
    dp.list = null;
    dp.notice = {
      text: noticePrefix + '（analysis_id：' + (res.analysis_id || '—') + '）。草稿已更新为第 ' + (res.revision !== undefined ? res.revision : '—') + ' 版；实测摘要写入 measured，既有手工修正（manual_estimate）保持不变。旧快照与旧推荐已标记为过期（stale），请到第 8 步重新提交以生成新快照与新推荐。'
    };
    await loadDocProfileList();
  }

  async function importDocumentProfileFromPending() {
    var dp = state.docProfile;
    if (dp.importing || state.busy) return;
    dp.notice = null;
    var raw = String(dp.pendingText || '').trim();
    if (!raw) {
      dp.pendingError = { message: '请先选择本机 DocumentProfile JSON 文件，或粘贴已有合规 JSON' };
      render();
      return;
    }
    if (textByteLength(raw) > 1000000) {
      dp.pendingError = { message: '待导入内容过大（上限 1 MB）' };
      render();
      return;
    }
    var parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (e) {
      dp.pendingError = { message: 'JSON 解析失败：' + (e && e.message ? e.message : '格式错误') };
      render();
      return;
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      dp.pendingError = { message: 'JSON 顶层必须是对象（DocumentProfile）' };
      render();
      return;
    }
    dp.pendingError = null;
    dp.importing = true;
    render();
    try {
      await flushSave();
      if (hasLocalErrors() || state.dirty || state.saveStatus === 'error' || state.conflict || state.saving) {
        var busyErr = new Error('草稿尚有未保存的修改或版本冲突，请先处理后再导入文档画像');
        busyErr.code = 'draft_not_saved';
        throw busyErr;
      }
      var id = encodeURIComponent(state.draftId);
      var res = await api(
        'POST',
        '/api/v1/wizard/drafts/' + id + '/document-profiles/import?expected_revision=' + encodeURIComponent(state.draft.revision),
        raw,
        { raw: true }
      );
      dp.pendingText = '';
      dp.pendingName = '';
      dp.pendingSize = 0;
      await applyDocumentProfileImportResult(res, '已从本机统计文件导入文档画像');
    } catch (err) {
      dp.pendingError = err;
    } finally {
      dp.importing = false;
      render();
    }
  }

  var DOC_UPLOAD_EXTENSIONS = [
    'pdf', 'doc', 'docx', 'docm', 'ppt', 'pptx', 'pptm', 'xls', 'xlsx', 'xlsm',
    'txt', 'md', 'markdown', 'rst', 'csv', 'tsv', 'log', 'text', 'html', 'htm', 'xhtml',
    'png', 'jpg', 'jpeg', 'tif', 'tiff', 'bmp', 'gif', 'webp', 'eml', 'msg', 'rtf',
    'odt', 'odp', 'ods'
  ];
  var DOC_UPLOAD_MAX_FILES = 30;
  var DOC_UPLOAD_MAX_FILE_BYTES = 20 * 1024 * 1024;
  var DOC_UPLOAD_MAX_TOTAL_BYTES = 100 * 1024 * 1024;

  function docUploadFileSizeText(bytes) {
    if (typeof bytes !== 'number' || !isFinite(bytes)) return '—';
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(2) + ' MB';
  }

  function validateDocUploadFiles(files) {
    if (!files.length) return '请至少选择一个本机文档';
    if (files.length > DOC_UPLOAD_MAX_FILES) return '一次最多上传 ' + DOC_UPLOAD_MAX_FILES + ' 个文件（当前 ' + files.length + ' 个）';
    var total = 0;
    for (var i = 0; i < files.length; i++) {
      var file = files[i];
      var name = String(file.name || '');
      var dot = name.lastIndexOf('.');
      var ext = dot >= 0 ? name.slice(dot + 1).toLowerCase() : '';
      if (!ext || DOC_UPLOAD_EXTENSIONS.indexOf(ext) < 0) {
        return '存在不支持的文件类型：' + name;
      }
      if (typeof file.size === 'number') {
        if (file.size > DOC_UPLOAD_MAX_FILE_BYTES) {
          return '文件超过单文件 20 MB 上限：' + name + '（' + docUploadFileSizeText(file.size) + '）';
        }
        total += file.size;
      }
    }
    if (total > DOC_UPLOAD_MAX_TOTAL_BYTES) {
      return '所选文件合计超过 100 MB 上限（当前 ' + docUploadFileSizeText(total) + '）';
    }
    return null;
  }

  async function analyzeUploadedDocuments() {
    var dp = state.docProfile;
    if (dp.uploading || dp.importing || state.busy) return;
    dp.uploadError = null;
    dp.notice = null;
    var files = dp.uploadFiles || [];
    var invalid = validateDocUploadFiles(files);
    if (invalid) {
      dp.uploadError = { message: invalid };
      render();
      return;
    }
    var sourceLabel = String(dp.uploadLabel || '').trim();
    if (!sourceLabel) {
      dp.uploadError = { message: '请填写脱敏样本来源标签（不得包含路径或密钥）' };
      render();
      return;
    }
    dp.uploading = true;
    render();
    try {
      await flushSave();
      if (hasLocalErrors() || state.dirty || state.saveStatus === 'error' || state.conflict || state.saving) {
        var busyErr = new Error('草稿尚有未保存的修改或版本冲突，请先处理后再上传分析文档');
        busyErr.code = 'draft_not_saved';
        throw busyErr;
      }
      var form = new FormData();
      files.forEach(function (file) { form.append('files', file, file.name); });
      form.append('source_label', sourceLabel);
      form.append('representativeness', dp.uploadRepresentativeness || 'temporary_sample');
      form.append('strategy', 'full');
      var id = encodeURIComponent(state.draftId);
      var res = await api(
        'POST',
        '/api/v1/wizard/drafts/' + id + '/document-profiles/analyze?expected_revision=' + encodeURIComponent(state.draft.revision),
        form
      );
      dp.uploadFiles = [];
      dp.uploadError = null;
      await applyDocumentProfileImportResult(res, '已完成本地上传文档的离线分析并导入统计画像');
    } catch (err) {
      dp.uploadError = err;
    } finally {
      dp.uploading = false;
      render();
    }
  }

  function buildDocumentProfilePanel() {
    var dp = state.docProfile;
    ensureDocProfileList();
    var card = el('div', { class: 'card doc-profile-card' });
    card.appendChild(el('h3', {}, '文档分析画像（阶段 5 · 本机统计文件导入 + 本机文档上传）'));
    card.appendChild(el('p', { class: 'field-hint' },
      '请从本机选择符合 DocumentProfile 契约的 JSON 统计文件：浏览器仅在本机读取该文件，然后把其内容同源上传到当前草稿的导入接口。这不是服务器目录选择，服务端不会读取本机目录或文件路径；文件中只应包含脱敏样本标签与统计量，不应包含文档正文或敏感路径。'));
    card.appendChild(el('h4', {}, '上传本机文档并离线分析（推荐）'));
    card.appendChild(el('p', { class: 'field-hint' },
      '支持 PDF、Word、PPT、Excel、TXT / Markdown、HTML、图片等类型。文件只上传到当前本机 RAG_Planner 服务，写入隔离临时目录，由离线分析器在子进程中统计后立即删除原始文件；不持久化原文、不联网、不记录完整路径。默认只做统计与试验分块，不做 OCR，扫描件文字量保持 unknown / 区间估计。'));
    var uploadInput = el('input', {
      type: 'file',
      class: 'input doc-upload-input',
      multiple: true,
      accept: DOC_UPLOAD_EXTENSIONS.map(function (e) { return '.' + e; }).join(',')
    });
    uploadInput.addEventListener('change', function () {
      var list = Array.prototype.slice.call(uploadInput.files || []);
      if (!list.length) return;
      var message = validateDocUploadFiles(list);
      if (message) {
        dp.uploadFiles = [];
        dp.uploadError = { message: message };
        uploadInput.value = '';
        render();
        return;
      }
      dp.uploadFiles = list;
      dp.uploadError = null;
      dp.notice = null;
      render();
    });
    card.appendChild(el('label', { class: 'field-label' }, '选择本机文档（可多选；最多 30 个，单文件 ≤ 20 MB，合计 ≤ 100 MB）'));
    card.appendChild(uploadInput);
    if (dp.uploadFiles && dp.uploadFiles.length) {
      var uploadList = el('ul', { class: 'doc-upload-list' });
      var uploadTotal = 0;
      dp.uploadFiles.forEach(function (file, index) {
        var size = typeof file.size === 'number' ? file.size : 0;
        uploadTotal += size;
        uploadList.appendChild(el('li', {}, String(index + 1) + '. ' + String(file.name || '') + ' · ' + docUploadFileSizeText(size)));
      });
      card.appendChild(uploadList);
      card.appendChild(el('p', { class: 'field-hint' }, '已选择 ' + dp.uploadFiles.length + ' 个文件，合计 ' + docUploadFileSizeText(uploadTotal) + '。'));
    }
    var uploadOptions = el('div', { class: 'doc-upload-options' });
    var labelField = el('label', { class: 'field-label' }, '样本来源标签（脱敏，不含路径 / 密钥）');
    var labelInput = el('input', { type: 'text', class: 'input', maxlength: 64, placeholder: 'uploaded_documents' });
    labelInput.value = dp.uploadLabel || 'uploaded_documents';
    labelInput.addEventListener('input', function () { dp.uploadLabel = labelInput.value; });
    uploadOptions.appendChild(labelField);
    uploadOptions.appendChild(labelInput);
    var repField = el('label', { class: 'field-label' }, '代表性（由用户声明）');
    var repSelect = el('select', { class: 'input' });
    ['temporary_sample', 'partial_types', 'covers_main_types', 'unknown'].forEach(function (value) {
      repSelect.appendChild(el('option', { value: value }, docLabelText(DOC_REPRESENTATIVENESS_LABELS, value)));
    });
    repSelect.value = dp.uploadRepresentativeness || 'temporary_sample';
    repSelect.addEventListener('change', function () { dp.uploadRepresentativeness = repSelect.value; });
    uploadOptions.appendChild(repField);
    uploadOptions.appendChild(repSelect);
    card.appendChild(uploadOptions);
    card.appendChild(el('div', { class: 'inline-actions' },
      button(dp.uploading ? '正在本机分析…' : '上传并分析（离线）', function () { analyzeUploadedDocuments(); }, {
        variant: 'primary',
        disabled: dp.uploading || dp.importing || state.busy || !dp.uploadFiles || !dp.uploadFiles.length
      }),
      button('清空待上传文件', function () {
        dp.uploadFiles = [];
        dp.uploadError = null;
        render();
      }, { variant: 'ghost', extra: 'btn-small', disabled: dp.uploading || dp.importing })
    ));
    if (dp.uploading) card.appendChild(el('p', { class: 'field-hint doc-upload-status', role: 'status' }, '正在上传并离线分析，文件多或较大时可能需要一些时间，请勿重复提交…'));
    if (dp.uploadError) {
      if (dp.uploadError.code) card.appendChild(buildErrorBox(dp.uploadError));
      else card.appendChild(el('div', { class: 'banner banner-error', role: 'alert' }, dp.uploadError.message || '文档分析失败'));
    }
    card.appendChild(el('h4', {}, '导入已有 DocumentProfile 统计 JSON'));
    card.appendChild(el('p', { class: 'field-hint' },
      '或使用本机 CLI 生成符合 DocumentProfile 契约的统计 JSON 后在这里导入；浏览器读取文件并同源上传其内容。'));
    var label = el('label', { class: 'field-label' }, '从本机选择 DocumentProfile JSON 文件（仅 .json，上限 1 MB）');
    var fileInput = el('input', { type: 'file', class: 'input doc-file-input', accept: '.json,application/json', 'aria-label': '选择本机 DocumentProfile JSON 文件' });
    fileInput.addEventListener('change', function () {
      var file = fileInput.files && fileInput.files[0];
      if (!file) return;
      var name = String(file.name || '');
      dp.pendingError = null;
      dp.notice = null;
      if (name.toLowerCase().slice(-5) !== '.json') {
        dp.pendingError = { message: '仅支持 .json 文档画像统计文件（当前：' + name + '）' };
        fileInput.value = '';
        render();
        return;
      }
      if (typeof file.size === 'number' && file.size > 1000000) {
        dp.pendingError = { message: '所选文件过大（上限 1 MB，当前 ' + file.size + ' 字节）' };
        fileInput.value = '';
        render();
        return;
      }
      var reader = new FileReader();
      reader.onload = function () {
        dp.pendingText = String(reader.result || '');
        dp.pendingName = name;
        dp.pendingSize = typeof file.size === 'number' ? file.size : 0;
        dp.pendingError = null;
        render();
      };
      reader.onerror = function () {
        dp.pendingError = { message: '读取本机文件失败：' + name };
        render();
      };
      reader.readAsText(file, 'utf-8');
    });
    card.appendChild(label);
    card.appendChild(fileInput);
    card.appendChild(el('p', { class: 'field-hint' }, '也可以直接粘贴已有且符合契约的 DocumentProfile JSON（例如本机分析器生成的文件）。'));
    var ta = el('textarea', { class: 'input textarea', rows: 5, placeholder: '选择本机 .json 文件后会显示在这里；也可以直接粘贴已有且符合契约的 DocumentProfile JSON。' });
    ta.value = dp.pendingText || '';
    ta.addEventListener('input', function () { dp.pendingText = ta.value; });
    card.appendChild(ta);
    var pendingMeta = [];
    if (dp.pendingName) pendingMeta.push('已选择本机文件：' + dp.pendingName + (dp.pendingSize ? '（' + dp.pendingSize + ' 字节）' : ''));
    else if (dp.pendingText) pendingMeta.push('已粘贴内容（' + String(dp.pendingText).length + ' 字符）');
    if (pendingMeta.length) card.appendChild(el('p', { class: 'field-hint doc-pending-meta' }, pendingMeta.join(' · ')));
    card.appendChild(el('div', { class: 'inline-actions' },
      button(dp.importing ? '正在导入…' : '导入画像到当前草稿（本机文件上传）', function () { importDocumentProfileFromPending(); }, {
        variant: 'primary',
        disabled: dp.importing || state.busy
      }),
      button('清空待导入内容', function () {
        dp.pendingText = '';
        dp.pendingName = '';
        dp.pendingSize = 0;
        dp.pendingError = null;
        dp.notice = null;
        render();
      }, { variant: 'ghost', extra: 'btn-small', disabled: dp.importing })
    ));
    if (dp.notice) card.appendChild(el('div', { class: 'banner banner-ok doc-profile-notice', role: 'status' }, dp.notice.text));
    if (dp.pendingError) {
      if (dp.pendingError.code) card.appendChild(buildErrorBox(dp.pendingError));
      else card.appendChild(el('div', { class: 'banner banner-error', role: 'alert' }, dp.pendingError.message || '导入失败'));
    }
    if (state.draft) {
      card.appendChild(el('h4', {}, '输入版本与 stale 状态'));
      var versionRows = [
        ['当前草稿版本', '第 ' + state.draft.revision + ' 版（' + docLabelText(DOC_DRAFT_STATUS_LABELS, state.draft.status, '—') + '）']
      ];
      var items = dp.list && Array.isArray(dp.list.items) ? dp.list.items : [];
      var latest = dp.list && dp.list.latest_analysis_id ? items.find(function (x) { return x.analysis_id === dp.list.latest_analysis_id; }) : null;
      if (latest) {
        versionRows.push(['最近一次画像导入（新输入版本）', 'analysis_id ' + latest.analysis_id + ' · 导入时草稿第 ' + latest.draft_revision + ' 版']);
      }
      card.appendChild(docKvTable(versionRows));
      if (latest && state.draft.revision !== latest.draft_revision) {
        card.appendChild(el('div', { class: 'banner banner-info' },
          '当前草稿（第 ' + state.draft.revision + ' 版）在最近一次画像导入（第 ' + latest.draft_revision + ' 版）之后又有修改；已导入的分析记录保持不变，重新提交时会按最新草稿生成新快照。'));
      }
      var sub = state.draft.submission;
      if (sub && sub.stale) {
        card.appendChild(el('div', { class: 'banner banner-warn doc-stale-banner' },
          staleReasonText(sub.stale_reason) + '：旧快照（' + (sub.snapshot_trace_id || '—') + '）与旧推荐已过期（stale），仅供追溯，不会静默复用；请到第 8 步重新提交以生成新快照与新推荐。'));
      }
    }
    card.appendChild(el('h4', {}, '已导入的画像记录（当前草稿）'));
    if (dp.listError) {
      card.appendChild(buildErrorBox(dp.listError));
      card.appendChild(button('重试加载画像记录', function () { dp.listError = null; loadDocProfileList(); }, { variant: 'ghost', extra: 'btn-small' }));
    } else if (dp.listLoading && !dp.list) {
      card.appendChild(el('p', { class: 'field-hint' }, '正在加载画像记录…'));
    } else {
      var listItems = dp.list && Array.isArray(dp.list.items) ? dp.list.items : [];
      if (!listItems.length) {
        card.appendChild(el('p', { class: 'field-hint' }, '尚未导入文档分析画像。请选择符合 DocumentProfile 契约的本机 JSON 统计文件并导入。'));
      } else {
        var table = el('table', { class: 'kv-table doc-profile-list' });
        table.appendChild(el('thead', {}, el('tr', {},
          el('th', {}, '样本来源（脱敏标签）'), el('th', {}, '代表性'), el('th', {}, '状态'), el('th', {}, '置信度'),
          el('th', {}, 'analysis_id'), el('th', {}, '导入版本'), el('th', {}, '操作'))));
        var tbody = el('tbody', {});
        listItems.forEach(function (item) {
          var tr = el('tr', { class: item.current ? 'doc-profile-current' : '' });
          var srcTd = el('td', {}, item.source_label || '—');
          if (item.current) srcTd.appendChild(el('span', { class: 'badge badge-ok doc-tag' }, '当前'));
          tr.appendChild(srcTd);
          tr.appendChild(el('td', {}, docLabelText(DOC_REPRESENTATIVENESS_LABELS, item.representativeness)));
          tr.appendChild(el('td', {}, docLabelText(DOC_COMPLETION_LABELS, item.completion_status)));
          tr.appendChild(el('td', {}, confidenceLabel(item.confidence)));
          tr.appendChild(el('td', { class: 'mono-cell' }, item.analysis_id || '—'));
          tr.appendChild(el('td', {}, '第 ' + (item.draft_revision !== null && item.draft_revision !== undefined ? item.draft_revision : '—') + ' 版'));
          var actionTd = el('td', {});
          actionTd.appendChild(button('查看详情', function () { loadDocProfileDetail(item.analysis_id); }, {
            variant: 'ghost',
            extra: 'btn-small',
            disabled: dp.detailLoading && dp.selectedId === item.analysis_id
          }));
          tr.appendChild(actionTd);
          tbody.appendChild(tr);
        });
        table.appendChild(tbody);
        card.appendChild(table);
      }
    }
    if (!dp.selectedId && dp.list && dp.list.latest_analysis_id && !dp.detailLoading && !dp.detailError) {
      dp.selectedId = dp.list.latest_analysis_id;
      fetchDocProfileDetail(dp.selectedId);
    }
    if (dp.selectedId && !dp.detail && !dp.detailLoading && !dp.detailError) {
      fetchDocProfileDetail(dp.selectedId);
    }
    card.appendChild(el('h4', {}, '画像详情（原始实测记录，只读）'));
    if (dp.detailError) {
      card.appendChild(buildErrorBox(dp.detailError));
      card.appendChild(button('重试加载详情', function () { loadDocProfileDetail(dp.selectedId); }, { variant: 'ghost', extra: 'btn-small' }));
    } else if (dp.detailLoading) {
      card.appendChild(el('p', { class: 'field-hint' }, '正在加载画像详情…'));
    } else if (dp.detail) {
      card.appendChild(buildDocProfileDetail(dp.detail));
    } else {
      card.appendChild(el('p', { class: 'field-hint' }, '选择一条画像记录后查看样本来源、代表性、处理状态、成功/失败/加密/损坏/未知格式计数、置信度限制与分块试验。'));
    }
    return card;
  }

  function appendAnalysisImport(wrapper, f, indices, fullPath, refresh) {
    var ta = el('textarea', { class: 'input textarea', rows: 6, placeholder: '在此粘贴分析结果 JSON（可含 measured 或 manual_estimate，或直接粘贴分析摘要对象）' });
    ta.value = state.analysisDraftText || '';
    ta.addEventListener('input', function () { state.analysisDraftText = ta.value; });
    wrapper.appendChild(ta);
    var fileInput = el('input', { type: 'file', class: 'input', accept: '.json,application/json' });
    fileInput.addEventListener('change', function () {
      var file = fileInput.files && fileInput.files[0];
      if (!file) return;
      var name = String(file.name || '');
      if (name.toLowerCase().slice(-5) !== '.json') {
        state.localErrors[fullPath] = '仅支持 .json 分析结果文件';
        fileInput.value = '';
        refresh();
        return;
      }
      if (typeof file.size === 'number' && file.size > 1000000) {
        state.localErrors[fullPath] = '分析结果文件过大（上限 1 MB）';
        fileInput.value = '';
        refresh();
        return;
      }
      var reader = new FileReader();
      reader.onload = function () {
        state.analysisDraftText = String(reader.result || '');
        ta.value = state.analysisDraftText;
        delete state.localErrors[fullPath];
        refresh();
      };
      reader.onerror = function () {
        state.localErrors[fullPath] = '读取分析结果文件失败';
        refresh();
      };
      reader.readAsText(file, 'utf-8');
    });
    wrapper.appendChild(el('label', { class: 'field-label' }, '选择 JSON 文件导入（仅 .json，上限 1 MB；读取后需点击“导入并校验分析结果”）'));
    wrapper.appendChild(fileInput);
    var importBtn = button('导入并校验分析结果', async function () {
      var raw = ta.value.trim();
      if (!raw) { state.localErrors[fullPath] = '请先粘贴分析结果 JSON'; refresh(); return; }
      var parsed;
      try { parsed = JSON.parse(raw); } catch (e) { state.localErrors[fullPath] = 'JSON 解析失败：' + e.message; refresh(); return; }
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) { state.localErrors[fullPath] = 'JSON 顶层必须是对象'; refresh(); return; }
      var kind = 'manual_estimate';
      var summary = parsed;
      if (parsed.measured && typeof parsed.measured === 'object') { kind = 'measured'; summary = parsed.measured; }
      else if (parsed.manual_estimate && typeof parsed.manual_estimate === 'object') { kind = 'manual_estimate'; summary = parsed.manual_estimate; }
      var existing = getValueByPath(state.data, f.path, indices);
      var next = { confirmed: existing && typeof existing.confirmed === 'boolean' ? existing.confirmed : false };
      next[kind] = summary;
      var otherKind = kind === 'measured' ? 'manual_estimate' : 'measured';
      if (existing && existing[otherKind]) next[otherKind] = existing[otherKind];
      var candidateData = deepClone(state.data);
      if (!candidateData.sample || typeof candidateData.sample !== 'object') candidateData.sample = {};
      candidateData.sample.analysis_result_confirmation = next;
      var problems = [];
      try {
        var res = await api('POST', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId) + '/validate/step/7', { draft_data: candidateData });
        var prefix = 'sample.analysis_result_confirmation';
        ((res.errors || []).forEach(function (e) {
          if (e && typeof e.field === 'string' && e.field.indexOf(prefix) === 0) problems.push(fieldLabel(e.field) + '：' + (e.message || e.type || '格式错误'));
        }));
        ((res.missing_fields || []).forEach(function (p) {
          if (typeof p === 'string' && p.indexOf(prefix) === 0) problems.push(fieldLabel(p) + '：缺少必填项');
        }));
      } catch (err) {
        if (err && err.code === 'wizard_draft_invalid') {
          extractDetailErrors(err).forEach(function (e) {
            if (e && typeof e.field === 'string' && e.field.indexOf('sample.analysis_result_confirmation') === 0) {
              problems.push(fieldLabel(e.field) + '：' + (e.message || e.type || '格式错误'));
            }
          });
          if (!problems.length) problems.push(err.message || '导入数据不符合字段格式');
        } else {
          problems.push('校验请求失败：' + (err && (err.message || err.code) || '未知错误'));
        }
      }
      if (problems.length) {
        state.localErrors[fullPath] = '导入数据有误：' + problems.slice(0, 5).join('；') + (problems.length > 5 ? '…' : '');
        refresh();
        return;
      }
      delete state.localErrors[fullPath];
      setValueByPath(state.data, f.path, indices, next);
      afterEdit({ rerender: true, changedPath: fullPath });
    }, { variant: 'secondary', extra: 'btn-small' });
    var clearTextBtn = button('清空输入', function () { state.analysisDraftText = ''; ta.value = ''; }, { variant: 'ghost', extra: 'btn-small' });
    wrapper.appendChild(el('div', { class: 'inline-actions' }, importBtn, clearTextBtn));
  }

  function buildAnalysisWidget(wrapper, f, indices, fullPath, refresh, ctx) {
    var current = getValueByPath(state.data, f.path, indices);
    var hasCurrent = !!(current && typeof current === 'object' && (current.measured || current.manual_estimate));
    wrapper.appendChild(el('p', { class: 'field-hint' },
      '“实测（measured）”来自阶段 5 文档画像导入，只读保留；“手工修正（manual）”按字段独立保存到 manual_estimate，导入新的实测画像不会覆盖你的手工修正。'));
    if (hasCurrent) {
      if (current.measured) {
        wrapper.appendChild(buildAnalysisSummaryBlock('measured', current.measured, '实测记录（来源：measured，只读）',
          '由导入的 DocumentProfile 自动映射，保留原始实测值。'));
      }
      if (current.manual_estimate) {
        wrapper.appendChild(buildAnalysisSummaryBlock('manual_estimate', current.manual_estimate, '手工修正（来源：manual，仅保存修改字段）',
          '只展示并保存你手工填写或修正的字段，不覆盖实测记录。'));
      }
    }
    var cb = el('input', { type: 'checkbox', checked: !!(current && current.confirmed === true) });
    cb.addEventListener('change', function () {
      var cur = getValueByPath(state.data, f.path, indices) || {};
      var next = Object.assign({}, cur, { confirmed: cb.checked });
      setValueByPath(state.data, f.path, indices, next);
      if (cb.checked) delete state.localErrors[fullPath];
      else state.localErrors[fullPath] = '请勾选确认分析结果';
      refresh();
      refreshConfirmed();
      afterEdit({ rerender: true, changedPath: fullPath });
    });
    wrapper.appendChild(el('label', { class: 'checkbox-label' }, cb, el('span', {}, '确认以上分析结果（勾选表示已核对）')));
    var confirmedPath = fullPath + '.confirmed';
    var confirmedSlot = el('div', { class: 'field-error-slot' });
    function refreshConfirmed() {
      clearNode(confirmedSlot);
      var msgs = [];
      if (ctx) {
        (ctx.errors.get(confirmedPath) || []).forEach(function (m) {
          if (msgs.indexOf(m) < 0) msgs.push(m);
        });
        if (ctx.missing.has(confirmedPath) && msgs.length === 0) msgs.push('必填项未填写（需勾选确认）');
      }
      msgs.forEach(function (m) { confirmedSlot.appendChild(el('div', { class: 'field-error' }, m)); });
    }
    wrapper.appendChild(confirmedSlot);

    var manualBase = f.path + '.manual_estimate';
    var manualCtx = currentIssueContext(state.step);
    var editor = el('div', { class: 'manual-editor' });
    editor.appendChild(el('h5', {}, '手工修正画像字段（逐字段保存到 manual_estimate）'));
    editor.appendChild(el('p', { class: 'field-hint' },
      '只填写需要修正的字段；未填写的字段不会写入 manual_estimate，实测记录（measured）保持不变。清空某一字段即取消该项手工修正。'));
    DOC_ANALYSIS_FIELD_ORDER.forEach(function (pair) {
      var key = pair[0];
      var manualValue = getValueByPath(state.data, manualBase + '.' + key, []);
      var hasManualValue = manualValue !== null && manualValue !== undefined;
      var clone = cloneAnalysisFieldForManual(key, manualBase);
      if (!clone) return;
      var row = el('div', { class: 'manual-field' + (hasManualValue ? ' manual-field-set' : '') });
      var node = buildField(clone, [], 1, manualCtx);
      if (!node) return;
      row.appendChild(node);
      if (hasManualValue) {
        row.appendChild(el('span', { class: 'badge badge-warn doc-tag' }, '已手工修正'));
        var clearBtn = button('清除此字段修正', function () {
          setValueByPath(state.data, manualBase + '.' + key, [], undefined);
          delete state.modeOverrides[manualBase + '.' + key];
          delete state.customDrafts[manualBase + '.' + key];
          delete state.quantityModes[manualBase + '.' + key];
          delete state.quantityDrafts[manualBase + '.' + key];
          delete state.localErrors[manualBase + '.' + key];
          afterEdit({ rerender: true, changedPath: manualBase + '.' + key });
        }, { variant: 'ghost', extra: 'btn-small' });
        row.appendChild(clearBtn);
      }
      editor.appendChild(row);
    });
    refreshConfirmed();
    wrapper.appendChild(editor);

    if (hasCurrent) {
      wrapper.appendChild(el('p', { class: 'field-hint' }, '可在下方重新导入 JSON 覆盖实测/手工摘要，或清除全部已导入结果。'));
      appendAnalysisImport(wrapper, f, indices, fullPath, refresh);
      wrapper.appendChild(button('清除已导入结果', function () {
        setValueByPath(state.data, f.path, indices, undefined);
        delete state.localErrors[fullPath];
        delete state.modeOverrides[f.path];
        delete state.customDrafts[f.path];
        delete state.quantityModes[f.path];
        delete state.quantityDrafts[f.path];
        DOC_ANALYSIS_FIELD_ORDER.forEach(function (pair) {
          delete state.modeOverrides[manualBase + '.' + pair[0]];
          delete state.customDrafts[manualBase + '.' + pair[0]];
          delete state.quantityModes[manualBase + '.' + pair[0]];
          delete state.quantityDrafts[manualBase + '.' + pair[0]];
          delete state.localErrors[manualBase + '.' + pair[0]];
        });
        afterEdit({ rerender: true, changedPath: fullPath });
      }, { variant: 'ghost', extra: 'btn-small' }));
    } else {
      wrapper.appendChild(el('p', { class: 'field-hint' }, '没有实测画像时，也可在下方粘贴已有分析摘要 JSON（将作为 manual_estimate 保存）。'));
      appendAnalysisImport(wrapper, f, indices, fullPath, refresh);
    }
  }

  function effectiveListMax(f) {
    if (f.max_items !== null && f.max_items !== undefined) return f.max_items;
    var p = f.path || '';
    if (p.slice(-15) === 'fixed_periods') return 24;
    if (p === 'deployment.servers') return 64;
    if (p.slice(-15) === 'storage_groups') return 16;
    if (p.slice(-9) === 'gpu.cards') return 16;
    return null;
  }

  function buildField(f, indices, depth, ctx) {
    if (f.system_managed) return null;
    if (!conditionSatisfied(f.show_when, indices)) return null;
    var fullPath = displayPath(f.path, indices);
    var required = fieldRequired(f, indices);
    var baseMessages = (ctx.errors.get(fullPath) || []).slice();
    if (ctx.missing.has(fullPath) && baseMessages.length === 0) baseMessages.push('必填项未填写');
    var wrapper = el('div', { class: 'field' + (depth > 0 ? ' field-nested' : '') });
    wrapper.dataset.path = fullPath;
    var errSlot = el('div', { class: 'field-error-slot' });
    function refresh() {
      clearNode(errSlot);
      var list = baseMessages.slice();
      if (state.localErrors[fullPath]) list.push(state.localErrors[fullPath]);
      list.forEach(function (m) { errSlot.appendChild(el('div', { class: 'field-error' }, m)); });
      wrapper.classList.toggle('has-error', list.length > 0);
      wrapper.classList.toggle('is-missing', ctx.missing.has(fullPath) && !state.localErrors[fullPath]);
    }

    // ---- boolean (inline checkbox) -----------------------------------
    if (f.control === 'boolean') {
      var checked = getValueByPath(state.data, f.path, indices) === true;
      var cb = el('input', { type: 'checkbox', checked: checked });
      cb.addEventListener('change', function () {
        if (cb.checked) setValueByPath(state.data, f.path, indices, true);
        else if (f.key === 'local_processing_acknowledged') setValueByPath(state.data, f.path, indices, undefined);
        else setValueByPath(state.data, f.path, indices, false);
        afterEdit({ rerender: true, changedPath: fullPath });
      });
      wrapper.appendChild(el('label', { class: 'checkbox-label' },
        cb, el('span', { class: 'field-label' }, f.label || f.key),
        required ? el('span', { class: 'req' }, '必填') : null));
      if (f.hint) wrapper.appendChild(el('p', { class: 'field-hint' }, f.hint));
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    wrapper.appendChild(fieldHeader(f, required));
    if (f.hint) wrapper.appendChild(el('p', { class: 'field-hint' }, f.hint));

    // ---- list of models ----------------------------------------------
    if (f.kind === 'model_list') {
      var arr = getValueByPath(state.data, f.path, indices);
      var items = Array.isArray(arr) ? arr : [];
      var list = el('div', { class: 'list-items' });
      items.forEach(function (item, j) {
        var itemBox = el('div', { class: 'list-item' });
        var itemHead = el('div', { class: 'list-item-head' });
        itemHead.appendChild(el('span', { class: 'list-item-title' }, (f.label || f.key) + ' #' + (j + 1)));
        itemHead.appendChild(button('删除', function () {
          var target = getValueByPath(state.data, f.path, indices);
          if (!Array.isArray(target) || j >= target.length) return;
          target.splice(j, 1);
          state.localErrors = {};
          state.modeOverrides = {};
          state.customDrafts = {};
          state.quantityModes = {};
          state.quantityDrafts = {};
          afterEdit({ rerender: true, changedPath: fullPath });
        }, { variant: 'ghost', extra: 'btn-small' }));
        itemBox.appendChild(itemHead);
        (f.fields || []).forEach(function (sub) {
          var node = buildField(sub, indices.concat([j]), depth + 1, ctx);
          if (node) itemBox.appendChild(node);
        });
        list.appendChild(itemBox);
      });
      wrapper.appendChild(list);
      var limit = effectiveListMax(f);
      var addDisabled = limit !== null && items.length >= limit;
      wrapper.appendChild(button('+ 添加' + (f.label || '一项'), function () {
        var target = getValueByPath(state.data, f.path, indices);
        if (!Array.isArray(target)) {
          setValueByPath(state.data, f.path, indices, []);
          target = getValueByPath(state.data, f.path, indices);
        }
        if (!Array.isArray(target)) return;
        if (limit !== null && target.length >= limit) return;
        target.push({});
        afterEdit({ rerender: true, changedPath: fullPath });
      }, { variant: 'secondary', extra: 'btn-small', disabled: addDisabled, title: addDisabled ? '已达最大数量' : null }));
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- nested model -------------------------------------------------
    if (f.kind === 'model') {
      if (fullPath === 'sample.analysis_result_confirmation') {
        buildAnalysisWidget(wrapper, f, indices, fullPath, refresh, ctx);
      } else {
        var body = el('div', { class: 'model-body' });
        (f.fields || []).forEach(function (sub) {
          var node = buildField(sub, indices, depth + 1, ctx);
          if (node) body.appendChild(node);
        });
        wrapper.appendChild(body);
      }
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- quantity (numeric object) -----------------------------------
    if (f.kind === 'quantity') {
      wrapper.appendChild(buildQuantityControl(f, indices, fullPath, refresh));
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    var current = getValueByPath(state.data, f.path, indices);

    // ---- range ---------------------------------------------------------
    if (f.control === 'range') {
      wrapper.appendChild(buildRangeControl(f, indices, fullPath, refresh));
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- priority rank -------------------------------------------------
    if (f.control === 'priority_rank') {
      wrapper.appendChild(buildPriorityControl(f, indices, fullPath));
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- tri state (radios) --------------------------------------------
    if (f.control === 'tri_state') {
      var curStr = current === true ? 'true' : current === false ? 'false' : (current === 'unknown' ? 'unknown' : '');
      var radioGroup = el('div', { class: 'radio-group' });
      var radioName = 'tri-' + fullPath.replace(/[^A-Za-z0-9_-]/g, '_');
      [['true', '是'], ['false', '否'], ['unknown', '不清楚 / 暂不确定']].forEach(function (pair) {
        var radio = el('input', { type: 'radio', name: radioName, value: pair[0], checked: curStr === pair[0] });
        radio.addEventListener('change', function () {
          if (!radio.checked) return;
          var v = pair[0] === 'true' ? true : pair[0] === 'false' ? false : 'unknown';
          setValueByPath(state.data, f.path, indices, v);
          afterEdit({ rerender: true, changedPath: fullPath });
        });
        radioGroup.appendChild(el('label', { class: 'radio-label' }, radio, el('span', {}, pair[1])));
      });
      wrapper.appendChild(radioGroup);
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- multi select ---------------------------------------------------
    if (f.control === 'multi_select') {
      var selected = Array.isArray(current) ? current.map(String) : [];
      var group = el('div', { class: 'check-grid' });
      var maxItems = f.max_items !== null && f.max_items !== undefined ? f.max_items : null;
      var reachMax = maxItems !== null && selected.length >= maxItems;
      (f.options || []).forEach(function (o) {
        var val = String(o.value);
        var isOn = selected.indexOf(val) >= 0;
        var box2 = el('input', { type: 'checkbox', checked: isOn, disabled: reachMax && !isOn });
        box2.addEventListener('change', function () {
          var cur = getValueByPath(state.data, f.path, indices);
          var next = new Set(Array.isArray(cur) ? cur.map(String) : []);
          if (box2.checked) {
            if (o.exclusive) {
              next = new Set([val]);
            } else {
              (f.options || []).forEach(function (x) { if (x.exclusive) next.delete(String(x.value)); });
              next.add(val);
            }
          } else {
            next.delete(val);
          }
          var values = (f.options || []).filter(function (x) { return next.has(String(x.value)); }).map(function (x) { return x.value; });
          if (values.length) setValueByPath(state.data, f.path, indices, values);
          else setValueByPath(state.data, f.path, indices, undefined);
          afterEdit({ rerender: true, changedPath: fullPath });
        });
        group.appendChild(el('label', { class: 'check-label' + (o.exclusive ? ' check-exclusive' : '') },
          box2, el('span', {}, o.label + (o.exclusive ? '（与其他选项互斥）' : ''))));
      });
      wrapper.appendChild(group);
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- single select ---------------------------------------------------
    if (f.control === 'single_select') {
      var sel = el('select', { class: 'input' });
      sel.appendChild(el('option', { value: '' }, '请选择'));
      (f.options || []).forEach(function (o) {
        sel.appendChild(el('option', { value: String(o.value) }, o.label));
      });
      if (current === null || current === undefined) sel.value = '';
      else sel.value = String(current);
      sel.addEventListener('change', function () {
        var opt = (f.options || []).find(function (o) { return String(o.value) === sel.value; });
        if (!sel.value || !opt) setValueByPath(state.data, f.path, indices, undefined);
        else setValueByPath(state.data, f.path, indices, opt.value);
        afterEdit({ rerender: true, changedPath: fullPath });
      });
      wrapper.appendChild(sel);
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- text list --------------------------------------------------------
    if (f.control === 'text_list') {
      var lines = Array.isArray(current) ? current : [];
      var ta = el('textarea', { class: 'input textarea', rows: 2 });
      ta.value = lines.join('\n');
      ta.addEventListener('input', function () {
        var parts = ta.value.split('\n').map(function (s) { return s.trim(); }).filter(function (s) { return s.length > 0; });
        var errs = [];
        if (f.max_items !== null && f.max_items !== undefined && parts.length > f.max_items) errs.push('最多 ' + f.max_items + ' 项');
        if (f.min_items !== null && f.min_items !== undefined && parts.length > 0 && parts.length < f.min_items) errs.push('至少 ' + f.min_items + ' 项');
        if (f.item_max_length !== null && f.item_max_length !== undefined && parts.some(function (s) { return s.length > f.item_max_length; })) errs.push('每项不超过 ' + f.item_max_length + ' 个字');
        if (f.item_min_length !== null && f.item_min_length !== undefined && parts.some(function (s) { return s.length < f.item_min_length; })) errs.push('每项至少 ' + f.item_min_length + ' 个字');
        if (errs.length) { state.localErrors[fullPath] = errs.join('；'); refresh(); return; }
        delete state.localErrors[fullPath];
        if (parts.length) setValueByPath(state.data, f.path, indices, parts);
        else setValueByPath(state.data, f.path, indices, undefined);
        refresh();
        afterEdit({ changedPath: fullPath });
      });
      wrapper.appendChild(ta);
      if (!f.hint) wrapper.appendChild(el('p', { class: 'field-hint' }, '每行一条' + (f.item_max_length ? '（每项不超过 ' + f.item_max_length + ' 字）' : '')));
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- numeric scalar ---------------------------------------------------
    if (f.control === 'numeric') {
      var numValue = current !== null && current !== undefined && typeof current === 'number' ? String(current) : '';
      var numInput = el('input', { type: 'number', class: 'input input-num', value: numValue, step: f.integer ? '1' : 'any', inputmode: 'decimal' });
      numInput.addEventListener('input', function () {
        var parsed = parseNumericInput(f, numInput.value);
        if (parsed.empty) {
          delete state.localErrors[fullPath];
          setValueByPath(state.data, f.path, indices, undefined);
          refresh();
          afterEdit({ changedPath: fullPath });
          return;
        }
        if (parsed.error) {
          state.localErrors[fullPath] = parsed.error;
          refresh();
          state.dirty = true;
          state.saveStatus = 'dirty';
          updateSaveBadge();
          return;
        }
        delete state.localErrors[fullPath];
        setValueByPath(state.data, f.path, indices, parsed.value);
        refresh();
        afterEdit({ changedPath: fullPath });
      });
      wrapper.appendChild(numInput);
      if (f.unit_label) wrapper.appendChild(el('span', { class: 'range-unit' }, f.unit_label));
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- time window scalar (HH:MM) ---------------------------------------
    if (f.control === 'time_window') {
      var timeValue = current !== null && current !== undefined ? String(current) : '';
      var timeInput = el('input', { type: 'time', class: 'input input-time', value: timeValue, step: '60' });
      timeInput.addEventListener('change', function () {
        var v = timeInput.value || '';
        if (v.length >= 5) v = v.slice(0, 5);
        if (!v) {
          delete state.localErrors[fullPath];
          setValueByPath(state.data, f.path, indices, undefined);
          refresh();
          afterEdit({ changedPath: fullPath });
          return;
        }
        if (f.path.slice(-6) === '.start' || f.path.slice(-4) === '.end') {
          var base = f.path.slice(-6) === '.start' ? f.path.slice(0, -6) : f.path.slice(0, -4);
          var sibPath = base + (f.path.slice(-6) === '.start' ? '.end' : '.start');
          var sib = getValueByPath(state.data, sibPath, indices);
          if (typeof sib === 'string' && sib === v) {
            state.localErrors[fullPath] = '开始时间与结束时间不能相同';
            refresh();
            timeInput.value = current || '';
            return;
          }
        }
        if (f.pattern) {
          try {
            if (!new RegExp(f.pattern).test(v)) {
              state.localErrors[fullPath] = '时间格式应为 HH:MM';
              refresh();
              timeInput.value = current || '';
              return;
            }
          } catch (e) { /* ignore */ }
        }
        delete state.localErrors[fullPath];
        setValueByPath(state.data, f.path, indices, v);
        refresh();
        afterEdit({ changedPath: fullPath });
      });
      wrapper.appendChild(timeInput);
      wrapper.appendChild(errSlot);
      refresh();
      return wrapper;
    }

    // ---- default: text-ish (text / catalog_picker / file_directory_authorization)
    var rawText = current === null || current === undefined ? '' : String(current);
    var textInput = el('input', { type: 'text', class: 'input', value: rawText });
    textInput.addEventListener('input', function () {
      var res = validateTextValue(f, textInput.value);
      if (res.empty) {
        delete state.localErrors[fullPath];
        setValueByPath(state.data, f.path, indices, undefined);
        refresh();
        afterEdit({ changedPath: fullPath });
        return;
      }
      if (res.error) {
        state.localErrors[fullPath] = res.error;
        refresh();
        state.dirty = true;
        state.saveStatus = 'dirty';
        updateSaveBadge();
        return;
      }
      delete state.localErrors[fullPath];
      setValueByPath(state.data, f.path, indices, res.value);
      refresh();
      afterEdit({ changedPath: fullPath });
    });
    wrapper.appendChild(textInput);
    wrapper.appendChild(errSlot);
    refresh();
    return wrapper;
  }

  // --------------------------------------------------------------------
  // Editor chrome
  // --------------------------------------------------------------------
  function stepStatusLabel(status) {
    if (status === 'unchecked') return '已修改，待校验';
    return (meta.labels.step_status || {})[status] || status || '未开始';
  }

  function stepBadgeClass(status) {
    if (status === 'complete') return 'badge-ok';
    if (status === 'invalid') return 'badge-error';
    if (status === 'incomplete') return 'badge-warn';
    return 'badge-muted';
  }

  function confidenceLabel(value) {
    if (!value) return '—';
    return (meta.labels.confidence || {})[value] || value;
  }

  function tierName(tier) {
    return (meta.labels.tier || {})[tier] || tier;
  }

  function tierStatusLabel(status) {
    return (meta.labels.tier_status || {})[status] || status;
  }

  function buildSidebar() {
    var aside = el('aside', { class: 'sidebar' });
    aside.appendChild(el('div', { class: 'sidebar-title' }, '录入步骤'));
    var nav = el('nav', { class: 'step-nav' });
    (meta.steps || []).forEach(function (s) {
      var status = state.stepStatus[s.step] || 'pending';
      var item = el('button', {
        type: 'button',
        class: 'step-nav-item' + (s.step === state.step ? ' is-active' : '') + ' status-' + status,
        disabled: state.busy
      });
      item.appendChild(el('span', { class: 'step-nav-icon' }, s.icon || String(s.step)));
      var textWrap = el('span', { class: 'step-nav-text' });
      textWrap.appendChild(el('span', { class: 'step-nav-title' }, s.step + '. ' + s.title));
      textWrap.appendChild(el('span', { class: 'step-nav-status' }, stepStatusLabel(status)));
      item.appendChild(textWrap);
      item.addEventListener('click', function () { goToStep(s.step); });
      nav.appendChild(item);
    });
    aside.appendChild(nav);
    aside.appendChild(el('div', { class: 'sidebar-note' }, '草稿可随时保存并刷新恢复；第 8 步提交后生成不可变输入快照。'));
    return aside;
  }

  function buildTopbar() {
    var draft = state.draft;
    var topbar = el('header', { class: 'topbar' });
    topbar.appendChild(el('a', { href: '/wizard', class: 'brand-link' }, '← 草稿列表'));
    var titleWrap = el('div', { class: 'topbar-title' });
    titleWrap.appendChild(el('h1', { class: 'draft-title' }, draft.title || '未命名草稿'));
    var metaRow = el('div', { class: 'draft-meta' },
      '草稿 ID：' + draft.draft_id + ' · ',
      el('span', { id: 'draft-revision-label' }, '第 ' + draft.revision + ' 版'),
      ' · 更新于 ' + (draft.updated_at || '—'));
    titleWrap.appendChild(metaRow);
    topbar.appendChild(titleWrap);
    var actions = el('div', { class: 'topbar-actions' });
    var info = submissionStatusInfo();
    actions.appendChild(el('span', { id: 'draft-status-badge', class: 'badge ' + info.cls }, info.text));
    actions.appendChild(el('span', { id: 'save-status', class: 'save-state state-' + state.saveStatus }, saveStatusText()));
    actions.appendChild(button('保存草稿', function () { explicitSave(); }, { variant: 'secondary' }));
    topbar.appendChild(actions);
    var errLine = el('div', { id: 'save-error', class: 'save-error is-hidden' });
    topbar.appendChild(errLine);
    if (state.saveStatus === 'error' && state.saveError) {
      errLine.textContent = '保存失败：' + (state.saveError.message || state.saveError.code || '未知错误');
      errLine.classList.remove('is-hidden');
    }
    return topbar;
  }

  async function explicitSave() {
    if (!state.draft || state.busy) return;
    if (hasLocalErrors()) {
      state.message = { type: 'error', text: '有输入未通过本地校验，请先修正后再保存。' };
      render();
      return;
    }
    await flushSave();
    if (state.saveStatus === 'saved') state.message = { type: 'success', text: '草稿已保存。' };
    else if (state.saveStatus === 'error') state.message = { type: 'error', text: '草稿保存失败。', error: state.saveError };
    render();
  }

  async function goToStep(step) {
    if (!state.draft || state.busy) return;
    var target = clampStep(step);
    if (target === state.step) return;
    if (hasLocalErrors()) {
      state.message = { type: 'error', text: '当前步骤有输入未通过本地校验，请先修正。' };
      render();
      return;
    }
    await flushSave();
    if (state.saveStatus === 'error' || state.conflict) { render(); return; }
    enterStep(target);
  }

  async function advanceStep() {
    if (!state.draft || state.busy || state.step >= 8) return;
    if (hasLocalErrors()) {
      state.message = { type: 'error', text: '当前步骤有输入未通过本地校验，请先修正。' };
      render();
      return;
    }
    await flushSave();
    if (state.saveStatus === 'error' || state.conflict) { render(); return; }
    try {
      var res = await api('POST', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId) + '/validate/step/' + state.step, {});
      state.stepValidation[state.step] = res;
      state.stepStatus[state.step] = res.status;
      if (res.status === 'invalid') {
        state.message = { type: 'error', text: '当前步骤存在无效填写，请先修正后再进入下一步。' };
        render();
        return;
      }
    } catch (err) {
      state.message = { type: 'error', text: '校验失败：' + (err.message || err.code || '未知错误'), error: err };
      render();
      return;
    }
    enterStep(state.step + 1);
  }

  function enterStep(step) {
    state.step = clampStep(step);
    state.localErrors = {};
    state.modeOverrides = {};
    state.customDrafts = {};
    state.quantityModes = {};
    state.quantityDrafts = {};
    state.message = null;
    state.pendingScrollTop = true;
    var defaultsChanged = ensureStepDefaults();
    var currencyChanged = syncBudgetCurrency();
    if (defaultsChanged || currencyChanged) {
      state.dirty = true;
      state.saveStatus = 'dirty';
      scheduleSave();
    }
    history.replaceState(null, '', '/wizard/' + encodeURIComponent(state.draftId) + '?step=' + state.step);
    if (state.step === 8) {
      state.busy = true;
      refreshFinalValidation().then(loadExistingResult).then(function () {
        state.busy = false;
        render();
      });
    }
    render();
  }

  // --------------------------------------------------------------------
  // Step 8: validation summary / envelope / result
  // --------------------------------------------------------------------
  function groupIssuesByStep(fv) {
    var assigned = new Set();
    var groups = [];
    var sorted = (fv.step_results || []).slice().sort(function (a, b) { return a.step - b.step; });
    sorted.forEach(function (sr) {
      if (sr.step > 7) return;
      var fields = (sr.missing_fields || []).filter(function (p) { return !assigned.has(p); });
      fields.forEach(function (p) { assigned.add(p); });
      if (fields.length) groups.push({ step: sr.step, fields: fields });
    });
    var leftover = (fv.missing_fields || []).filter(function (p) { return !assigned.has(p); });
    if (leftover.length) {
      var map = new Map();
      leftover.forEach(function (p) {
        var first = String(p).split('.')[0];
        var stepNo = 1;
        (meta.steps || []).slice(0, 7).forEach(function (s) { if (s.group === first) stepNo = s.step; });
        if (!map.has(stepNo)) map.set(stepNo, []);
        map.get(stepNo).push(p);
      });
      map.forEach(function (fields, stepNo) { groups.push({ step: stepNo, fields: fields }); });
    }
    return groups.sort(function (a, b) { return a.step - b.step; });
  }

  function errorsBox(title, errors) {
    if (!errors || !errors.length) return null;
    var box = el('div', { class: 'issue-box issue-error' });
    if (title) box.appendChild(el('div', { class: 'issue-title' }, title));
    var ul = el('ul', { class: 'issue-list' });
    var seen = new Set();
    errors.forEach(function (e) {
      var key = (e.field || '') + '|' + (e.message || '');
      if (seen.has(key)) return;
      seen.add(key);
      var li = el('li', {});
      var text = (e.message || e.type || '格式错误');
      if (e.field) li.appendChild(el('div', { class: 'issue-text' }, fieldLabel(e.field) + '：' + text));
      else li.textContent = text;
      ul.appendChild(li);
    });
    box.appendChild(ul);
    return box;
  }

  // --------------------------------------------------------------------
  // Step 8: eight-step input summary (other / custom / unknown marked)
  // --------------------------------------------------------------------
  var SUMMARY_LABEL_BY_KEY = {
    start: '开始时间',
    end: '结束时间',
    duration_hours: '时长（小时）',
    value: '数值',
    unit: '单位',
    value_status: '取值状态'
  };

  function summaryFieldLabel(f) {
    if (f.key && SUMMARY_LABEL_BY_KEY[f.key]) return SUMMARY_LABEL_BY_KEY[f.key];
    return f.label || f.key || f.path || '';
  }

  function summaryOption(f, value) {
    var opts = f.options || [];
    for (var i = 0; i < opts.length; i++) {
      if (opts[i].value === value || String(opts[i].value) === String(value)) return opts[i];
    }
    return null;
  }

  function summaryOptionLabel(f, value) {
    var opt = summaryOption(f, value);
    return opt ? (opt.label || String(value)) : String(value);
  }

  function summaryOptionIsUnknown(f, value) {
    if (value === 'unknown') return true;
    var opt = summaryOption(f, value);
    if (!opt) return false;
    return /不确定|不清楚/.test(String(opt.label || ''));
  }

  function summaryUnitText(f, value) {
    if (f.currency_required) {
      var currency = value && typeof value === 'object' ? value.currency : null;
      var spec = currencySpecFromPreferences();
      var chosen = currency || spec;
      if (!chosen) return '';
      if (chosen.code === 'OTHER') return ' ' + (chosen.other_text || '其他币种');
      return ' ' + chosen.code;
    }
    var unit = value && typeof value === 'object' ? value.unit : null;
    return unitSuffix(unit || f.unit);
  }

  function appendUnitUnlessPresent(text, unitText) {
    if (!unitText) return text;
    var compact = unitText.trim().toLowerCase();
    if (!compact) return text;
    var lower = text.toLowerCase();
    if (lower.slice(-compact.length) === compact) return text;
    if (compact === '%' && /[%％]/.test(text)) return text;
    if (/^[a-z]+$/.test(compact) &&
        new RegExp('(^|[^a-z])' + compact + '([^a-z]|$)').test(lower)) {
      return text;
    }
    return text + unitText;
  }

  function summaryBounds(value) {
    var hasL = value.lower !== null && value.lower !== undefined;
    var hasU = value.upper !== null && value.upper !== undefined;
    if (hasL && hasU) {
      if (value.lower === value.upper && value.lower_inclusive !== false && value.upper_inclusive !== false) {
        return fmtNumber(value.lower);
      }
      return (value.lower_inclusive === false ? '(' : '[') +
        fmtNumber(value.lower) + ', ' + fmtNumber(value.upper) +
        (value.upper_inclusive === false ? ')' : ']');
    }
    if (hasL) return (value.lower_inclusive === false ? '>' : '≥') + ' ' + fmtNumber(value.lower);
    if (hasU) return (value.upper_inclusive === false ? '<' : '≤') + ' ' + fmtNumber(value.upper);
    return '';
  }

  function summaryRangeText(f, value, flags) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    if (value.value_status === 'unknown') {
      flags.unknown = true;
      return '不确定';
    }
    if (value.value_status !== 'known') return null;
    var unitText = summaryUnitText(f, value);
    if (value.preset) {
      var preset = null;
      var presets = f.presets || [];
      for (var i = 0; i < presets.length; i++) {
        if (presets[i].id === value.preset) { preset = presets[i]; break; }
      }
      if (!preset) {
        var fallbackBounds = summaryBounds(value);
        return '预设 ' + String(value.preset) + '（' + (fallbackBounds || '范围未知') + '）' + unitText;
      }
      var label = String(preset.label || value.preset);
      if (!/[0-9]/.test(label)) {
        label = summaryBounds({
          lower: preset.lower,
          upper: preset.upper,
          lower_inclusive: preset.lower_inclusive,
          upper_inclusive: preset.upper_inclusive
        }) || label;
      }
      return appendUnitUnlessPresent(label, unitText);
    }
    var bounds = summaryBounds(value);
    if (!bounds) return null;
    flags.custom = true;
    return '自定义：' + bounds + unitText;
  }

  function summaryTimeWindowText(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    if (typeof value.start !== 'string' || typeof value.end !== 'string') return null;
    var text = value.start + '–' + value.end;
    var startMin = toMinutes(value.start);
    var endMin = toMinutes(value.end);
    if (startMin !== null && endMin !== null && endMin <= startMin) text += '（跨天）';
    if (value.duration_hours !== null && value.duration_hours !== undefined) {
      text += '，时长 ' + value.duration_hours + ' 小时';
    }
    return text;
  }

  function summaryValueText(f, value, flags) {
    if (value === undefined || value === null || value === '') return null;

    if (f.kind === 'quantity' || f.control === 'quantity') {
      if (typeof value === 'object' && !Array.isArray(value)) {
        if (value.value_status === 'unknown') {
          flags.unknown = true;
          return '不确定';
        }
        if (value.value_status === 'known') {
          if (value.value === null || value.value === undefined) return '未填写';
          return fmtNumber(value.value) + unitSuffix(value.unit || f.unit);
        }
        return null;
      }
      if (value === 'unknown') {
        flags.unknown = true;
        return '不确定';
      }
      return String(value);
    }

    if (f.control === 'range' || f.normalization === 'range') {
      return summaryRangeText(f, value, flags);
    }

    if (f.control === 'priority_rank') {
      if (value && typeof value === 'object' && !Array.isArray(value)) {
        if (value.value_status === 'unknown') {
          flags.unknown = true;
          return '不确定';
        }
        if (!Array.isArray(value.order)) return null;
        return value.order.map(function (item, index) {
          return (index + 1) + '. ' + summaryOptionLabel(f, item);
        }).join(' → ');
      }
      if (Array.isArray(value)) {
        return value.map(function (item, index) {
          return (index + 1) + '. ' + summaryOptionLabel(f, item);
        }).join(' → ');
      }
      return null;
    }

    if (f.control === 'tri_state' || f.control === 'boolean') {
      if (value === 'unknown' || summaryOptionIsUnknown(f, value)) {
        flags.unknown = true;
      }
      if (value === true) return '是';
      if (value === false) return '否';
      return summaryOptionLabel(f, value);
    }

    if (f.control === 'multi_select') {
      if (!Array.isArray(value) || !value.length) return null;
      var labels = value.map(function (item, index) {
        if (item === 'other') flags.other = true;
        if (item === 'custom') flags.custom = true;
        if (summaryOptionIsUnknown(f, item)) flags.unknown = true;
        return summaryOptionLabel(f, item);
      });
      return labels.join('、');
    }

    if (f.control === 'single_select') {
      if (value === 'other') flags.other = true;
      if (value === 'custom') flags.custom = true;
      if (summaryOptionIsUnknown(f, value)) flags.unknown = true;
      return summaryOptionLabel(f, value);
    }

    if (f.control === 'text_list') {
      if (Array.isArray(value)) return value.join('、');
      return String(value);
    }

    if (f.key && /_other$/.test(f.key)) {
      flags.other = true;
      return String(value);
    }

    if (typeof value === 'number') return fmtNumber(value) + unitSuffix(f.unit);
    if (Array.isArray(value)) {
      return value.map(function (item) {
        if (item === 'other') flags.other = true;
        if (item === 'custom') flags.custom = true;
        if (item === 'unknown') flags.unknown = true;
        return typeof item === 'object' ? JSON.stringify(item) : String(item);
      }).join('、');
    }
    if (typeof value === 'object') return null;
    return String(value);
  }

  function summaryAddSpecial(bucket, label, text) {
    var line = label + '：' + text;
    if (bucket.indexOf(line) < 0) bucket.push(line);
  }

  function collectSummaryRows(fields, indices, scopeLabel, rows, special) {
    (fields || []).forEach(function (f) {
      if (!f || f.system_managed) return;
      if (!conditionSatisfied(f.show_when, indices)) return;

      if (f.kind === 'model_list') {
        var list = getValueByPath(state.data, f.path, indices);
        if (!Array.isArray(list) || !list.length) return;
        list.forEach(function (item, listIndex) {
          if (!item || typeof item !== 'object' || Array.isArray(item)) return;
          var labelPrefix = (scopeLabel ? scopeLabel + ' · ' : '') + (f.label || f.key) + ' ' + (listIndex + 1);
          var timeText = summaryTimeWindowText(item);
          if (timeText) {
            rows.push({ kind: 'row', label: labelPrefix, text: timeText, flags: {} });
            return;
          }
          rows.push({ kind: 'group', text: labelPrefix });
          collectSummaryRows(f.fields, indices.concat([listIndex]), labelPrefix, rows, special);
        });
        return;
      }

      if (f.kind === 'model') {
        var modelValue = getValueByPath(state.data, f.path, indices);
        if (!modelValue || typeof modelValue !== 'object' || Array.isArray(modelValue)) return;
        var modelLabel = (scopeLabel ? scopeLabel + ' · ' : '') + summaryFieldLabel(f);
        if (f.control === 'time_window') {
          var windowText = summaryTimeWindowText(modelValue);
          if (windowText) {
            rows.push({ kind: 'row', label: modelLabel, text: windowText, flags: {} });
            return;
          }
        }
        rows.push({ kind: 'group', text: modelLabel });
        collectSummaryRows(f.fields, indices, modelLabel, rows, special);
        return;
      }

      var value = getValueByPath(state.data, f.path, indices);
      if (value === undefined || value === null || value === '') return;
      var flags = {};
      var text = summaryValueText(f, value, flags);
      if (text === null || text === '') return;
      var rowLabel = (scopeLabel ? scopeLabel + ' · ' : '') + summaryFieldLabel(f);
      if (f.key && /_other$/.test(f.key)) flags.other = true;
      rows.push({ kind: 'row', label: rowLabel, text: text, flags: flags });
      if (flags.other) summaryAddSpecial(special.other, rowLabel, text);
      if (flags.custom) summaryAddSpecial(special.custom, rowLabel, text);
      if (flags.unknown) summaryAddSpecial(special.unknown, rowLabel, text);
    });
  }

  function buildInputSummary() {
    var card = el('div', { class: 'card input-summary-card' });
    card.appendChild(el('h3', {}, '八步输入摘要'));
    card.appendChild(el('p', { class: 'muted small' },
      '以下内容来自当前草稿（提交前可返回任意一步修改）。带标记的“其他”“自定义范围”和“不确定”项会单独汇总在下方。'));

    var special = { other: [], custom: [], unknown: [] };
    var stepRows = [];
    (meta.steps || []).slice(0, 7).forEach(function (stepDef) {
      var rows = [];
      collectSummaryRows(stepDef.fields, [], '', rows, special);
      stepRows.push({ step: stepDef, rows: rows });
    });

    var specialBox = el('div', { class: 'summary-special' });
    specialBox.appendChild(el('div', { class: 'summary-special-title' }, '需要特别确认的输入'));
    var specialGroups = [
      { key: 'other', title: '其他（含补充文本）', cls: 'summary-special-other', items: special.other, empty: '无标记为“其他”的输入。' },
      { key: 'custom', title: '自定义范围 / 自定义填写', cls: 'summary-special-custom', items: special.custom, empty: '无自定义范围或自定义填写项。' },
      { key: 'unknown', title: '不确定 / 暂不确定', cls: 'summary-special-unknown', items: special.unknown, empty: '无标记为“不确定”的输入。' }
    ];
    specialGroups.forEach(function (group) {
      var row = el('div', { class: 'summary-special-group ' + group.cls });
      row.appendChild(el('span', { class: 'summary-special-name' }, group.title + '（' + group.items.length + '）'));
      if (!group.items.length) {
        row.appendChild(el('span', { class: 'muted small' }, group.empty));
      } else {
        row.appendChild(el('span', { class: 'summary-special-values' }, group.items.join('；')));
      }
      specialBox.appendChild(row);
    });
    card.appendChild(specialBox);

    stepRows.forEach(function (entry) {
      var stepDef = entry.step;
      var details = el('details', { class: 'summary-step' });
      details.setAttribute('open', 'open');
      var summary = el('summary', { class: 'summary-step-title' },
        '第 ' + stepDef.step + ' 步 · ' + (stepDef.title || ''));
      details.appendChild(summary);
      if (!entry.rows.length) {
        details.appendChild(el('div', { class: 'summary-empty muted small' }, '本步尚未填写内容。'));
      } else {
        var list = el('div', { class: 'summary-rows' });
        entry.rows.forEach(function (row) {
          if (row.kind === 'group') {
            list.appendChild(el('div', { class: 'summary-group' }, row.text));
            return;
          }
          var line = el('div', { class: 'summary-row' });
          line.appendChild(el('span', { class: 'summary-label' }, row.label));
          var value = el('span', { class: 'summary-value' });
          value.textContent = row.text;
          if (row.flags && row.flags.other) value.appendChild(el('span', { class: 'summary-tag summary-tag-other' }, '其他'));
          if (row.flags && row.flags.custom) value.appendChild(el('span', { class: 'summary-tag summary-tag-custom' }, '自定义'));
          if (row.flags && row.flags.unknown) value.appendChild(el('span', { class: 'summary-tag summary-tag-unknown' }, '待确认'));
          line.appendChild(value);
          list.appendChild(line);
        });
        details.appendChild(list);
      }
      card.appendChild(details);
    });
    return card;
  }

  function buildStep8() {
    var content = el('section', { class: 'step-panel step-final' });
    var heading = el('div', { class: 'step-heading' });
    heading.appendChild(el('h2', {}, '第 8 步 · ' + ((meta.labels.step_titles || {})['8'] || '确认输入并生成')));
    heading.appendChild(el('p', { class: 'step-sub' }, '核对完整性、硬冲突与提示项；提交后生成不可变输入快照、负载估算与可追溯推荐。'));
    content.appendChild(heading);

    var fv = state.finalValidation;
    var summary = el('div', { class: 'card validation-card' });
    summary.appendChild(el('h3', {}, '输入完整性校验'));
    if (!fv) {
      summary.appendChild(el('p', { class: 'muted' }, '正在校验当前草稿…'));
    } else {
      var vLabel = (meta.labels.validation_status || {})[fv.status] || fv.status;
      var vCls = fv.status === 'ready' ? 'badge-ok' : (fv.status === 'blocked' || fv.status === 'invalid') ? 'badge-error' : 'badge-warn';
      summary.appendChild(el('div', { class: 'validation-status' },
        el('span', { class: 'badge ' + vCls }, vLabel),
        el('span', { class: 'muted' }, fv.can_submit ? '可以提交生成方案。' : '暂时不能提交，请先处理下面的问题。')));
      var assessment = fv.assessment || {};
      if (assessment.hard_conflicts && assessment.hard_conflicts.length) {
        summary.appendChild(buildIssueList('硬冲突（必须解决，否则不能提交）', assessment.hard_conflicts, 'issue-error'));
      }
      if (fv.missing_fields && fv.missing_fields.length) {
        var missingBox = el('div', { class: 'issue-box issue-warn' });
        missingBox.appendChild(el('div', { class: 'issue-title' }, '未完成的必填项（' + fv.missing_fields.length + '）'));
        groupIssuesByStep(fv).forEach(function (group) {
          var stepDef = (meta.steps || [])[group.step - 1];
          var grp = el('div', { class: 'missing-group' });
          grp.appendChild(el('div', { class: 'missing-step-title' }, '第 ' + group.step + ' 步 · ' + (stepDef ? stepDef.title : '')));
          var chips = el('div', { class: 'chip-list' });
          group.fields.forEach(function (path) {
            chips.appendChild(el('button', { type: 'button', class: 'chip', title: path }, fieldLabel(path)));
            chips.lastChild.addEventListener('click', function () { goToStep(group.step); });
          });
          grp.appendChild(chips);
          missingBox.appendChild(grp);
        });
        summary.appendChild(missingBox);
      }
      var eb = errorsBox('格式校验错误', fv.errors);
      if (eb) summary.appendChild(eb);
      if (assessment.required_confirmations && assessment.required_confirmations.length) {
        summary.appendChild(buildIssueList('待确认事项', assessment.required_confirmations, 'issue-info'));
      }
      if (assessment.warnings && assessment.warnings.length) {
        summary.appendChild(buildIssueList('风险提示', assessment.warnings, 'issue-warn'));
      }
      if (assessment.unknown_fields && assessment.unknown_fields.length) {
        var unk = el('div', { class: 'issue-box issue-info' });
        unk.appendChild(el('div', { class: 'issue-title' }, '标记为“不确定 / 未填写”的字段（' + assessment.unknown_fields.length + '）'));
        unk.appendChild(el('div', { class: 'muted small' }, assessment.unknown_fields.map(fieldLabel).join('、')));
        summary.appendChild(unk);
      }
      var stepsBox = el('div', { class: 'step-overview' });
      (fv.step_results || []).forEach(function (sr) {
        var row = el('div', { class: 'step-overview-row' });
        row.appendChild(el('span', { class: 'step-overview-title' }, '第 ' + sr.step + ' 步 · ' + (sr.title || ((meta.steps || [])[sr.step - 1] || {}).title || '')));
        row.appendChild(el('span', { class: 'badge ' + stepBadgeClass(sr.status) }, stepStatusLabel(sr.status)));
        var detail = sr.status === 'complete' ? '必填项已完成' : ('待处理：' + ((sr.missing_fields || []).length) + ' 项缺失，' + ((sr.errors || []).length) + ' 项错误');
        row.appendChild(el('span', { class: 'muted small' }, detail));
        if (sr.step <= 7 && sr.status !== 'complete') {
          var goBtn = button('去修改', function () { goToStep(sr.step); }, { variant: 'ghost', extra: 'btn-small' });
          row.appendChild(goBtn);
        }
        stepsBox.appendChild(row);
      });
      summary.appendChild(stepsBox);
    }
    content.appendChild(summary);
    content.appendChild(buildInputSummary());

    // ---- envelope: assumptions + confidence --------------------------
    var env = meta.envelope || {};
    var envBox = el('div', { class: 'card envelope-card' });
    envBox.appendChild(el('h3', {}, '补充说明与置信度'));
    if (env.confidence) {
      var cSel = el('select', { class: 'input' });
      cSel.appendChild(el('option', { value: '' }, '未选择（默认按“中”处理）'));
      (env.confidence.options || []).forEach(function (o) {
        cSel.appendChild(el('option', { value: String(o.value) }, o.label || o.value));
      });
      cSel.value = state.data.confidence || '';
      cSel.addEventListener('change', function () {
        if (!cSel.value) delete state.data.confidence;
        else state.data.confidence = cSel.value;
        afterEdit({ envelope: true, changedPath: 'confidence' });
      });
      var cField = el('div', { class: 'field' });
      cField.appendChild(el('div', { class: 'field-head' }, el('span', { class: 'field-label' }, env.confidence.label || '置信度')));
      if (env.confidence.hint) cField.appendChild(el('p', { class: 'field-hint' }, env.confidence.hint));
      cField.appendChild(cSel);
      envBox.appendChild(cField);
    }
    if (env.assumptions) {
      var lines = Array.isArray(state.data.assumptions) ? state.data.assumptions : [];
      var ta = el('textarea', { class: 'input textarea', rows: 4, placeholder: '每行一条补充假设' });
      ta.value = lines.join('\n');
      var aField = el('div', { class: 'field' });
      aField.appendChild(el('div', { class: 'field-head' }, el('span', { class: 'field-label' }, env.assumptions.label || '补充假设')));
      if (env.assumptions.hint) aField.appendChild(el('p', { class: 'field-hint' }, env.assumptions.hint));
      aField.appendChild(ta);
      var aErr = el('div', { class: 'field-error-slot' });
      aField.appendChild(aErr);
      var refreshAssumptionErr = function () {
        clearNode(aErr);
        if (state.localErrors['envelope.assumptions']) aErr.appendChild(el('div', { class: 'field-error' }, state.localErrors['envelope.assumptions']));
      };
      ta.addEventListener('input', function () {
        var parts = ta.value.split('\n').map(function (s) { return s.trim(); }).filter(function (s) { return s.length > 0; });
        var errs = [];
        if (env.assumptions.max_items && parts.length > env.assumptions.max_items) errs.push('最多 ' + env.assumptions.max_items + ' 条');
        if (env.assumptions.max_length && parts.some(function (s) { return s.length > env.assumptions.max_length; })) errs.push('每条不超过 ' + env.assumptions.max_length + ' 字');
        if (errs.length) {
          state.localErrors['envelope.assumptions'] = errs.join('；');
          refreshAssumptionErr();
          state.dirty = true;
          state.saveStatus = 'dirty';
          updateSaveBadge();
          return;
        }
        delete state.localErrors['envelope.assumptions'];
        refreshAssumptionErr();
        if (parts.length) state.data.assumptions = parts;
        else delete state.data.assumptions;
        afterEdit({ envelope: true, changedPath: 'assumptions' });
      });
      aErr.classList.toggle('has-error', false);
      envBox.appendChild(aField);
    }
    content.appendChild(envBox);

    // ---- actions -----------------------------------------------------
    var current = isCurrentSubmission();
    var actions = el('div', { class: 'final-actions' });
    actions.appendChild(button('重新校验', function () { revalidateFinal(); }, { variant: 'secondary', disabled: state.busy }));
    var submitDisabled = state.busy || current || !fv || !fv.can_submit || hasLocalErrors();
    var submitLabel = state.busy ? '处理中…' : (current ? '已提交（当前结果有效）' : (state.draft.status === 'submitted' ? '重新提交并生成新快照' : '提交并生成方案'));
    actions.appendChild(button(submitLabel, function () { submitDraft(); }, { variant: 'primary', extra: 'btn-large', disabled: submitDisabled }));
    if (fv && !fv.can_submit && !current) actions.appendChild(el('span', { class: 'muted small' }, '校验通过后才能提交。'));
    content.appendChild(actions);

    // ---- result ------------------------------------------------------
    if (state.resultError) {
      content.appendChild(buildErrorBox(state.resultError));
    }
    if (state.result) {
      content.appendChild(buildResultSection(state.result));
      content.appendChild(buildStage6ReportSection(state.result));
      if (state.result.workload_profile) content.appendChild(buildWorkloadSection(state.result.workload_profile));
    } else if (state.draft.submission) {
      content.appendChild(el('p', { class: 'muted' }, '未获取到已提交结果，提交后将在此展示推荐方案与负载估算。'));
    }
    return content;
  }

  async function revalidateFinal() {
    if (state.busy) return;
    if (hasLocalErrors()) {
      state.message = { type: 'error', text: '有输入未通过本地校验，请先修正。' };
      render();
      return;
    }
    state.busy = true;
    render();
    await flushSave();
    await refreshFinalValidation();
    await loadExistingResult();
    state.busy = false;
    render();
  }

  // --------------------------------------------------------------------
  // Result rendering
  // --------------------------------------------------------------------
  function fmtNumber(n) {
    if (n === null || n === undefined) return '—';
    if (typeof n !== 'number' || !Number.isFinite(n)) return String(n);
    if (Math.abs(n) >= 1000) {
      try { return n.toLocaleString('zh-CN', { maximumFractionDigits: 2 }); } catch (e) { return String(n); }
    }
    return String(Math.round(n * 100) / 100);
  }

  function unitSuffix(unit) {
    if (!unit) return '';
    var table = (meta.labels && meta.labels.unit) || {};
    if (table[unit]) return ' ' + table[unit];
    return ' ' + unit;
  }

  function fmtRange(range) {
    if (!range || typeof range !== 'object') return null;
    var hasL = range.lower !== null && range.lower !== undefined;
    var hasU = range.upper !== null && range.upper !== undefined;
    if (!hasL && !hasU) return null;
    if (hasL && hasU && range.lower === range.upper && range.lower_inclusive !== false && range.upper_inclusive !== false) return fmtNumber(range.lower);
    var lb = hasL ? (range.lower_inclusive === false ? '(' : '[') : '(';
    var ub = hasU ? (range.upper_inclusive === false ? ')' : ']') : ')';
    return lb + (hasL ? fmtNumber(range.lower) : '—') + ', ' + (hasU ? fmtNumber(range.upper) : '—') + ub;
  }

  function estimateText(est) {
    if (est === null || est === undefined) return '—';
    if (typeof est !== 'object') return String(est);
    if (est.value_status === 'unknown' || !est.value_range) {
      var unk = '不确定';
      if (est.unit) unk += '（单位：' + est.unit + '）';
      return unk;
    }
    var r = est.value_range;
    var hasL = r.lower !== null && r.lower !== undefined;
    var hasU = r.upper !== null && r.upper !== undefined;
    if (hasL && hasU && r.lower === r.upper) return fmtNumber(r.lower) + unitSuffix(est.unit);
    var text = fmtRange(r) || '—';
    return text + unitSuffix(est.unit);
  }

  function securityNumberText(value, unit) {
    if (value === null || value === undefined) return '不确定';
    return fmtNumber(value) + unitSuffix(unit);
  }

  function buildDetails(title, contentNode, open) {
    var d = el('details', { class: 'sub-block' });
    if (open) d.setAttribute('open', 'open');
    d.appendChild(el('summary', {}, title));
    if (contentNode) d.appendChild(contentNode);
    return d;
  }

  function buildRiskList(risks) {
    if (!risks || !risks.length) return null;
    var box = el('div', { class: 'risk-list' });
    risks.forEach(function (r) {
      var item = el('div', { class: 'risk-item' });
      item.appendChild(el('div', { class: 'risk-title' }, (r.risk_code ? '[' + r.risk_code + '] ' : '') + (r.summary || '')));
      if (r.description) item.appendChild(el('div', { class: 'risk-desc' }, r.description));
      if (r.impact) item.appendChild(el('div', { class: 'risk-meta' }, '影响：' + r.impact));
      if (r.mitigation) item.appendChild(el('div', { class: 'risk-meta' }, '缓解：' + r.mitigation));
      if (Array.isArray(r.field_paths) && r.field_paths.length) item.appendChild(el('div', { class: 'risk-meta' }, '相关字段：' + r.field_paths.map(fieldLabel).join('、')));
      box.appendChild(item);
    });
    return box;
  }

  function buildCostBlock(cost) {
    var box = el('div', { class: 'cost-block' });
    box.appendChild(el('h5', {}, '成本估算'));
    if (!cost || typeof cost !== 'object') {
      box.appendChild(el('p', { class: 'muted' }, '未提供成本信息。'));
      return box;
    }
    if (cost.status === 'unknown') {
      box.appendChild(el('div', { class: 'cost-unknown' }, '成本未估算（状态：unknown）。当前未接入正式成本数据，不展示金额，也不表示零成本。'));
      if (cost.assumptions && cost.assumptions.length) box.appendChild(buildBulletList('成本假设', cost.assumptions));
      if (cost.notes && cost.notes.length) box.appendChild(buildBulletList('说明', cost.notes));
      return box;
    }
    var currency = cost.currency || {};
    var curLabel = currency.code === 'OTHER' ? (currency.other_text || '其他币种') : (currency.code || '');
    var moneyText = function (m) {
      if (!m || typeof m !== 'object' || !m.amount) return '—';
      var amt = m.amount;
      if (amt.value_status === 'unknown') return '不确定';
      var r = fmtRange(amt);
      if (!r) return '—';
      return r + (curLabel ? ' ' + curLabel : '');
    };
    box.appendChild(el('div', { class: 'cost-line' }, '一次性建设成本：' + moneyText(cost.one_time)));
    box.appendChild(el('div', { class: 'cost-line' }, '月度运行成本：' + moneyText(cost.monthly)));
    box.appendChild(el('div', { class: 'muted small' }, '状态：' + (cost.status === 'estimated' ? '估算值' : '实测值') + ' · 地区：' + (cost.region || '—') + ' · 税务口径：' + (cost.tax_basis || '—')));
    if (cost.assumptions && cost.assumptions.length) box.appendChild(buildBulletList('成本假设', cost.assumptions));
    if (cost.notes && cost.notes.length) box.appendChild(buildBulletList('说明', cost.notes));
    return box;
  }

  function buildResourceReqList(reqs) {
    if (!reqs || !reqs.length) return null;
    var box = el('div', { class: 'resource-block' });
    box.appendChild(el('h5', {}, '资源需求'));
    var ul = el('ul', { class: 'bullet-list' });
    reqs.forEach(function (r) {
      var text = (r.description || r.resource_type || '资源') + '：';
      if (r.value_status === 'known' && r.value !== null && r.value !== undefined) text += securityNumberText(r.value, r.unit);
      else text += '不确定' + (r.unit ? '（单位：' + r.unit + '）' : '');
      if (r.basis) text += '（依据：' + r.basis + '）';
      ul.appendChild(el('li', {}, text));
    });
    box.appendChild(ul);
    return box;
  }

  function buildComponentsBlock(components) {
    if (!components || !components.length) return null;
    var box = el('div', { class: 'component-block' });
    components.forEach(function (c) {
      var row = el('div', { class: 'component-row' });
      row.appendChild(el('div', { class: 'component-name' }, (c.component_name || c.component_id || '组件') + (c.quantity ? ' × ' + c.quantity : '')));
      row.appendChild(el('div', { class: 'component-role' }, (c.component_type ? '[' + c.component_type + '] ' : '') + (c.role || '')));
      if (c.configuration && typeof c.configuration === 'object' && Object.keys(c.configuration).length) {
        row.appendChild(el('pre', { class: 'json-preview small' }, JSON.stringify(c.configuration, null, 2)));
      }
      box.appendChild(row);
    });
    return box;
  }

  function buildTierCard(tierResult) {
    var card = el('div', { class: 'tier-card tier-' + tierResult.tier });
    var head = el('div', { class: 'tier-head' });
    head.appendChild(el('h4', {}, tierName(tierResult.tier)));
    var generated = tierResult.status === 'generated' && tierResult.solution;
    head.appendChild(el('span', { class: 'badge ' + (generated ? 'badge-ok' : 'badge-muted') }, tierStatusLabel(tierResult.status)));
    card.appendChild(head);
    if (!generated) {
      if (tierResult.not_generated_reason) card.appendChild(el('p', { class: 'tier-reason' }, '未生成原因：' + tierResult.not_generated_reason));
      var unlock = buildBulletList('解除条件', tierResult.unlock_conditions);
      if (unlock) card.appendChild(unlock);
      return card;
    }
    var sol = tierResult.solution;
    if (sol.summary) card.appendChild(el('p', { class: 'tier-summary' }, sol.summary));
    var metaBits = [];
    if (sol.architecture_template_id) metaBits.push('架构模板：' + sol.architecture_template_id + (sol.architecture_template_version ? '（v' + sol.architecture_template_version + '）' : ''));
    if (sol.confidence) metaBits.push('置信度：' + confidenceLabel(sol.confidence));
    if (sol.quality_gate && typeof sol.quality_gate === 'object') {
      var qg = sol.quality_gate;
      metaBits.push('质量门槛：' + (qg.gate_id || '—') + (qg.gate_version ? '（v' + qg.gate_version + '）' : '') + ' / ' + (qg.verdict || '—'));
    }
    if (metaBits.length) card.appendChild(el('div', { class: 'tier-meta' }, metaBits.join(' · ')));
    var comps = buildComponentsBlock(sol.components);
    if (comps) card.appendChild(buildDetails('组件清单（' + sol.components.length + '）', comps));
    var res = buildResourceReqList(sol.resource_requirements);
    if (res) card.appendChild(res);
    card.appendChild(buildCostBlock(sol.cost_estimate));
    var rationale = buildBulletList('选择理由', sol.rationale);
    if (rationale) card.appendChild(rationale);
    if (sol.risks && sol.risks.length) {
      var rBox = el('div', { class: 'tier-risks' });
      rBox.appendChild(el('h5', {}, '风险'));
      rBox.appendChild(buildRiskList(sol.risks));
      card.appendChild(rBox);
    }
    var assumptions = buildBulletList('假设', sol.assumptions);
    if (assumptions) card.appendChild(assumptions);
    return card;
  }

  function buildExcludedOptions(excluded) {
    if (!excluded || !excluded.length) return null;
    var box = el('div', {});
    var table = el('table', { class: 'data-table' });
    var thead = el('thead', {}, el('tr', {},
      el('th', {}, '候选'), el('th', {}, '原因代码'), el('th', {}, '说明'), el('th', {}, '规则'), el('th', {}, '适用档位')));
    table.appendChild(thead);
    var tbody = el('tbody', {});
    excluded.forEach(function (e) {
      var cand = e.candidate || {};
      var tr = el('tr', {});
      tr.appendChild(el('td', {}, (cand.candidate_name || cand.candidate_id || '—') + (cand.candidate_type ? '（' + cand.candidate_type + '）' : '')));
      tr.appendChild(el('td', {}, e.reason_code || '—'));
      tr.appendChild(el('td', {}, e.message || '—'));
      tr.appendChild(el('td', {}, (e.rule_id || '—') + (e.rule_version ? ' v' + e.rule_version : '')));
      tr.appendChild(el('td', {}, Array.isArray(e.tier_scope) ? e.tier_scope.map(tierName).join('、') : '—'));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    box.appendChild(table);
    return box;
  }

  function buildReferenceTable(references) {
    if (!references || typeof references !== 'object') return null;
    var rows = [
      ['输入 trace_id', references.input_trace_id],
      ['输入快照 ID', references.input_snapshot_id],
      ['规则快照 ID', references.rule_snapshot_id],
      ['目录快照 ID', references.catalog_snapshot_id],
      ['计算快照 ID', references.calculation_snapshot_id],
      ['规则集', (references.rule_set_id || '—') + (references.rule_set_version ? '（v' + references.rule_set_version + '）' : '')]
    ];
    return buildKvTable(rows);
  }

  function buildResultSection(result) {
    var section = el('section', { class: 'result-section' });
    var rec = result.recommendation;
    var sub = state.draft && state.draft.submission;
    var stale = result.state === 'stale' || result.stale === true ||
      (state.draft && state.draft.status !== 'submitted') ||
      (sub && sub.stale === true) || state.dirty;
    section.appendChild(el('h2', { class: 'section-title' }, '生成结果'));
    if (stale) {
      section.appendChild(el('div', { class: 'banner banner-warn' },
        staleReasonText(result.stale_reason || (sub && sub.stale_reason)) + '，下面展示的是旧快照（' + (result.snapshot_trace_id || '—') + '）的旧推荐，已过期，仅供追溯；重新提交后会生成新快照与新推荐。'));
    }
    var traceBox = el('div', { class: 'card trace-card' });
    traceBox.appendChild(buildKvTable([
      ['快照 trace_id', result.snapshot_trace_id || '—'],
      ['输入快照 ID', result.snapshot_input_id || '—'],
      ['推荐 ID', result.recommendation_id || '—'],
      ['快照对应草稿版本', result.snapshot_draft_revision !== null && result.snapshot_draft_revision !== undefined ? '第 ' + result.snapshot_draft_revision + ' 版' : (result.draft_revision !== null && result.draft_revision !== undefined ? '第 ' + result.draft_revision + ' 版' : '—')],
      ['快照时间', (result.snapshot && (result.snapshot.saved_at || result.snapshot.created_at)) || '—']
    ]));
    section.appendChild(traceBox);
    if (!rec) {
      section.appendChild(el('div', { class: 'banner banner-error' }, '结果中没有推荐内容。'));
      return section;
    }
    var statusText = (meta.labels.recommendation_status || {})[rec.status] || rec.status || '—';
    var statusCls = rec.status === 'recommended' ? 'badge-ok' : (rec.status === 'partial' ? 'badge-warn' : 'badge-error');
    var header = el('div', { class: 'result-header' });
    header.appendChild(el('h3', {}, '推荐结果'));
    header.appendChild(el('span', { class: 'badge ' + statusCls }, statusText));
    if (rec.confidence) header.appendChild(el('span', { class: 'badge badge-muted' }, '置信度：' + confidenceLabel(rec.confidence)));
    section.appendChild(header);

    if (rec.no_solution) {
      var ns = rec.no_solution;
      var box = el('div', { class: 'no-solution issue-box issue-error' });
      box.appendChild(el('h4', {}, '无合适方案'));
      if (ns.summary) box.appendChild(el('p', {}, ns.summary));
      var reasons = (ns.reasons || []).map(function (r) { return r && r.message ? r.message : textOf(r); });
      var reasonsBlock = buildBulletList('原因', reasons);
      if (reasonsBlock) box.appendChild(reasonsBlock);
      var unmet = buildBulletList('未满足的条件', ns.unmet_conditions);
      if (unmet) box.appendChild(unmet);
      var unlock = buildBulletList('解除条件', ns.unlock_conditions);
      if (unlock) box.appendChild(unlock);
      if (ns.missing_information && ns.missing_information.length) box.appendChild(buildIssueList('缺失信息', ns.missing_information, 'issue-info'));
      var codes = buildBulletList('阻塞冲突代码', ns.blocking_conflict_codes);
      if (codes) box.appendChild(codes);
      section.appendChild(box);
    }

    if (Array.isArray(rec.tiers) && rec.tiers.length) {
      var sorted = rec.tiers.slice().sort(function (a, b) {
        var ia = TIER_ORDER.indexOf(a.tier);
        var ib = TIER_ORDER.indexOf(b.tier);
        return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
      });
      var tiersBox = el('div', { class: 'tiers-grid' });
      sorted.forEach(function (tr) { tiersBox.appendChild(buildTierCard(tr)); });
      section.appendChild(tiersBox);
    }

    if (rec.required_confirmations && rec.required_confirmations.length) {
      section.appendChild(buildIssueList('待确认事项', rec.required_confirmations, 'issue-info'));
    }
    if (rec.missing_information && rec.missing_information.length) {
      section.appendChild(buildIssueList('缺失信息', rec.missing_information, 'issue-info'));
    }
    if (rec.warnings && rec.warnings.length) {
      section.appendChild(buildIssueList('警告', rec.warnings, 'issue-warn'));
    }
    var recRisks = buildRiskList(rec.risks);
    if (recRisks) {
      var globalRisks = el('div', { class: 'card' });
      globalRisks.appendChild(el('h4', {}, '全局风险'));
      globalRisks.appendChild(recRisks);
      section.appendChild(globalRisks);
    }
    var gAssumptions = buildBulletList('补充假设', rec.assumptions);
    if (gAssumptions) {
      var gBox = el('div', { class: 'card' });
      gBox.appendChild(el('h4', {}, '补充假设'));
      var inner = buildBulletList(null, rec.assumptions);
      if (inner) gBox.appendChild(inner);
      section.appendChild(gBox);
    }
    var excluded = buildExcludedOptions(rec.excluded_options);
    if (excluded) section.appendChild(buildDetails('被排除的候选（' + rec.excluded_options.length + '）', excluded));
    var refs = buildReferenceTable(rec.references);
    if (refs) section.appendChild(buildDetails('可追溯引用', refs));
    return section;
  }

  // --------------------------------------------------------------------
  // Stage 6 report: tier comparison, cost ranges, soft scores, provenance
  // --------------------------------------------------------------------
  var STAGE6_DIMENSION_LABELS = {
    quality: '质量',
    cost: '成本',
    latency: '延迟',
    ops_simplicity: '运维简易性'
  };

  var STAGE6_DEPLOYMENT_LABELS = {
    external_api: '外部 API 服务',
    single_node: '单机私有化部署',
    hybrid_split: '混合部署（本地与外部拆分）',
    distributed_cluster: '分布式私有化部署'
  };

  var STAGE6_REPORT_STATUS_LABELS = {
    complete: '完整生成',
    partial_with_rationale: '部分生成（附原因）',
    no_solution: '无合适方案',
    blocked_by_hard_conflict: '被硬冲突阻塞',
    recommended: '已生成推荐',
    partial: '部分方案已生成',
    no_suitable_solution: '无合适方案'
  };

  var STAGE6_CONFIRMATION_STATUS_LABELS = {
    pending: '待确认',
    confirmed: '已确认',
    declined: '已拒绝 / 不采用'
  };

  var STAGE6_COST_CATEGORY_LABELS = {
    document_ingestion: '文档导入',
    incremental_update: '增量更新',
    vector_index_storage: '向量与索引存储',
    retrieval_rerank_compute: '检索 / 重排计算',
    generation_inference: '生成推理',
    server_depreciation: '服务器折旧',
    power_and_hosting: '电力与托管',
    network: '网络',
    monitoring_and_evaluation: '监控与评估',
    manual_review: '人工复核',
    other: '其他'
  };

  var STAGE6_COST_PERIODS = [
    { key: 'one_time', label: '一次性建设成本' },
    { key: 'monthly', label: '月度运行成本' },
    { key: 'annual', label: '年度成本' },
    { key: 'unit_task', label: '单位任务成本' }
  ];

  var STAGE6_BUDGET_PERIOD_LABELS = {
    one_time: '一次性',
    monthly: '月度',
    annual: '年度'
  };

  var STAGE6_BUDGET_STATUS_LABELS = {
    within: '已满足（within）',
    exceeds: '超出预算（exceeds）',
    crosses: '区间跨界、未证明满足（crosses）',
    cost_unknown: '成本未估算，无法判定（cost_unknown）',
    budget_unknown: '预算未知，无法判定（budget_unknown）'
  };

  function reportStatusLabel(status) {
    return STAGE6_REPORT_STATUS_LABELS[status] || status || '未知（unknown）';
  }

  function dimensionLabel(value) {
    return STAGE6_DIMENSION_LABELS[value] || value || '未提供维度';
  }

  function costCategoryLabel(value) {
    return STAGE6_COST_CATEGORY_LABELS[value] || value || '未提供类别';
  }

  function stage6StaleReasonText(reason) {
    var map = {
      newer_input_snapshot_available: '已有更新的输入快照',
      superseded_by_newer_report: '已被更新的报告替代',
      superseded_by_newer_input: '已被更新的输入版本替代'
    };
    return map[reason] || reason || '报告已过期（stale）';
  }

  function currencyLabel(currency) {
    if (!currency || typeof currency !== 'object') return '';
    if (currency.code === 'OTHER') return currency.other_text || '其他币种';
    return currency.code || '';
  }

  function stage6MoneyRangeKnown(range) {
    if (!range || typeof range !== 'object') return false;
    if (range.value_status === 'unknown') return false;
    var hasL = range.lower !== null && range.lower !== undefined;
    var hasU = range.upper !== null && range.upper !== undefined;
    return hasL || hasU;
  }

  function stage6MoneyText(range, fallbackCurrency) {
    if (!stage6MoneyRangeKnown(range)) return '未估算（unknown）';
    var text = fmtRange(range);
    if (!text) return '未估算（unknown）';
    var cur = currencyLabel(range.currency || fallbackCurrency);
    return text + (cur ? ' ' + cur : '（币种未声明）');
  }

  function stage6QuantityText(quantity) {
    if (!quantity || typeof quantity !== 'object' || quantity.value_status === 'unknown' || quantity.value === null || quantity.value === undefined) {
      return '未知（unknown，不按 0 计）';
    }
    return fmtNumber(quantity.value) + (quantity.unit ? ' ' + quantity.unit : '');
  }

  function stage6CostPeriodRange(cost, key) {
    if (!cost || typeof cost !== 'object') return null;
    if (key === 'one_time') return cost.one_time && cost.one_time.amount ? cost.one_time.amount : null;
    if (key === 'monthly') return cost.monthly && cost.monthly.amount ? cost.monthly.amount : null;
    if (key === 'annual') return cost.annual || null;
    if (key === 'unit_task') return cost.unit_task || null;
    if (key === 'unit_request') return cost.unit_request || null;
    return null;
  }

  function stage6CostPeriodText(cost, key, fallbackCurrency) {
    if (key === 'unit_request') return stage6UnitRequestText(cost);
    var range = stage6CostPeriodRange(cost, key);
    if (!range && key === 'annual') return '未估算（unknown；未提供年度聚合）';
    if (!range && key === 'unit_task') return '未估算（unknown；未提供每月成功任务量输入）';
    return stage6MoneyText(range, fallbackCurrency || (cost && cost.currency));
  }

  function stage6UnitRequestText(cost) {
    if (!cost || typeof cost !== 'object') return '未估算（unknown；缺少每月请求量输入）';
    var range = cost.unit_request;
    if (!stage6MoneyRangeKnown(range)) return '未估算（unknown；缺少每月请求量输入）';
    return stage6MoneyText(range, cost.currency);
  }

  function stage6CostQuantityRangeText(quantity) {
    if (!quantity || typeof quantity !== 'object' || quantity.value_status === 'unknown') {
      return '未知（unknown，不按 0 计）';
    }
    var lower = quantity.lower;
    var upper = quantity.upper;
    if (lower === null || lower === undefined || upper === null || upper === undefined) {
      return '未知（unknown，不按 0 计）';
    }
    var rangeText = fmtNumber(lower) === fmtNumber(upper)
      ? fmtNumber(lower)
      : '[' + fmtNumber(lower) + ', ' + fmtNumber(upper) + ']';
    return rangeText + (quantity.unit ? ' ' + quantity.unit : '（单位未声明）');
  }

  function buildStage6UnitRequestBasis(basis) {
    var box = el('div', { class: 'muted small stage6-unit-request-basis' });
    if (!basis || typeof basis !== 'object') {
      box.appendChild(el('div', {}, '单位请求口径（每月请求量）：未知（unknown；缺少每月请求量输入，不按 0 计）'));
      return box;
    }
    box.appendChild(el('div', {}, '单位请求口径（每月请求量）：' + stage6CostQuantityRangeText(basis)));
    if (basis.basis) box.appendChild(el('div', {}, '口径依据：' + basis.basis));
    return box;
  }

  function stage6BudgetPeriodLabel(period) {
    return STAGE6_BUDGET_PERIOD_LABELS[period] || period || '未提供口径（未知）';
  }

  function stage6BudgetStatusLabel(status) {
    return STAGE6_BUDGET_STATUS_LABELS[status] || ('未知状态（unknown；' + (status || '未提供') + '）');
  }

  function stage6BudgetSatisfiedText(assessment) {
    if (!assessment || assessment.satisfied === null || assessment.satisfied === undefined) {
      return '未知（unknown，不视为满足）';
    }
    if (assessment.satisfied === true) return '已满足（satisfied）';
    return '未证明满足（not satisfied；unknown 不视为 0 或满足）';
  }

  function stage6BudgetOverspendText(assessment) {
    if (!assessment || assessment.overspend_risk === null || assessment.overspend_risk === undefined) {
      return '未知（unknown）';
    }
    return assessment.overspend_risk === true ? '有超支风险（overspend_risk）' : '未标记超支风险';
  }

  function buildStage6BudgetAssessmentBlock(cost) {
    if (!cost || !Array.isArray(cost.budget_assessments) || !cost.budget_assessments.length) return null;
    var box = el('div', { class: 'stage6-budget-block' });
    box.appendChild(el('h5', {}, '企业预算判定（硬上限 / 软目标）'));
    box.appendChild(el('div', { class: 'muted small stage6-budget-hint' },
      '硬上限仅在成本区间上界明确不超过预算下界时才算已满足；软目标保留方案并标注超支风险；unknown 保持未知，不视为满足、不按 0 计。'));
    var table = el('table', { class: 'data-table stage6-budget-table' });
    table.appendChild(el('thead', {}, el('tr', {},
      el('th', {}, '预算'), el('th', {}, '口径'), el('th', {}, '类型'),
      el('th', {}, '预算区间'), el('th', {}, '成本区间'), el('th', {}, '判定'),
      el('th', {}, '满足情况'), el('th', {}, '超支风险'), el('th', {}, '说明'))));
    var tbody = el('tbody', {});
    cost.budget_assessments.forEach(function (assessment) {
      var item = assessment || {};
      var tr = el('tr', {});
      tr.appendChild(el('td', {}, item.name || '未命名预算（未知）'));
      tr.appendChild(el('td', {}, stage6BudgetPeriodLabel(item.period)));
      tr.appendChild(el('td', {}, item.is_hard_cap === true
        ? '硬上限（hard cap）'
        : (item.is_hard_cap === false ? '软目标（soft target）' : '未知（unknown）')));
      tr.appendChild(el('td', {}, stage6MoneyText(item.budget, cost.currency)));
      tr.appendChild(el('td', {}, stage6MoneyText(item.cost, cost.currency)));
      tr.appendChild(el('td', {}, stage6BudgetStatusLabel(item.status)));
      tr.appendChild(el('td', {}, stage6BudgetSatisfiedText(item)));
      tr.appendChild(el('td', {}, stage6BudgetOverspendText(item)));
      tr.appendChild(el('td', {}, item.message || '未提供说明（未知）'));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    box.appendChild(el('div', { class: 'table-scroll' }, table));
    return box;
  }

  function stage6CostCoverage(cost) {
    var unknownPeriods = [];
    var unknownItems = [];
    if (!cost || typeof cost !== 'object') {
      unknownPeriods = STAGE6_COST_PERIODS.map(function (p) { return p.label; });
      return { level: 'unknown', label: '未估算（unknown）', unknownPeriods: unknownPeriods, unknownItems: unknownItems };
    }
    STAGE6_COST_PERIODS.forEach(function (p) {
      if (!stage6MoneyRangeKnown(stage6CostPeriodRange(cost, p.key))) unknownPeriods.push(p.label);
    });
    (cost.cost_items || []).forEach(function (item) {
      if (!stage6MoneyRangeKnown(item && item.amount)) {
        unknownItems.push((item && (item.label || item.item_id)) || '未命名成本项');
      }
    });
    if (cost.status === 'unknown') {
      return { level: 'unknown', label: '未估算（unknown）', unknownPeriods: unknownPeriods, unknownItems: unknownItems };
    }
    if (unknownPeriods.length || unknownItems.length) {
      return { level: 'partial', label: '部分可计算（partial）', unknownPeriods: unknownPeriods, unknownItems: unknownItems };
    }
    if (cost.status === 'measured') {
      return { level: 'known', label: '已实测（measured）', unknownPeriods: unknownPeriods, unknownItems: unknownItems };
    }
    return { level: 'known', label: '已估算（estimated）', unknownPeriods: unknownPeriods, unknownItems: unknownItems };
  }

  function stage6CostUnknownTexts(cost) {
    var out = [];
    if (!cost || typeof cost !== 'object') return ['未提供成本信息（未估算 unknown）'];
    STAGE6_COST_PERIODS.forEach(function (p) {
      if (!stage6MoneyRangeKnown(stage6CostPeriodRange(cost, p.key))) {
        out.push('成本周期「' + p.label + '」：未估算（unknown）');
      }
    });
    if (!stage6MoneyRangeKnown(cost.unit_request)) {
      out.push('成本周期「单位请求成本」：未估算（unknown；缺少每月请求量输入）');
    }
    (cost.cost_items || []).forEach(function (item) {
      if (!stage6MoneyRangeKnown(item && item.amount)) {
        out.push('成本明细「' + ((item && (item.label || item.item_id)) || '未命名成本项') + '」：未估算（unknown）' + (item && item.basis ? '；原因/依据：' + item.basis : ''));
      }
    });
    return out;
  }

  function uniqueTexts(items) {
    var seen = {};
    var out = [];
    (items || []).forEach(function (item) {
      var key = String(item);
      if (seen[key]) return;
      seen[key] = true;
      out.push(item);
    });
    return out;
  }

  function stage6DownloadHref(view, formatFlag, stale) {
    var base = '';
    if (view && view.downloads && typeof view.downloads[formatFlag] === 'string') base = view.downloads[formatFlag];
    var id = view && (view.report_id || (view.report && view.report.id));
    if (!base && id) base = '/api/v1/reports/' + encodeURIComponent(id) + '/download?format=' + formatFlag;
    if (!base) return '';
    if (stale) base += (base.indexOf('?') >= 0 ? '&' : '?') + 'allow_stale=true';
    return base;
  }

  function stage6ManifestHref(view, formatFlag) {
    var id = view && (view.report_id || (view.report && view.report.id));
    if (!id) return '';
    var base = '/api/v1/reports/' + encodeURIComponent(id) + '/manifest?format=' + formatFlag;
    var stale = arguments.length > 2 && arguments[2] === true;
    if (stale) base += '&allow_stale=true';
    return base;
  }

  function stage6DownloadLink(label, href) {
    if (!href) return null;
    var a = el('a', { class: 'btn btn-secondary btn-small', href: href }, label);
    a.setAttribute('download', '');
    return a;
  }

  function stage6Td(content) {
    var td = el('td', {});
    if (content instanceof Node) td.appendChild(content);
    else td.textContent = content === null || content === undefined || content === '' ? '未提供' : String(content);
    return td;
  }

  function stage6DeploymentText(solution) {
    var summary = (solution && solution.summary) || '';
    var match = summary.match(/部署形态\s*([A-Za-z0-9_]+)/);
    if (match && match[1]) {
      var label = STAGE6_DEPLOYMENT_LABELS[match[1]] || match[1];
      return label + '（' + match[1] + '）';
    }
    return '未知（方案摘要未声明部署形态）';
  }

  function stage6TierObjective(tier) {
    if (tier === 'economic') return '成本优先：成本与运维简易性';
    if (tier === 'balanced') return '均衡：按企业偏好加权的综合评分';
    if (tier === 'high_quality') return '质量优先：质量与能力完备度';
    return '未定义取舍目标（未知档位 ' + (tier || '—') + '）';
  }

  function stage6TierTradeoff(tierResult) {
    if (tierResult.status !== 'generated' || !tierResult.solution) {
      return '未生成方案：' + (tierResult.not_generated_reason || '未说明原因（未知）');
    }
    var sol = tierResult.solution;
    return stage6TierObjective(tierResult.tier) + '；' + (sol.summary || '未提供方案摘要（未知）');
  }

  function buildStage6UnitTaskBasis(basis) {
    var box = el('div', { class: 'muted small' });
    box.appendChild(el('div', {}, '单位任务口径：' + (basis.definition || '未提供定义（未知）')));
    box.appendChild(el('div', {}, '每月成功任务量：' + stage6QuantityText(basis.successful_tasks_per_month)));
    var assumptions = buildBulletList('单位任务假设', basis.assumptions);
    if (assumptions) box.appendChild(assumptions);
    var sources = buildBulletList('单位任务来源', basis.sources);
    if (sources) box.appendChild(sources);
    return box;
  }

  function buildStage6CostUnknownList(cost) {
    var texts = stage6CostUnknownTexts(cost);
    if (!texts.length) return null;
    var box = el('div', { class: 'issue-box issue-warn stage6-cost-unknown' });
    box.appendChild(el('div', { class: 'issue-title' }, '未估算 / 未知的成本项（' + texts.length + ' 项，不按 0 计）'));
    var ul = el('ul', { class: 'issue-list' });
    texts.forEach(function (text) { ul.appendChild(el('li', {}, text)); });
    box.appendChild(ul);
    return box;
  }

  function buildStage6CostBlock(cost) {
    var box = el('div', { class: 'cost-block stage6-cost-block' });
    box.appendChild(el('h5', {}, '成本区间（一次性 / 月度 / 年度 / 单位任务 / 单位请求）'));
    if (!cost || typeof cost !== 'object') {
      box.appendChild(el('div', { class: 'cost-unknown' }, '未提供成本信息：未估算（unknown），不展示金额，也不表示零成本。'));
      return box;
    }
    var coverage = stage6CostCoverage(cost);
    box.appendChild(el('div', { class: 'stage6-cost-head' },
      el('span', { class: 'stage6-flag' }, coverage.label),
      el('span', { class: 'muted small' }, '成本状态：' + (cost.status || 'unknown') + ' · 置信度：' + confidenceLabel(cost.confidence))));
    if (cost.status === 'unknown') {
      box.appendChild(el('div', { class: 'cost-unknown' }, '成本未估算（状态：unknown）。不展示金额，也不表示零成本。'));
    } else if (coverage.level === 'partial') {
      box.appendChild(el('div', { class: 'muted small' }, '部分周期或成本明细为未知：未估算项保持 unknown，不按 0 计；以下逐项标注。'));
    }
    STAGE6_COST_PERIODS.forEach(function (p) {
      box.appendChild(el('div', { class: 'cost-line' }, p.label + '：' + stage6CostPeriodText(cost, p.key, cost.currency)));
      if (p.key === 'unit_task' && cost.unit_task_basis) box.appendChild(buildStage6UnitTaskBasis(cost.unit_task_basis));
    });
    box.appendChild(el('div', { class: 'cost-line' }, '单位请求成本：' + stage6UnitRequestText(cost)));
    box.appendChild(buildStage6UnitRequestBasis(cost.unit_request_basis));
    var budgetBlock = buildStage6BudgetAssessmentBlock(cost);
    if (budgetBlock) box.appendChild(budgetBlock);
    var metaBits = [
      '价格快照：' + (cost.price_snapshot_id || '未提供'),
      '公式：' + (cost.formula_id || '未提供') + (cost.formula_version ? '@' + cost.formula_version : ''),
      '区域：' + (cost.region || '未提供'),
      '税务口径：' + (cost.tax_basis || '未提供'),
      '成本快照：' + (cost.cost_snapshot_id || '未提供')
    ];
    box.appendChild(el('div', { class: 'muted small' }, metaBits.join(' · ')));
    if (Array.isArray(cost.included_categories) && cost.included_categories.length) {
      box.appendChild(el('div', { class: 'muted small' }, '已包含类别：' + cost.included_categories.map(costCategoryLabel).join('、')));
    }
    if (Array.isArray(cost.excluded_categories) && cost.excluded_categories.length) {
      box.appendChild(el('div', { class: 'muted small' }, '未包含类别（未计费，不代表成本为 0）：' + cost.excluded_categories.map(costCategoryLabel).join('、')));
    }
    if (Array.isArray(cost.cost_items) && cost.cost_items.length) {
      var table = el('table', { class: 'data-table stage6-cost-table' });
      table.appendChild(el('thead', {}, el('tr', {},
        el('th', {}, '成本明细'), el('th', {}, '类别'), el('th', {}, '金额区间'), el('th', {}, '依据'),
        el('th', {}, '来源'), el('th', {}, '置信度'), el('th', {}, '公式'))));
      var tbody = el('tbody', {});
      cost.cost_items.forEach(function (item) {
        var tr = el('tr', {});
        tr.appendChild(el('td', {}, item.label || item.item_id || '未命名成本项'));
        tr.appendChild(el('td', {}, costCategoryLabel(item.category)));
        tr.appendChild(el('td', {}, stage6MoneyText(item.amount, cost.currency)));
        tr.appendChild(el('td', {}, item.basis || '未提供依据（未知）'));
        tr.appendChild(el('td', {}, Array.isArray(item.sources) && item.sources.length ? item.sources.join('；') : '未提供来源'));
        tr.appendChild(el('td', {}, confidenceLabel(item.confidence)));
        tr.appendChild(el('td', {}, item.formula_ref ? ((item.formula_ref.formula_id || '—') + (item.formula_ref.formula_version ? '@' + item.formula_ref.formula_version : '')) : '未提供'));
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      var itemsBox = el('div', {});
      itemsBox.appendChild(el('div', { class: 'table-scroll' }, table));
      box.appendChild(buildDetails('成本明细（' + cost.cost_items.length + ' 项，未知项不按 0 计）', itemsBox));
    } else {
      box.appendChild(el('div', { class: 'muted small' }, '成本明细：未提供（未知）。'));
    }
    var unknownList = buildStage6CostUnknownList(cost);
    if (unknownList) box.appendChild(unknownList);
    var assumptions = buildBulletList('成本假设', cost.assumptions);
    if (assumptions) box.appendChild(assumptions);
    var notes = buildBulletList('成本说明', cost.notes);
    if (notes) box.appendChild(notes);
    return box;
  }

  function stage6ScoreText(dimension) {
    if (!dimension || dimension.value_status === 'unknown' || dimension.score === null || dimension.score === undefined) {
      return '未知（unknown，不按 0 计）';
    }
    return fmtNumber(dimension.score) + ' / 1';
  }

  function stage6WeightedScoreText(profile) {
    if (!profile || profile.value_status === 'unknown' || profile.weighted_score === null || profile.weighted_score === undefined) {
      return '未知（unknown，不按 0 计）';
    }
    return fmtNumber(profile.weighted_score) + ' / 1';
  }

  function stage6PreferenceOrderText(order) {
    if (!Array.isArray(order) || !order.length) return '未记录（unknown 维度保持中性，不按 0 计）';
    return order.map(dimensionLabel).join(' > ');
  }

  function buildStage6SoftScoreBlock(profile) {
    var box = el('div', { class: 'stage6-score-block' });
    box.appendChild(el('h5', {}, '软评分（质量 / 成本 / 延迟 / 运维）'));
    if (!profile) {
      box.appendChild(el('div', { class: 'muted' }, '该方案暂无软评分（未提供评分档案）：评分保持未知（unknown），不按 0 分或默认最优处理。'));
      return box;
    }
    box.appendChild(el('div', { class: 'stage6-score-head' },
      el('span', { class: 'stage6-flag' }, '加权评分：' + stage6WeightedScoreText(profile)),
      el('span', { class: 'muted small' },
        '评分版本 ' + (profile.scoring_version || '—') +
        ' · 权重方案 ' + (profile.weight_scheme_id || '—') + (profile.weight_scheme_version ? ' v' + profile.weight_scheme_version : '') +
        ' · 置信度：' + confidenceLabel(profile.confidence))));
    box.appendChild(el('div', { class: 'muted small' },
      '企业偏好排序：' + stage6PreferenceOrderText(profile.preference_order) +
      '；unknown 维度保持中性，不按 0 计，也不默认最优。'));
    var table = el('table', { class: 'data-table stage6-score-table' });
    table.appendChild(el('thead', {}, el('tr', {},
      el('th', {}, '维度'), el('th', {}, '评分'), el('th', {}, '权重'), el('th', {}, '依据'),
      el('th', {}, '来源'), el('th', {}, '置信度'))));
    var tbody = el('tbody', {});
    (profile.dimensions || []).forEach(function (dim) {
      var tr = el('tr', {});
      tr.appendChild(el('td', {}, dimensionLabel(dim.dimension)));
      tr.appendChild(el('td', {}, stage6ScoreText(dim)));
      tr.appendChild(el('td', {}, dim.weight === null || dim.weight === undefined ? '未知（unknown）' : fmtNumber(dim.weight)));
      tr.appendChild(el('td', {}, dim.basis || '未提供依据（未知）'));
      tr.appendChild(el('td', {}, Array.isArray(dim.sources) && dim.sources.length ? dim.sources.join('；') : '未提供来源'));
      tr.appendChild(el('td', {}, confidenceLabel(dim.confidence)));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    if (profile.dimensions && profile.dimensions.length) {
      box.appendChild(el('div', { class: 'table-scroll' }, table));
    } else {
      box.appendChild(el('div', { class: 'muted' }, '未提供四维评分明细：各维度保持未知（unknown）。'));
    }
    var assumptions = buildBulletList('评分假设', profile.assumptions);
    if (assumptions) box.appendChild(assumptions);
    var notes = buildBulletList('评分说明', profile.notes);
    if (notes) box.appendChild(notes);
    return box;
  }

  function buildStage6TierCard(tierResult, profile) {
    var card = el('div', { class: 'tier-card stage6-tier-card tier-' + tierResult.tier });
    var head = el('div', { class: 'tier-head' });
    head.appendChild(el('h4', {}, tierName(tierResult.tier)));
    head.appendChild(el('span', { class: 'badge ' + (tierResult.status === 'generated' ? 'badge-muted' : 'badge-warn') }, tierStatusLabel(tierResult.status)));
    card.appendChild(head);
    var sol = tierResult.status === 'generated' ? tierResult.solution : null;
    if (!sol) {
      card.appendChild(el('p', { class: 'tier-reason' }, '未生成原因：' + (tierResult.not_generated_reason || '未提供未生成原因（未知）')));
      var unlock = buildBulletList('解除条件', tierResult.unlock_conditions);
      if (unlock) card.appendChild(unlock);
      card.appendChild(el('div', { class: 'cost-unknown' }, '该档位未生成方案：成本未估算（unknown），不显示为 0；软评分未知（unknown），不默认最优。'));
      return card;
    }
    if (sol.summary) card.appendChild(el('p', { class: 'tier-summary' }, sol.summary));
    var metaBits = [];
    metaBits.push('架构模板：' + (sol.architecture_template_id || '未提供') + (sol.architecture_template_version ? '（v' + sol.architecture_template_version + '）' : ''));
    metaBits.push('部署方式：' + stage6DeploymentText(sol));
    metaBits.push('置信度：' + confidenceLabel(sol.confidence));
    if (sol.quality_gate && typeof sol.quality_gate === 'object') {
      metaBits.push('质量门槛：' + (sol.quality_gate.gate_id || '未提供') + (sol.quality_gate.gate_version ? '（v' + sol.quality_gate.gate_version + '）' : '') + ' / ' + (sol.quality_gate.verdict || '未提供'));
    }
    card.appendChild(el('div', { class: 'tier-meta' }, metaBits.join(' · ')));
    card.appendChild(el('div', { class: 'muted small' }, '主要取舍目标：' + stage6TierObjective(tierResult.tier)));
    var comps = buildComponentsBlock(sol.components);
    if (comps) card.appendChild(buildDetails('组件清单（' + (sol.components || []).length + '）', comps));
    else card.appendChild(el('div', { class: 'muted small' }, '组件清单：未提供（未知）。'));
    var res = buildResourceReqList(sol.resource_requirements);
    if (res) card.appendChild(res);
    else card.appendChild(el('div', { class: 'muted small' }, '资源需求：未提供（未知）。'));
    var rationale = buildBulletList('主要取舍与选择理由', sol.rationale);
    if (rationale) card.appendChild(rationale);
    else card.appendChild(el('div', { class: 'muted small' }, '选择理由：未提供（未知）。'));
    card.appendChild(buildStage6CostBlock(sol.cost_estimate));
    card.appendChild(buildStage6SoftScoreBlock(profile));
    var assumptions = buildBulletList('方案假设', sol.assumptions);
    if (assumptions) card.appendChild(assumptions);
    if (sol.risks && sol.risks.length) {
      var riskBox = el('div', { class: 'tier-risks' });
      riskBox.appendChild(el('h5', {}, '方案风险'));
      riskBox.appendChild(buildRiskList(sol.risks));
      card.appendChild(riskBox);
    }
    return card;
  }

  function buildStage6CostRangeSummary(cost) {
    var wrap = el('div', { class: 'stage6-cost-range-small' });
    if (!cost || typeof cost !== 'object') {
      wrap.appendChild(el('span', { class: 'stage6-flag' }, '未估算（unknown）'));
      wrap.appendChild(el('div', {}, '未提供成本信息，不显示为 0。'));
      return wrap;
    }
    var coverage = stage6CostCoverage(cost);
    wrap.appendChild(el('div', {}, el('span', { class: 'stage6-flag' }, coverage.label)));
    STAGE6_COST_PERIODS.forEach(function (p) {
      wrap.appendChild(el('div', {}, p.label + '：' + stage6CostPeriodText(cost, p.key, cost.currency)));
    });
    wrap.appendChild(el('div', {}, '单位请求成本：' + stage6UnitRequestText(cost)));
    return wrap;
  }

  function buildStage6TierComparisonData(tiers, softScores, minimumTier, reportStatusValue) {
    var card = el('div', { class: 'card stage6-tier-compare' });
    card.appendChild(el('h3', {}, '三档方案对比（经济型 / 均衡型 / 高质量型）'));
    var sorted = (tiers || []).slice().sort(function (a, b) {
      var ia = TIER_ORDER.indexOf(a.tier);
      var ib = TIER_ORDER.indexOf(b.tier);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    var bySubject = {};
    (softScores || []).forEach(function (profile) {
      if (profile && profile.subject_id) bySubject[profile.subject_id] = profile;
    });
    if (!sorted.length) {
      card.appendChild(el('div', { class: 'banner banner-warn' },
        '未生成任何档位方案（状态：' + reportStatusLabel(reportStatusValue) + '）。未生成不等于 0 成本，也不表示成本为零；请查看硬约束、缺失信息与解除条件。'));
      return card;
    }
    card.appendChild(el('div', { class: 'muted small' },
      '最小可行档：' + (minimumTier ? tierName(minimumTier) : '未提供（可能无可行方案）') +
      '；档位按 经济型 → 均衡型 → 高质量型 固定顺序展示。硬约束不可抵消：被排除候选不会进入任何档位。'));
    var table = el('table', { class: 'data-table stage6-compare-table' });
    table.appendChild(el('thead', {}, el('tr', {},
      el('th', {}, '档位'), el('th', {}, '状态'), el('th', {}, '架构模板 / 部署方式'), el('th', {}, '组件'),
      el('th', {}, '主要取舍'), el('th', {}, '成本区间（一次性 / 月度 / 年度 / 单位任务 / 单位请求）'), el('th', {}, '软评分'))));
    var tbody = el('tbody', {});
    sorted.forEach(function (tierResult) {
      var sol = tierResult.status === 'generated' ? tierResult.solution : null;
      var profile = sol ? bySubject[sol.architecture_template_id] : null;
      var tr = el('tr', {});
      tr.appendChild(stage6Td(tierName(tierResult.tier)));
      tr.appendChild(stage6Td(tierStatusLabel(tierResult.status)));
      if (sol) {
        tr.appendChild(stage6Td((sol.architecture_template_id || '未提供') +
          (sol.architecture_template_version ? '（v' + sol.architecture_template_version + '）' : '') +
          ' · 部署方式：' + stage6DeploymentText(sol)));
        var compCell = el('div', {});
        var comps = sol.components || [];
        compCell.appendChild(el('div', {}, comps.length ? comps.length + ' 个组件' : '组件数量未知（未提供）'));
        if (comps.length) {
          compCell.appendChild(el('div', { class: 'muted small' }, comps.map(function (c) { return c.component_name || c.component_id || '未命名组件'; }).join('、')));
        }
        tr.appendChild(stage6Td(compCell));
        tr.appendChild(stage6Td(stage6TierTradeoff(tierResult)));
        tr.appendChild(stage6Td(buildStage6CostRangeSummary(sol.cost_estimate)));
        var scoreCell = el('div', {});
        scoreCell.appendChild(el('div', {}, stage6WeightedScoreText(profile)));
        if (profile) {
          (profile.dimensions || []).forEach(function (dim) {
            scoreCell.appendChild(el('div', { class: 'muted small' }, dimensionLabel(dim.dimension) + '：' + stage6ScoreText(dim)));
          });
        } else {
          scoreCell.appendChild(el('div', { class: 'muted small' }, '四维评分未知（未提供评分档案）'));
        }
        tr.appendChild(stage6Td(scoreCell));
      } else {
        tr.appendChild(stage6Td('未生成方案（不适用）'));
        tr.appendChild(stage6Td('未生成方案（不适用）'));
        tr.appendChild(stage6Td(stage6TierTradeoff(tierResult)));
        tr.appendChild(stage6Td('未估算（unknown）· 未生成方案，不显示为 0'));
        tr.appendChild(stage6Td('未知（unknown）· 未生成方案，不默认最优'));
      }
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    card.appendChild(el('div', { class: 'table-scroll' }, table));
    var grid = el('div', { class: 'tiers-grid stage6-tier-cards' });
    sorted.forEach(function (tierResult) {
      var sol = tierResult.status === 'generated' ? tierResult.solution : null;
      grid.appendChild(buildStage6TierCard(tierResult, sol ? bySubject[sol.architecture_template_id] : null));
    });
    card.appendChild(grid);
    return card;
  }

  function buildStage6ExcludedTable(excluded) {
    var table = el('table', { class: 'data-table stage6-excluded-table' });
    table.appendChild(el('thead', {}, el('tr', {},
      el('th', {}, '候选'), el('th', {}, '原因代码与规则'), el('th', {}, '说明'), el('th', {}, '相关字段'), el('th', {}, '适用档位'))));
    var tbody = el('tbody', {});
    excluded.forEach(function (e) {
      var cand = e.candidate || {};
      var tr = el('tr', {});
      tr.appendChild(el('td', {}, (cand.candidate_name || cand.candidate_id || '未提供候选') + (cand.candidate_type ? '（' + cand.candidate_type + '）' : '')));
      tr.appendChild(el('td', {}, (e.reason_code || '未提供原因代码') + ' · ' + (e.rule_id || '未提供规则') + (e.rule_version ? ' v' + e.rule_version : '')));
      tr.appendChild(el('td', {}, e.message || '未提供说明（未知）'));
      tr.appendChild(el('td', {}, Array.isArray(e.field_paths) && e.field_paths.length ? e.field_paths.map(fieldLabel).join('、') : '未提供相关字段'));
      tr.appendChild(el('td', {}, Array.isArray(e.tier_scope) && e.tier_scope.length ? e.tier_scope.map(tierName).join('、') : '未限定档位 / 未提供'));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    return el('div', { class: 'table-scroll' }, table);
  }

  function buildStage6NoSolutionBox(noSolution) {
    if (!noSolution) return null;
    var box = el('div', { class: 'no-solution issue-box issue-error' });
    box.appendChild(el('h4', {}, '无合适方案'));
    if (noSolution.summary) box.appendChild(el('p', {}, noSolution.summary));
    var reasons = (noSolution.reasons || []).map(function (r) { return r && r.message ? r.message : textOf(r); });
    var reasonsBlock = buildBulletList('原因', reasons);
    if (reasonsBlock) box.appendChild(reasonsBlock);
    var unmet = buildBulletList('未满足的条件', noSolution.unmet_conditions);
    if (unmet) box.appendChild(unmet);
    var unlock = buildBulletList('解除条件', noSolution.unlock_conditions);
    if (unlock) box.appendChild(unlock);
    if (noSolution.missing_information && noSolution.missing_information.length) {
      box.appendChild(buildIssueList('缺失信息', noSolution.missing_information, 'issue-info'));
    }
    var codes = buildBulletList('阻塞冲突代码', noSolution.blocking_conflict_codes);
    if (codes) box.appendChild(codes);
    return box;
  }

  function buildStage6HardConstraintBlock(report) {
    var card = el('div', { class: 'card stage6-hard-block' });
    card.appendChild(el('h3', {}, '硬约束结果、排除原因与待确认事项'));
    card.appendChild(el('div', { class: 'muted small' }, '硬约束不可抵消：任何档位都不会用软评分或成本偏好抵消硬约束；可行性检查失败的候选不会进入任何档位。'));
    card.appendChild(el('div', { class: 'stage6-status-line' }, '硬约束与方案状态：' + reportStatusLabel(report.status)));
    var noSolutionBox = buildStage6NoSolutionBox(report.no_solution);
    if (noSolutionBox) card.appendChild(noSolutionBox);
    else if (report.status === 'blocked_by_hard_conflict') {
      card.appendChild(el('div', { class: 'banner banner-warn' }, '该输入被硬约束阻塞，未生成方案；请查看下方缺失信息、unknown 与待确认事项。'));
    } else {
      card.appendChild(el('div', { class: 'muted small' }, '未记录硬冲突阻塞：候选按硬约束与质量门槛筛选；具体排除项见下表。'));
    }
    var excluded = report.excluded_options || [];
    if (excluded.length) {
      card.appendChild(el('h4', {}, '被排除的候选与原因（' + excluded.length + '）'));
      card.appendChild(buildStage6ExcludedTable(excluded));
    } else {
      card.appendChild(el('div', { class: 'muted small' }, '被排除的候选：无记录（或报告未提供排除项）。'));
    }
    var confirmations = report.confirmations || [];
    if (confirmations.length) {
      card.appendChild(el('h4', {}, '待确认事项（' + confirmations.length + '）'));
      var ul = el('ul', { class: 'issue-list' });
      confirmations.forEach(function (c) {
        var li = el('li', { class: 'issue-item' });
        li.appendChild(el('div', { class: 'issue-text' }, '[' + (c.code || 'confirmation') + '] ' + (c.message || '未提供确认说明（未知）')));
        var bits = [];
        if (c.status) bits.push('状态：' + (STAGE6_CONFIRMATION_STATUS_LABELS[c.status] || c.status));
        if (Array.isArray(c.field_paths) && c.field_paths.length) bits.push('相关字段：' + c.field_paths.map(fieldLabel).join('、'));
        if (c.suggestion) bits.push('建议：' + c.suggestion);
        if (bits.length) li.appendChild(el('div', { class: 'issue-meta' }, bits.join(' · ')));
        ul.appendChild(li);
      });
      card.appendChild(ul);
    } else {
      card.appendChild(el('div', { class: 'muted small' }, '待确认事项：无记录（不代表所有输入都已确认；unknown 项见下方）。'));
    }
    return card;
  }

  function buildStage6CostSummary(cost) {
    var box = el('div', { class: 'stage6-report-cost-summary' });
    box.appendChild(el('h4', {}, '报告成本汇总（最小可行档口径）'));
    if (!cost || typeof cost !== 'object') {
      box.appendChild(el('div', { class: 'cost-unknown' }, '报告成本汇总：未提供成本信息，未估算（unknown），不展示为 0。'));
      return box;
    }
    var coverage = stage6CostCoverage(cost);
    box.appendChild(el('div', { class: 'stage6-cost-head' }, el('span', { class: 'stage6-flag' }, coverage.label)));
    STAGE6_COST_PERIODS.forEach(function (p) {
      box.appendChild(el('div', { class: 'cost-line' }, p.label + '：' + stage6CostPeriodText(cost, p.key, cost.currency)));
    });
    box.appendChild(el('div', { class: 'cost-line' }, '单位请求成本：' + stage6UnitRequestText(cost)));
    var budgetBlock = buildStage6BudgetAssessmentBlock(cost);
    if (budgetBlock) box.appendChild(budgetBlock);
    var unknownList = buildStage6CostUnknownList(cost);
    if (unknownList) box.appendChild(unknownList);
    return box;
  }

  function buildStage6UncertaintyBlock(report) {
    var card = el('div', { class: 'card stage6-uncertainty' });
    card.appendChild(el('h3', {}, '缺失信息、unknown 与未估算项'));
    card.appendChild(el('div', { class: 'muted small' }, '信息不足时明确显示「未估算（unknown）」「部分可计算（partial）」「未知（unknown）」；不显示空白或 0。'));
    if (Array.isArray(report.missing_information) && report.missing_information.length) {
      card.appendChild(buildIssueList('缺失的价格 / 设备 / 负载与其它输入信息（' + report.missing_information.length + '）', report.missing_information, 'issue-warn'));
    } else {
      card.appendChild(el('div', { class: 'muted small' }, '缺失信息：无记录（不代表所有价格、设备与负载信息均已确认）。'));
    }
    var unknowns = report.unknowns || [];
    if (unknowns.length) {
      var ubox = el('div', { class: 'issue-box issue-warn' });
      ubox.appendChild(el('div', { class: 'issue-title' }, 'unknown 输入字段（' + unknowns.length + ' 项）'));
      var ul = el('ul', { class: 'issue-list' });
      unknowns.forEach(function (u) {
        var li = el('li', { class: 'issue-item' });
        li.appendChild(el('div', { class: 'issue-text' }, (u.field_path || '未提供字段') + '：' + (u.message || '未知（unknown）')));
        var bits = [];
        if (u.impact) bits.push('影响：' + u.impact);
        bits.push('是否需要确认：' + (u.requires_confirmation ? '是' : '否'));
        li.appendChild(el('div', { class: 'issue-meta' }, bits.join(' · ')));
        ul.appendChild(li);
      });
      ubox.appendChild(ul);
      card.appendChild(ubox);
    } else {
      card.appendChild(el('div', { class: 'muted small' }, 'unknown 输入字段：无记录。'));
    }
    card.appendChild(buildStage6CostSummary(report.cost_summary));
    var tierTexts = [];
    (report.tiers || []).forEach(function (tierResult) {
      var sol = tierResult.solution;
      if (!sol || !sol.cost_estimate) return;
      stage6CostUnknownTexts(sol.cost_estimate).forEach(function (text) {
        tierTexts.push('档位「' + tierName(tierResult.tier) + '」' + text);
      });
    });
    tierTexts = uniqueTexts(tierTexts);
    if (tierTexts.length) {
      var tbox = el('div', { class: 'issue-box issue-warn' });
      tbox.appendChild(el('div', { class: 'issue-title' }, '各档位未估算 / 未知的成本项（' + tierTexts.length + ' 项）'));
      var tul = el('ul', { class: 'issue-list' });
      tierTexts.forEach(function (text) { tul.appendChild(el('li', {}, text)); });
      tbox.appendChild(tul);
      card.appendChild(tbox);
    }
    return card;
  }

  function buildStage6AssumptionsBlock(report) {
    var card = el('div', { class: 'card stage6-assumptions' });
    card.appendChild(el('h3', {}, '假设、风险、置信度与来源'));
    var bits = [
      '报告置信度：' + confidenceLabel(report.confidence),
      '报告状态：' + reportStatusLabel(report.status),
      '最小可行档：' + (report.minimum_viable_tier ? tierName(report.minimum_viable_tier) : '未提供（可能无可行方案）')
    ];
    card.appendChild(el('div', { class: 'muted small' }, bits.join(' · ')));
    var assumptions = buildBulletList('报告假设', report.assumptions);
    if (assumptions) card.appendChild(assumptions);
    else card.appendChild(el('div', { class: 'muted small' }, '报告假设：未提供（未知）。'));
    if (report.risks && report.risks.length) {
      var riskBox = el('div', {});
      riskBox.appendChild(buildRiskList(report.risks));
      card.appendChild(buildDetails('风险（' + report.risks.length + '）', riskBox, true));
    } else {
      card.appendChild(el('div', { class: 'muted small' }, '风险：未提供（未知）。'));
    }
    card.appendChild(el('div', { class: 'muted small' },
      '来源与追溯：评分依据与来源、成本依据与来源、公式版本、规则 / 目录 / 计算快照 ID 均已在上方表格与版本卡片列出；完整内容请通过上方 HTML / JSON 下载查看。'));
    return card;
  }

  function buildStage6TraceCard(view, report, stale) {
    var card = el('div', { class: 'card stage6-trace-card' });
    card.appendChild(el('h3', {}, '版本、来源与置信度'));
    var rows = [
      ['报告状态', reportStatusLabel(report.status)],
      ['报告置信度', confidenceLabel(report.confidence)],
      ['输入快照 trace_id', view.trace_id || report.trace_id || '未提供'],
      ['报告 freshness', stale ? '已过期（stale，仅供追溯）' : '当前有效（fresh）'],
      ['报告生成时间', report.created_at || '未提供'],
      ['推荐 ID', report.recommendation_id || '未提供'],
      ['报告保存时间', view.saved_at || '未提供'],
      ['报告摘要', view.report_digest || '未提供'],
      ['最小可行档', report.minimum_viable_tier ? tierName(report.minimum_viable_tier) : '未提供（可能无可行方案）']
    ];
    var vs = report.version_stamp;
    if (vs) {
      rows.push(['规则集', (vs.rule_set_id || '未提供') + (vs.rule_set_version ? '（v' + vs.rule_set_version + '）' : '')]);
      rows.push(['目录快照 ID', vs.catalog_snapshot_id || '未提供']);
      rows.push(['质量门槛', (vs.quality_gate_id || '未提供') + (vs.quality_gate_version ? '（v' + vs.quality_gate_version + '）' : '')]);
      var formulas = (vs.formula_versions || []).map(function (f) {
        return (f.formula_id || '未提供') + (f.formula_version ? '@' + f.formula_version : '');
      }).join('；');
      rows.push(['公式版本', formulas || '未提供']);
      var contracts = (vs.contracts || []).map(function (c) {
        return (c.contract || '未提供') + (c.schema_version ? ' v' + c.schema_version : '');
      }).join('；');
      rows.push(['契约版本', contracts || '未提供']);
    } else {
      rows.push(['版本戳', '未提供（未知）']);
    }
    var tr = report.traceability;
    if (tr) {
      rows.push(['画像快照 ID', tr.profile_snapshot_id || '未提供']);
      rows.push(['规则摘要', tr.rule_digest || '未提供']);
      rows.push(['目录摘要', tr.catalog_digest || '未提供']);
      if (tr.recommendation_references) {
        var rr = tr.recommendation_references;
        rows.push(['推荐引用',
          '输入快照 ' + (rr.input_snapshot_id || '未提供') +
          '；规则快照 ' + (rr.rule_snapshot_id || '未提供') +
          '；目录快照 ' + (rr.catalog_snapshot_id || '未提供') +
          '；计算快照 ' + (rr.calculation_snapshot_id || '未提供')]);
      }
    } else {
      rows.push(['追溯信息', '未提供（未知）']);
    }
    card.appendChild(buildKvTable(rows));
    if (report.recalculation) {
      var rc = report.recalculation;
      card.appendChild(el('div', { class: 'muted small' },
        '复算口径：公式 ' + (rc.formula_id || '未提供') + (rc.formula_version ? '@' + rc.formula_version : '') +
        ' · 价格快照 ' + (rc.price_snapshot_id || '未提供') +
        ' · 确定性：' + (rc.deterministic === true ? '是' : '否 / 未声明') +
        ' · 成本状态：' + (rc.cost_status || 'unknown')));
    }
    var sections = report.sections || [];
    if (sections.length) {
      var secBox = el('div', {});
      sections.forEach(function (s) {
        var body = el('div', {});
        var kp = buildBulletList('要点', s.key_points);
        if (kp) body.appendChild(kp);
        if (!kp && s.content_markdown) body.appendChild(el('div', { class: 'muted small' }, '该章节仅有正文说明，请下载完整报告查看。'));
        secBox.appendChild(buildDetails((s.display_order ? String(s.display_order) + '. ' : '') + (s.title || s.section_code || '报告章节'), body));
      });
      card.appendChild(buildDetails('报告章节要点（' + sections.length + ' 节；完整正文见 HTML / JSON 下载）', secBox));
    }
    return card;
  }

  function buildStage6HistoryBlock() {
    var box = el('div', { class: 'card stage6-history' });
    box.appendChild(el('h3', {}, '历史报告（已过期，仅供追溯）'));
    box.appendChild(el('div', { class: 'muted small' },
      '新输入版本生成新推荐 / 新报告后，旧报告仍保留可读，但明确标记为已过期；旧版本下载链接带 allow_stale=true。'));
    state.reportHistory.forEach(function (view) {
      var item = el('div', { class: 'stage6-history-item' });
      var head = el('div', { class: 'stage6-history-head' });
      head.appendChild(el('span', { class: 'badge badge-warn' }, '已过期（仅供追溯）'));
      head.appendChild(el('span', {}, '报告 ID：' + (view.report_id || '未提供') + ' · trace_id：' + (view.trace_id || (view.report && view.report.trace_id) || '未提供')));
      item.appendChild(head);
      var links = el('div', { class: 'report-download-links' });
      var htmlHref = stage6DownloadHref(view, 'html', true);
      var jsonHref = stage6DownloadHref(view, 'json', true);
      if (htmlHref) links.appendChild(stage6DownloadLink('下载旧版 HTML 报告（已过期，仅供追溯）', htmlHref));
      if (jsonHref) links.appendChild(stage6DownloadLink('下载旧版 JSON 报告（已过期，仅供追溯）', jsonHref));
      item.appendChild(links);
      box.appendChild(item);
    });
    return box;
  }

  function buildStage6Fallback(rec) {
    var wrap = el('div', {});
    if (!rec) {
      wrap.appendChild(el('div', { class: 'banner banner-warn' }, '推荐结果不可用：三档方案、成本与评分均未知（unknown），不显示为 0。'));
      return wrap;
    }
    wrap.appendChild(buildStage6TierComparisonData(rec.tiers || [], rec.soft_scores || [], null, rec.status));
    var card = el('div', { class: 'card' });
    card.appendChild(el('h3', {}, '硬约束、缺失信息与待确认事项（来自推荐结果）'));
    if (rec.no_solution) {
      var noBox = buildStage6NoSolutionBox(rec.no_solution);
      if (noBox) card.appendChild(noBox);
    }
    if (rec.excluded_options && rec.excluded_options.length) {
      card.appendChild(el('h4', {}, '被排除的候选与原因（' + rec.excluded_options.length + '）'));
      var table = el('table', { class: 'data-table stage6-excluded-table' });
      var thead = el('thead', {}, el('tr', {},
        el('th', {}, '候选'), el('th', {}, '原因代码与规则'), el('th', {}, '说明'), el('th', {}, '规则'), el('th', {}, '适用档位')));
      table.appendChild(thead);
      var tbody = el('tbody', {});
      rec.excluded_options.forEach(function (e) {
        var cand = e.candidate || {};
        var trRow = el('tr', {});
        trRow.appendChild(el('td', {}, (cand.candidate_name || cand.candidate_id || '未提供候选') + (cand.candidate_type ? '（' + cand.candidate_type + '）' : '')));
        trRow.appendChild(el('td', {}, (e.reason_code || '未提供原因代码') + ' · ' + (e.rule_id || '未提供规则') + (e.rule_version ? ' v' + e.rule_version : '')));
        trRow.appendChild(el('td', {}, e.message || '未提供说明（未知）'));
        trRow.appendChild(el('td', {}, (e.rule_id || '未提供') + (e.rule_version ? ' v' + e.rule_version : '')));
        trRow.appendChild(el('td', {}, Array.isArray(e.tier_scope) && e.tier_scope.length ? e.tier_scope.map(tierName).join('、') : '未限定档位 / 未提供'));
        tbody.appendChild(trRow);
      });
      table.appendChild(tbody);
      card.appendChild(el('div', { class: 'table-scroll' }, table));
    } else {
      card.appendChild(el('div', { class: 'muted small' }, '被排除的候选：无记录（或推荐结果未提供）。'));
    }
    if (rec.required_confirmations && rec.required_confirmations.length) {
      card.appendChild(buildIssueList('待确认事项', rec.required_confirmations, 'issue-info'));
    } else {
      card.appendChild(el('div', { class: 'muted small' }, '待确认事项：无记录。'));
    }
    if (rec.missing_information && rec.missing_information.length) {
      card.appendChild(buildIssueList('缺失的价格 / 设备 / 负载与其它输入信息', rec.missing_information, 'issue-warn'));
    } else {
      card.appendChild(el('div', { class: 'muted small' }, '缺失信息：无记录（不代表所有价格、设备与负载信息均已确认）。'));
    }
    var aBlock = buildBulletList('假设', rec.assumptions);
    if (aBlock) card.appendChild(aBlock);
    if (rec.risks && rec.risks.length) {
      var rb = el('div', {});
      rb.appendChild(buildRiskList(rec.risks));
      card.appendChild(buildDetails('风险（' + rec.risks.length + '）', rb));
    }
    wrap.appendChild(card);
    return wrap;
  }

  async function returnToWizardForSupplement() {
    await goToStep(1);
    if (state.step === 1) {
      state.message = { type: 'info', text: '已返回向导补充信息。修改输入后请到第 8 步点击「重新提交并生成新快照」，生成新输入版本与新推荐；旧报告会标记为过期并保留追溯。' };
      render();
    }
  }

  function buildStage6ReportSection(result) {
    var section = el('section', { class: 'result-section stage6-section' });
    var head = el('div', { class: 'result-header' });
    head.appendChild(el('h2', { class: 'section-title' }, '阶段 6 · 三档方案对比、成本评分与报告导出'));
    section.appendChild(head);
    section.appendChild(el('p', { class: 'muted' },
      '以下内容来自阶段 6 报告（三档方案、成本区间、软评分与溯源）。所有估算均为确定性结果；unknown 保持未知，不按 0 计，不用图表或颜色掩盖缺失数据。'));
    var traceId = result && result.snapshot_trace_id;
    if (!traceId) {
      section.appendChild(el('div', { class: 'banner banner-warn' }, '未找到当前输入快照 trace_id：无法加载阶段 6 报告。请返回向导补充信息并重新提交。'));
      section.appendChild(el('div', { class: 'report-actions' }, button('返回向导补充信息', function () { returnToWizardForSupplement(); }, { variant: 'secondary', extra: 'btn-small' })));
      return section;
    }
    if (state.reportError) {
      section.appendChild(buildErrorBox(state.reportError));
      section.appendChild(el('p', { class: 'muted' }, '阶段 6 报告暂不可用；下方仅展示推荐结果中已有的信息（如缺失则明确标注为未知）。'));
      section.appendChild(el('div', { class: 'report-actions' },
        button('重新加载报告', function () { retryStage6Report(); }, { variant: 'secondary', extra: 'btn-small' })));
      section.appendChild(buildStage6Fallback(result && result.recommendation));
      section.appendChild(el('div', { class: 'report-actions' }, button('返回向导补充信息', function () { returnToWizardForSupplement(); }, { variant: 'secondary', extra: 'btn-small' })));
      return section;
    }
    if (state.reportLoading && !state.report) {
      section.appendChild(el('div', { class: 'banner banner-info' }, '正在生成 / 加载阶段 6 报告（三档对比、成本与评分）…'));
      return section;
    }
    if (!state.report || !state.report.report) {
      section.appendChild(el('div', { class: 'banner banner-warn' }, '阶段 6 报告尚未加载。'));
      section.appendChild(el('div', { class: 'report-actions' }, button('加载报告', function () { retryStage6Report(); }, { variant: 'primary', extra: 'btn-small' })));
      section.appendChild(el('div', { class: 'report-actions' }, button('返回向导补充信息', function () { returnToWizardForSupplement(); }, { variant: 'secondary', extra: 'btn-small' })));
      return section;
    }
    var view = state.report;
    var report = view.report;
    var sub = state.draft && state.draft.submission;
    var localStale = !!(result && (result.state === 'stale' || result.stale === true || (state.draft && state.draft.status !== 'submitted') || (sub && sub.stale === true) || state.dirty));
    var freshness = view.freshness || {};
    var serverStale = freshness.stale === true;
    var stale = serverStale || localStale;
    if (stale) {
      var reasons = [];
      if (serverStale) reasons.push(stage6StaleReasonText(freshness.stale_reason));
      if (localStale) reasons.push('当前输入已修改或当前结果已过期（对应旧输入快照）');
      section.appendChild(el('div', { class: 'banner banner-warn stage6-stale-banner' },
        '阶段 6 报告已过期（' + reasons.join('；') + '），仅供追溯。报告对应输入快照 trace_id：' + (view.trace_id || report.trace_id || '未提供') +
        (freshness.current_input_trace_id ? '；当前最新输入快照 trace_id：' + freshness.current_input_trace_id : '') +
        '。旧报告保留、不作废；下载入口已明确标注旧版本。'));
    } else {
      section.appendChild(el('div', { class: 'banner banner-ok stage6-fresh-banner' },
        '阶段 6 报告对应当前输入版本（trace_id：' + (view.trace_id || report.trace_id || '未提供') + '），状态：有效。'));
    }
    var dlBox = el('div', { class: 'card stage6-download-box' });
    dlBox.appendChild(el('h3', {}, stale ? '报告导出（对应旧输入版本，已过期，仅供追溯）' : '报告导出（对应当前输入版本）'));
    if (stale) {
      dlBox.appendChild(el('div', { class: 'muted small stage6-download-warning' },
        '报告已过期：下载旧版本需显式允许（链接已带 allow_stale=true），仅供追溯；请返回向导补充信息并重新提交生成新输入版本与新推荐，再下载最新报告。'));
    }
    var links = el('div', { class: 'report-download-links' });
    var htmlHref = stage6DownloadHref(view, 'html', stale);
    var jsonHref = stage6DownloadHref(view, 'json', stale);
    if (htmlHref) links.appendChild(stage6DownloadLink(stale ? '下载旧版 HTML 报告（已过期，仅供追溯）' : '下载 HTML 报告', htmlHref));
    if (jsonHref) links.appendChild(stage6DownloadLink(stale ? '下载旧版 JSON 报告（已过期，仅供追溯）' : '下载 JSON 报告', jsonHref));
    var manifestJson = stage6ManifestHref(view, 'json', stale);
    var manifestHtml = stage6ManifestHref(view, 'html', stale);
    if (manifestJson) {
      var mj = el('a', { class: 'btn btn-ghost btn-small', href: manifestJson, target: '_blank', rel: 'noopener' }, 'JSON 导出清单（manifest）');
      links.appendChild(mj);
    }
    if (manifestHtml) {
      var mh = el('a', { class: 'btn btn-ghost btn-small', href: manifestHtml, target: '_blank', rel: 'noopener' }, 'HTML 导出清单（manifest）');
      links.appendChild(mh);
    }
    dlBox.appendChild(links);
    var metaBits = [];
    if (view.report_id) metaBits.push('报告 ID：' + view.report_id);
    if (report.id) metaBits.push('Report.id：' + report.id);
    if (view.report_digest) metaBits.push('报告摘要：' + view.report_digest);
    if (view.saved_at) metaBits.push('保存时间：' + view.saved_at);
    dlBox.appendChild(el('div', { class: 'muted small stage6-download-meta' }, metaBits.length ? metaBits.join(' · ') : '报告元数据未提供。'));
    dlBox.appendChild(el('div', { class: 'report-actions' },
      button('返回向导补充信息', function () { returnToWizardForSupplement(); }, { variant: 'secondary', extra: 'btn-small' })));
    section.appendChild(dlBox);
    section.appendChild(buildStage6TraceCard(view, report, stale));
    section.appendChild(buildStage6HardConstraintBlock(report));
    section.appendChild(buildStage6TierComparisonData(report.tiers || [], report.soft_scores || [], report.minimum_viable_tier, report.status));
    section.appendChild(buildStage6UncertaintyBlock(report));
    section.appendChild(buildStage6AssumptionsBlock(report));
    if (state.reportHistory && state.reportHistory.length) section.appendChild(buildStage6HistoryBlock());
    return section;
  }

  var WORKLOAD_SECTIONS = [
    { title: '请求量估算', source: 'request_volume', items: [
      ['daily_requests', '日均请求量'], ['monthly_requests', '月均请求量'], ['active_seconds_per_day', '每日活跃时长'],
      ['average_qps', '平均 QPS'], ['peak_factor', '峰值系数'], ['manual_peak_qps', '手工高峰 QPS'], ['peak_qps', '峰值 QPS']
    ] },
    { title: '时延估算', source: 'latency', items: [
      ['latency_metric', '时延目标指标'], ['acceptable_wait_target', '可接受等待目标'], ['first_token_p95', '首字 P95'],
      ['full_response_p95', '完整回答 P95'], ['generation_duration', '生成耗时'], ['queue_wait_p95', '排队等待 P95'], ['request_residency_p95', '请求驻留 P95']
    ] },
    { title: '并发估算', source: 'concurrency', items: [
      ['peak_concurrency', '峰值并发'], ['duration_basis', '时长口径'], ['queue_wait_included', '是否含排队等待'], ['uses_daily_average_qps', '是否使用日均 QPS'], ['uses_first_token_target_directly', '是否直接使用首字目标']
    ] },
    { title: 'Token 估算', source: 'tokens', items: [
      ['input_tokens_per_request', '单请求输入 Token'], ['output_tokens_per_request', '单请求输出 Token'], ['total_tokens_per_request', '单请求总 Token'],
      ['daily_input_tokens', '日输入 Token'], ['daily_output_tokens', '日输出 Token'], ['monthly_input_tokens', '月输入 Token'], ['monthly_output_tokens', '月输出 Token']
    ] },
    { title: '文档规模估算', source: 'documents', items: [
      ['total_size_gb', '文档总容量'], ['file_count', '文件数'], ['page_count', '页数'], ['text_characters', '文字字符数'],
      ['chunk_count', 'Chunk 数'], ['token_count', 'Token 数'], ['text_storage_bytes', '文本存储需求'], ['vector_raw_storage_bytes', '向量原始存储需求'],
      ['metadata_storage_bytes', '元数据存储需求'], ['index_storage_bytes', '索引存储需求'], ['total_storage_bytes', '总存储需求'],
      ['incremental_chunks_per_update', '每次更新增量 Chunk'], ['monthly_incremental_chunks', '每月增量 Chunk'], ['monthly_incremental_tokens', '每月增量 Token'], ['monthly_incremental_storage_bytes', '每月增量存储需求']
    ] }
  ];

  var DOC_ANALYSIS_METRICS = [
    ['chunk_count', 'Chunk 数'],
    ['token_count', 'Token 数'],
    ['text_characters', '文本字符数'],
    ['vector_raw_storage_bytes', '向量原始存储需求'],
    ['metadata_storage_bytes', '元数据存储需求'],
    ['index_storage_bytes', '索引存储需求'],
    ['total_storage_bytes', '总存储需求']
  ];

  function estimateSourceLabel(source) {
    if (source === 'measured') return '实测（measured）';
    if (source === 'manual') return '手工（manual）';
    if (source === 'extrapolated') return '分析外推（extrapolated）';
    if (source === 'derived') return '推导（derived）';
    return source ? String(source) : '—';
  }

  function estimateSourceBadgeClass(source) {
    if (source === 'measured') return 'badge-ok';
    if (source === 'manual') return 'badge-muted';
    if (source === 'extrapolated') return 'badge-warn';
    return 'badge-muted';
  }

  function buildDocumentAnalysisSection(block) {
    var box = el('div', { class: 'workload-box doc-analysis-block' });
    box.appendChild(el('h4', {}, '文档分析外推估算（来源：分析外推 extrapolated）'));
    box.appendChild(el('p', { class: 'field-hint' },
      '以下数值由已导入的本地文档分析画像（实测样本）外推到全量得到，来源标记为 extrapolated，与阶段 4 的手工估算（manual）及样本外推记录并存、互不覆盖；数值区间会因样本覆盖率低或失败文件较多而扩大或显示为“不确定”。'));
    box.appendChild(buildKvTable([
      ['分析画像 analysis_id', block.analysis_id || '—'],
      ['分析 trace_id', block.analysis_trace_id || '—'],
      ['分析器公式', (block.analyzer_formula_id || '—') + '（v' + (block.analyzer_formula_version || '—') + '）'],
      ['样本覆盖率', typeof block.coverage_ratio === 'number' ? fmtNumber(block.coverage_ratio * 100) + '%' : '—'],
      ['处理状态', docLabelText(DOC_COMPLETION_LABELS, block.completion_status)],
      ['置信度', confidenceLabel(block.confidence) + '（受样本覆盖率与失败文件影响，仅为规划参考）']
    ]));
    var table = el('table', { class: 'kv-table doc-analysis-table' });
    var tbody = el('tbody', {});
    DOC_ANALYSIS_METRICS.forEach(function (pair) {
      var est = block[pair[0]];
      if (!est || typeof est !== 'object') return;
      var tr = el('tr', {});
      tr.appendChild(el('th', {}, pair[1]));
      var td = el('td', {});
      td.appendChild(el('span', { class: 'badge ' + estimateSourceBadgeClass(est.source) + ' doc-tag' }, estimateSourceLabel(est.source)));
      td.appendChild(el('span', { class: 'doc-analysis-value' }, ' ' + estimateText(est)));
      if (est.formula_id) {
        td.appendChild(el('span', { class: 'field-hint doc-analysis-formula' },
          '公式：' + est.formula_id + (est.formula_version ? ' v' + est.formula_version : '')));
      }
      tr.appendChild(td);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    box.appendChild(table);
    return box;
  }

  function cellText(sectionName, key, node) {
    if (node === null || node === undefined) return null;
    if (sectionName === 'documents' && typeof node === 'object' && node.manual) {
      var t = estimateText(node.manual);
      if (node.sample_extrapolated) t += '；样本外推：' + estimateText(node.sample_extrapolated);
      return t;
    }
    if (typeof node === 'object') {
      if (Object.prototype.hasOwnProperty.call(node, 'value_status')) return estimateText(node);
      try { return JSON.stringify(node); } catch (e) { return String(node); }
    }
    return String(node);
  }

  function buildWorkloadSection(profile) {
    var section = el('section', { class: 'result-section workload-section' });
    section.appendChild(el('h2', { class: 'section-title' }, '业务负载估算'));
    if (!profile || typeof profile !== 'object') {
      section.appendChild(el('p', { class: 'muted' }, '未返回负载估算结果。'));
      return section;
    }
    if (profile.trace_id) {
      section.appendChild(el('div', { class: 'muted small' }, '估算 trace_id：' + profile.trace_id + ' · 公式版本：' + (profile.formula_registry_version || '—')));
    }
    WORKLOAD_SECTIONS.forEach(function (def) {
      var src = profile[def.source];
      if (!src || typeof src !== 'object') return;
      var box = el('div', { class: 'workload-box' });
      box.appendChild(el('h4', {}, def.title));
      var table = el('table', { class: 'kv-table' });
      var tbody = el('tbody', {});
      def.items.forEach(function (pair) {
        var key = pair[0];
        if (src[key] === undefined) return;
        var shown = cellText(def.source, key, src[key]);
        if (shown === null) return;
        tbody.appendChild(el('tr', {}, el('th', {}, pair[1]), el('td', {}, shown)));
      });
      table.appendChild(tbody);
      box.appendChild(table);
      section.appendChild(box);
    });
    if (profile.document_analysis && typeof profile.document_analysis === 'object') {
      section.appendChild(buildDocumentAnalysisSection(profile.document_analysis));
    }
    if (profile.warnings && profile.warnings.length) {
      var wb = buildBulletList('负载估算警告', profile.warnings);
      if (wb) section.appendChild(wb);
    }
    return section;
  }

  // --------------------------------------------------------------------
  // Landing page
  // --------------------------------------------------------------------
  function buildLanding() {
    var page = el('div', { class: 'landing-page' });
    var header = el('header', { class: 'landing-header' });
    header.appendChild(el('h1', {}, 'RAG Planner · 八步企业录入向导'));
    header.appendChild(el('p', { class: 'lead' }, '依步骤填写项目、文档、负载、安全、部署、预算与样本信息，生成不可变输入快照，并获得可追溯的方案推荐。'));
    page.appendChild(header);
    if (state.landError) page.appendChild(buildErrorBox(state.landError));

    var createCard = el('div', { class: 'card landing-create' });
    createCard.appendChild(el('h2', {}, '新建草稿'));
    var titleInput = el('input', { type: 'text', class: 'input', id: 'landing-title', maxlength: '200', placeholder: '如：2026 年企业知识库规划（可留空）' });
    titleInput.value = state.landTitle || '';
    titleInput.addEventListener('input', function () { state.landTitle = titleInput.value; });
    createCard.appendChild(el('label', { class: 'field-label', for: 'landing-title' }, '草稿名称（可选）'));
    createCard.appendChild(titleInput);
    var actions = el('div', { class: 'landing-actions' });
    actions.appendChild(button(state.creating ? '创建中…' : '创建新草稿', function () { createDraft(); }, { variant: 'primary', extra: 'btn-large', disabled: state.creating }));
    createCard.appendChild(actions);
    page.appendChild(createCard);

    var listCard = el('div', { class: 'card landing-drafts' });
    listCard.appendChild(el('h2', {}, '最近草稿'));
    if (!state.drafts || !state.drafts.length) {
      listCard.appendChild(el('p', { class: 'muted' }, '暂无草稿。创建后可以分步保存，并随时刷新继续填写。'));
    } else {
      var table = el('table', { class: 'draft-table' });
      table.appendChild(el('thead', {}, el('tr', {},
        el('th', {}, '名称'), el('th', {}, '草稿 ID'), el('th', {}, '状态'), el('th', {}, '版本'), el('th', {}, '当前步骤'), el('th', {}, '最近更新'), el('th', {}, ''))));
      var tbody = el('tbody', {});
      state.drafts.forEach(function (d) {
        var tr = el('tr', {});
        tr.appendChild(el('td', {}, d.title || '（未命名）'));
        tr.appendChild(el('td', { class: 'mono' }, d.draft_id));
        tr.appendChild(el('td', {}, (meta.labels.draft_status || {})[d.status] || d.status));
        tr.appendChild(el('td', {}, '第 ' + d.revision + ' 版'));
        tr.appendChild(el('td', {}, '第 ' + d.current_step + ' 步'));
        tr.appendChild(el('td', { class: 'small' }, d.updated_at || ''));
        tr.appendChild(el('td', {}, el('a', { class: 'btn btn-small btn-secondary', href: '/wizard/' + encodeURIComponent(d.draft_id) }, '打开')));
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      listCard.appendChild(table);
    }
    page.appendChild(listCard);
    page.appendChild(el('footer', { class: 'landing-footer' }, '本页不保存真实文档正文；草稿数据保存在服务端本地数据库。'));
    return page;
  }

  async function createDraft() {
    if (state.creating) return;
    state.creating = true;
    state.landError = null;
    render();
    var body = { current_step: 1 };
    var title = (state.landTitle || '').trim();
    if (title) body.title = title;
    try {
      var draft = await api('POST', '/api/v1/wizard/drafts', body);
      window.location.href = '/wizard/' + encodeURIComponent(draft.draft_id);
    } catch (err) {
      state.landError = err;
      state.creating = false;
      render();
    }
  }

  // --------------------------------------------------------------------
  // Editor / boot / render
  // --------------------------------------------------------------------
  function buildEditor() {
    var page = el('div', { class: 'editor-page' });
    page.appendChild(buildTopbar());
    if (state.conflict) {
      var conflictBanner = el('div', { class: 'banner banner-error' });
      var row = el('div', { class: 'banner-row' });
      row.appendChild(el('div', {}, '草稿版本冲突：草稿已在别处被修改（revision 冲突），当前修改尚未保存。请重新加载服务器上的最新草稿后再编辑。'));
      row.appendChild(button('重新加载草稿', function () { reloadDraftFromServer(); }, { variant: 'secondary', extra: 'btn-small' }));
      conflictBanner.appendChild(row);
      page.appendChild(conflictBanner);
    }
    if (state.message) {
      var msgBanner = buildMessageBanner();
      if (msgBanner) page.appendChild(msgBanner);
    }
    var layout = el('div', { class: 'wizard-layout' });
    layout.appendChild(buildSidebar());
    var main = el('main', { class: 'wizard-main' });
    main.appendChild(buildStepPanel());
    layout.appendChild(main);
    page.appendChild(layout);
    return page;
  }

  function buildStepPanel() {
    if (state.step === 8) return buildStep8();
    var stepDef = (meta.steps || [])[state.step - 1];
    var panel = el('section', { class: 'step-panel' });
    if (!stepDef) return panel;
    var heading = el('div', { class: 'step-heading' });
    heading.appendChild(el('h2', {}, '第 ' + stepDef.step + ' 步 · ' + stepDef.title));
    heading.appendChild(el('p', { class: 'step-sub' }, '带“必填”标记的字段需在最终提交前完成；标记为“不确定”的字段不会按 0 处理。'));
    panel.appendChild(heading);

    var ctx = currentIssueContext(state.step);
    if (ctx.result) {
      var banner = null;
      if (ctx.result.status === 'complete') banner = el('div', { class: 'banner banner-ok' }, '本步必填项已完成。');
      else {
        banner = el('div', { class: 'issue-box issue-warn' });
        banner.appendChild(el('div', { class: 'issue-title' }, '本步校验：' + stepStatusLabel(ctx.result.status)));
        if (ctx.result.missing_fields && ctx.result.missing_fields.length) {
          banner.appendChild(el('div', { class: 'small' }, '未完成：' + ctx.result.missing_fields.map(fieldLabel).join('、')));
        }
        if (ctx.result.errors && ctx.result.errors.length) {
          var eb = errorsBox(null, ctx.result.errors);
          if (eb) banner.appendChild(eb);
        }
        if (ctx.result.issues && ctx.result.issues.length) banner.appendChild(buildIssueListNodes(ctx.result.issues));
      }
      if (banner) panel.appendChild(banner);
    }

    if (state.step === 7) panel.appendChild(buildDocumentProfilePanel());

    var fieldsBox = el('div', { class: 'fields-panel' });
    var count = 0;
    (stepDef.fields || []).forEach(function (f) {
      var node = buildField(f, [], 0, ctx);
      if (node) { fieldsBox.appendChild(node); count += 1; }
    });
    if (!count) fieldsBox.appendChild(el('p', { class: 'muted' }, '本步骤没有可填写字段。'));
    panel.appendChild(fieldsBox);

    var actions = el('div', { class: 'step-actions' });
    actions.appendChild(button('上一步', function () { goToStep(state.step - 1); }, { variant: 'secondary', disabled: state.step <= 1 || state.busy }));
    actions.appendChild(button('校验本步', function () { validateCurrentStep(); }, { variant: 'secondary', disabled: state.busy }));
    var nextLabel = state.step === 7 ? '下一步：确认输入' : '下一步';
    actions.appendChild(button(nextLabel, function () { advanceStep(); }, { variant: 'primary', disabled: state.busy }));
    panel.appendChild(actions);
    return panel;
  }

  function buildBootError() {
    var wrap = el('div', { class: 'center-panel' });
    wrap.appendChild(el('h1', {}, '无法打开草稿'));
    wrap.appendChild(buildErrorBox(state.bootError));
    wrap.appendChild(el('p', {}, el('a', { href: '/wizard', class: 'btn btn-secondary' }, '返回草稿列表')));
    return wrap;
  }

  function render() {
    var root = document.getElementById('wizard-app');
    if (!root) return;
    var scrollY = window.scrollY || 0;
    clearNode(root);
    if (state.view === 'landing') {
      root.appendChild(buildLanding());
    } else if (state.loadingDraft) {
      root.appendChild(el('div', { class: 'center-panel' }, el('p', {}, '正在加载草稿…')));
    } else if (state.bootError) {
      root.appendChild(buildBootError());
    } else if (!state.draft) {
      var wrap = el('div', { class: 'center-panel' });
      wrap.appendChild(el('p', {}, '草稿数据不可用。'));
      wrap.appendChild(el('p', {}, el('a', { href: '/wizard', class: 'btn btn-secondary' }, '返回草稿列表')));
      root.appendChild(wrap);
    } else {
      if (state.view === 'editor' && state.step === 8 && state.result) ensureReportLoaded();
      root.appendChild(buildEditor());
    }
    if (state.pendingScrollTop) {
      state.pendingScrollTop = false;
      window.scrollTo(0, 0);
    } else {
      window.scrollTo(0, scrollY);
    }
  }

  function adoptDraft(draft) {
    state.draft = draft;
    state.data = draft.draft_data && typeof draft.draft_data === 'object' ? draft.draft_data : {};
    state.stepStatus = {};
    (draft.steps || []).forEach(function (s) { state.stepStatus[s.step] = s.status; });
    var params = new URLSearchParams(window.location.search);
    var qstep = parseInt(params.get('step') || '', 10);
    state.step = Number.isInteger(qstep) && qstep >= 1 && qstep <= 8 ? qstep : clampStep(draft.current_step || 1);
    state.dirty = false;
    state.saveStatus = 'idle';
    state.saveError = null;
    state.conflict = null;
    state.result = null;
    state.resultError = null;
    state.report = null;
    state.reportLoading = false;
    state.reportError = null;
    state.reportTraceId = '';
    state.stepValidation = {};
    state.finalValidation = null;
    state.localErrors = {};
    state.modeOverrides = {};
    state.customDrafts = {};
    state.quantityModes = {};
    state.quantityDrafts = {};
    state.docProfile = emptyDocProfileState();
  }

  async function bootDraft() {
    state.view = 'editor';
    state.loadingDraft = true;
    render();
    try {
      var draft = await api('GET', '/api/v1/wizard/drafts/' + encodeURIComponent(state.draftId));
      adoptDraft(draft);
      var defaultsChanged = ensureStepDefaults();
      var currencyChanged = syncBudgetCurrency();
      if (defaultsChanged || currencyChanged) {
        state.dirty = true;
        state.saveStatus = 'dirty';
        scheduleSave();
      }
      if (state.step === 8) {
        await refreshFinalValidation();
        await loadExistingResult();
      }
    } catch (err) {
      state.bootError = err;
    } finally {
      state.loadingDraft = false;
      render();
    }
  }

  function init() {
    if (state.draftId) {
      bootDraft();
    } else {
      state.view = 'landing';
      render();
    }
  }

  init();
})();
