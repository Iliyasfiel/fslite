"use strict";

const SERVER = "fslite-monthly-bi";
const $ = (id) => document.getElementById(id);
const queryForm = $("query-form");
const chartsForm = $("charts-form");
const importForm = $("import-form");
const configForm = $("config-form");
const integer = new Intl.NumberFormat("zh-CN");
const dimensions = {period: "期数列名", company: "公司列名", metric: "指标列名"};
const roles = [["", "普通口径"], ["ytd", "本年累计"], ["monthly", "单月值"], ["prior_ytd", "上年同期累计"],
  ["prior_monthly", "上年同月值"], ["yoy_ytd", "累计同比"], ["yoy_monthly", "单月同比"]];
const formats = [["number", "数值"], ["percent", "百分比"]];
let settings;
let pageName;
let lastQuery;
let lastResult;
let pendingImport;
let uploadBusy = false;
let selectedMetrics = [];
let trendRequest = 0;
let rowRequest = 0;
let editorBaseline;
let editorDirty = false;

function node(tag, value = "") {
  const element = document.createElement(tag);
  element.textContent = value;
  return element;
}

async function call(tool, args = {}) {
  const mcp = await window.claude?.use("mcp");
  if (!mcp) throw new Error("请在本机 Magpie 打开此页面，连接 MCP Router。");
  try {
    return (await mcp.callTool(SERVER, tool, args, {cache: false})).payload;
  } catch (error) {
    const detail = error.result?.content?.find((item) => item.type === "text")?.text || error.message;
    const visibleError = new Error(detail?.replace(/^Error executing tool \w+:\s*/, "") || "本机数据调用失败");
    visibleError.retryable = error.retryable;
    throw visibleError;
  }
}

function status(text, error = false, page = pageName) {
  if (page !== pageName) return;
  $("app-status").textContent = text;
  $("app-status").toggleAttribute("data-error", error);
}

function fail(error, page) {
  status(error.message || String(error), true, page);
}

function options(select, choices, value = select.value) {
  select.replaceChildren(...choices.map(([key, name]) => new Option(name, key)));
  if (choices.some(([key]) => String(key) === String(value))) select.value = value;
}

function names(group) {
  return new Map(settings.config[group].map((item) => [item.id, item]));
}

function updateHeader() {
  const {count, minPeriod, maxPeriod} = settings;
  $("data-summary").textContent = count ? `${integer.format(count)} 条 · ${minPeriod} 至 ${maxPeriod}` : "尚无导入数据";
  const {sheet, headers, scopes, scopeLabel} = settings.config;
  $("import-reference").textContent = `当前工作表「${sheet}」，维度列为 ${Object.values(headers).join("、")}。${scopeLabel}列为 ${scopes.map(({name}) => name).join("、")}。`;
  $("chart-scope-label").textContent = `图表${scopeLabel}`;
  $("scope-editor-title").textContent = `${scopeLabel}（最多 10 个）`;
}

function fillFilters() {
  const companies = settings.config.companies.map(({id, name}) => [id, name]);
  const metrics = settings.config.metrics.map(({id, name}) => [id, name]);
  options(queryForm.elements.company, [["", "全部公司"], ...companies]);
  options(queryForm.elements.metric, [["", "全部指标"], ...metrics]);
  options(chartsForm.elements.company, companies);
  selectedMetrics = selectedMetrics.filter((id) => metrics.some(([key]) => id === key));
  if (!selectedMetrics.length) selectedMetrics.push(metrics[0][0]);
  metricButtons();
}

function showPage() {
  const requested = location.hash.slice(1);
  pageName = ["query", "charts", "import", "config"].includes(requested) ? requested : "query";
  document.querySelectorAll("[data-page]").forEach((link) => {
    const active = link.dataset.page === pageName;
    $(`${link.dataset.page}-page`).hidden = !active;
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  if (!settings) return;
  if (pageName === "query") refreshRows({...Object.fromEntries(new FormData(queryForm)), page: 1});
  else if (pageName === "charts") refreshCharts();
  else if (pageName === "config") {
    status("");
    reloadSettings().catch((error) => fail(error, "config"));
  }
  else status("");
}

function formatValue(value, metric, scope) {
  if (value == null) return "—";
  const style = scope?.format === "percent" || metric.format === "percent" ? "percent" : "decimal";
  return new Intl.NumberFormat("zh-CN", {style, maximumFractionDigits: metric.digits}).format(value);
}

function rowInto(parent, values, header = false, numeric = 4) {
  const row = parent.appendChild(node("tr"));
  values.forEach((value, index) => {
    const cell = row.appendChild(node(header ? "th" : "td", value));
    if (header) cell.scope = "col";
    if (index >= numeric) cell.className = "amount";
  });
  return row;
}

function renderRows(result) {
  const {scopes} = settings.config;
  const companies = names("companies");
  const metrics = names("metrics");
  $("query-head").replaceChildren();
  rowInto($("query-head"), ["期数", "公司", "指标", "单位", ...scopes.map(({name}) => name)], true);
  const body = document.createDocumentFragment();
  for (const [period, company, metric, ...values] of result.rows) {
    const item = metrics.get(metric);
    rowInto(body, [period, companies.get(company).name, item.name, item.unit,
      ...values.map((value, index) => formatValue(value, item, scopes[index]))]);
  }
  if (!result.rows.length) {
    const text = settings.count ? "当前筛选条件下没有记录。" : "暂无明细，请先到「模板导入」导入 Excel。";
    rowInto(body, [text]).firstChild.colSpan = 4 + scopes.length;
  }
  $("query-body").replaceChildren(body);
  $("query-count").textContent = `${integer.format(result.total)} 条记录`;
  const pages = Math.max(1, Math.ceil(result.total / result.pageSize));
  $("page-number").textContent = `第 ${integer.format(result.page)} / ${integer.format(pages)} 页`;
  $("previous").disabled = result.page <= 1;
  $("next").disabled = result.page >= pages;
}

async function refreshRows(args, resync = true) {
  const request = ++rowRequest;
  const started = performance.now();
  status("正在查询…", false, "query");
  $("query-page").setAttribute("aria-busy", "true");
  $("previous").disabled = $("next").disabled = true;
  try {
    const result = await call("query_rows", args);
    if (request !== rowRequest) return;
    if (result.revision !== settings.revision && resync) {
      await reloadSettings();
      if (request === rowRequest) {
        const company = names("companies").has(args.company) ? args.company : "";
        const metric = names("metrics").has(args.metric) ? args.metric : "";
        queryForm.elements.company.value = company;
        queryForm.elements.metric.value = metric;
        await refreshRows({...args, company, metric, page: 1}, false);
      }
      return;
    }
    if (result.revision !== settings.revision) throw new Error("数据已更新，请刷新后重试");
    lastQuery = args;
    lastResult = result;
    renderRows(result);
    status(`查询完成 · ${Math.round(performance.now() - started)} ms`, false, "query");
  } catch (error) {
    if (request !== rowRequest) return;
    if (lastResult && lastResult.revision === settings.revision) renderRows(lastResult);
    fail(error, "query");
  } finally {
    if (request === rowRequest) $("query-page").setAttribute("aria-busy", "false");
  }
}

function metricButtons() {
  const all = names("metrics");
  const remaining = [...all.values()].filter(({id}) => !selectedMetrics.includes(id));
  options($("chart-metric"), remaining.length ? remaining.map(({id, name}) => [id, name]) : [["", "没有可添加的指标"]]);
  $("add-metric").disabled = selectedMetrics.length >= 5 || !remaining.length;
  $("selected-metrics").replaceChildren(...selectedMetrics.map((id) => {
    const item = node("li");
    const button = node("button", `${all.get(id).name} ×`);
    button.type = "button";
    button.setAttribute("aria-label", `移除${all.get(id).name}`);
    button.addEventListener("click", () => {
      selectedMetrics = selectedMetrics.filter((selected) => selected !== id);
      metricButtons();
      refreshCharts();
    });
    item.append(button);
    return item;
  }));
}

function emptyPlots() {
  for (const id of ["absolute", "yoy"]) {
    window.monthlyCharts.clear($(id));
    $(id).append(node("p", "请选择至少一个指标。"));
  }
}

async function refreshCharts(resync = true) {
  const request = ++trendRequest;
  if (!selectedMetrics.length) {
    emptyPlots();
    $("charts-page").setAttribute("aria-busy", "false");
    status("", false, "charts");
    return;
  }
  const args = {...Object.fromEntries(new FormData(chartsForm)), metrics: [...selectedMetrics]};
  if (!args.start || !args.end) {
    $("charts-page").setAttribute("aria-busy", "false");
    return status("请选择起始和结束期数", true, "charts");
  }
  $("charts-page").setAttribute("aria-busy", "true");
  status("正在更新图表…", false, "charts");
  try {
    const result = await call("query_trends", args);
    if (request !== trendRequest) return;
    if (result.revision !== settings.revision && resync) {
      await reloadSettings();
      if (request === trendRequest) await refreshCharts(false);
      return;
    }
    if (result.revision !== settings.revision) throw new Error("数据已更新，请刷新后重试");
    window.monthlyCharts.render($("absolute"), $("yoy"), result, names("metrics"), formatValue);
    status("图表已更新", false, "charts");
  } catch (error) {
    if (request === trendRequest) fail(error, "charts");
  } finally {
    if (request === trendRequest) $("charts-page").setAttribute("aria-busy", "false");
  }
}

function editorField(label, input) {
  const wrapper = node("label", label);
  wrapper.append(input);
  return wrapper;
}

function inputField(label, key, value, choices) {
  const field = node(choices ? "select" : "input");
  field.dataset.key = key;
  if (choices) options(field, choices, value);
  else {
    field.value = value;
    field.required = true;
    if (key === "digits") Object.assign(field, {type: "number", min: 0, max: 8});
    if (key === "id") { field.maxLength = 64; field.pattern = "[A-Za-z][A-Za-z0-9_\\-]{0,63}"; }
    if (key === "sheet") field.maxLength = 31;
    if (key === "scopeLabel") field.maxLength = 40;
    if (key === "unit") field.maxLength = 24;
  }
  return editorField(label, field);
}

function addEditor(group, definition) {
  const row = node("div");
  row.className = "editor-row";
  const {id = "", name = "", role = "", unit = "", digits = 2} = definition;
  if (group === "scopes") {
    row.dataset.slot = definition.slot;
    row.append(inputField("Excel 口径列名", "name", name), inputField("图表用途", "role", role, roles),
      inputField("数值格式", "format", definition.format || "metric", [["metric", "跟随指标"], ["percent", "百分比"]]));
  } else {
    row.append(inputField("编码", "id", id), inputField("Excel 名称", "name", name));
    if (group === "metrics") {
      row.append(inputField("单位", "unit", unit), inputField("小数位", "digits", digits),
        inputField("数值格式", "format", definition.format || "number", formats));
      const format = row.querySelector('[data-key="format"]');
      const unitInput = row.querySelector('[data-key="unit"]');
      const adjustUnit = () => {
        unitInput.readOnly = format.value === "percent";
        if (unitInput.readOnly) unitInput.value = "%";
      };
      format.addEventListener("change", adjustUnit);
      adjustUnit();
    }
  }
  const remove = node("button", "移除");
  remove.type = "button";
  remove.addEventListener("click", () => { row.remove(); editorDirty = true; });
  row.append(remove);
  $(`${group}-editor`).append(row);
  return row;
}

function renderEditor() {
  const config = settings.config;
  editorBaseline = JSON.stringify(config);
  editorDirty = false;
  $("header-fields").replaceChildren(inputField("工作表名", "sheet", config.sheet),
    inputField("第四维度名称", "scopeLabel", config.scopeLabel), ...Object.entries(dimensions)
    .map(([key, label]) => inputField(label, key, config.headers[key])));
  for (const group of ["scopes", "companies", "metrics"]) {
    $(`${group}-editor`).replaceChildren();
    config[group].forEach((item) => addEditor(group, item));
  }
}

function fieldsOf(container) {
  return Object.fromEntries([...container.querySelectorAll("[data-key]")].map((field) =>
    [field.dataset.key, field.type === "number" ? field.valueAsNumber : field.value]));
}

function readEditor() {
  const {sheet, scopeLabel, ...headers} = fieldsOf($("header-fields"));
  const parsed = {sheet, scopeLabel, headers};
  for (const group of ["companies", "metrics", "scopes"]) {
    parsed[group] = [...$(`${group}-editor`).children].map((row) => ({...fieldsOf(row), ...(row.dataset.slot ? {slot: Number(row.dataset.slot)} : {})}));
  }
  return parsed;
}

function bulkPaste(group) {
  const field = $(`${group}-paste`);
  const lines = field.value.split(/\r?\n/).filter((line) => line.trim());
  if (!lines.length) throw new Error("请先粘贴数据行");
  const existing = new Set(readEditor()[group].map(({id}) => id.trim()));
  const isMetric = group === "metrics";
  if (existing.size + lines.length > (isMetric ? 2000 : 4000)) throw new Error("超出可配置数量");
  const entries = lines.map((line, index) => {
    const columns = line.split("\t").map((cell) => cell.trim());
    const [id, name, unit, format, digits] = columns;
    if (columns.length !== (isMetric ? 5 : 2) || !/^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(id) || !name || existing.has(id)) {
      throw new Error(`粘贴第 ${index + 1} 行的列数、编码或名称无效，或编码已存在`);
    }
    existing.add(id);
    if (!isMetric) return {id, name};
    const kind = {"数值": "number", "百分比": "percent", number: "number", percent: "percent"}[format];
    if (!["number", "percent"].includes(kind) || (kind === "number" && !unit) || !/^[0-8]$/.test(digits)) {
      throw new Error(`粘贴第 ${index + 1} 行的单位、数值格式或小数位无效`);
    }
    return {id, name, unit, format: kind, digits: Number(digits)};
  });
  entries.forEach((entry) => addEditor(group, entry));
  editorDirty = true;
  field.value = "";
  status(`已添加 ${integer.format(entries.length)} 项，请保存模板配置`, false, "config");
}

async function reloadSettings(resetEditor = false) {
  settings = await call("get_config");
  updateHeader();
  fillFilters();
  if (resetEditor || !editorDirty) renderEditor();
}

function uploadProgress(done, total) {
  const bar = $("progress");
  bar.hidden = false;
  bar.max = total;
  bar.value = done;
  status(`正在上传 Excel · ${Math.floor(done / total * 100)}%`, false, "import");
}

function base64(bytes) {
  let text = "";
  for (let index = 0; index < bytes.length; index += 0x4000) {
    text += String.fromCharCode(...bytes.subarray(index, index + 0x4000));
  }
  return btoa(text);
}

function importBusy(active) {
  uploadBusy = active;
  importForm.setAttribute("aria-busy", String(active));
  $("workbook").disabled = active || Boolean(pendingImport);
  importForm.querySelector('[type="submit"]').disabled = active || Boolean(pendingImport);
  $("duplicate-review").querySelectorAll("button").forEach((button) => { button.disabled = active; });
}

function renderDuplicates(result) {
  $("duplicate-review").hidden = false;
  $("duplicate-summary").textContent = `校验了 ${integer.format(result.rows)} 行，有 ${integer.format(result.newRows)} 个新增键、${integer.format(result.existing)} 个库内重复键、${integer.format(result.withinFile)} 条文件内重复行。`;
  const companies = names("companies"), metrics = names("metrics");
  $("duplicate-examples").replaceChildren(...result.examples.map(([period, company, metric, copies, existing]) =>
    node("li", `${period} · ${companies.get(company)?.name || company} · ${metrics.get(metric)?.name || metric}${existing ? " · 已在库中" : ""}${copies > 1 ? ` · 文件内 ${copies} 行` : ""}`)));
  $("duplicate-title").focus();
}

function clearPending() {
  pendingImport = null;
  $("duplicate-review").hidden = true;
  $("workbook").value = "";
}

async function commitUpload(token, mode) {
  status("正在写入数据库…", false, "import");
  const result = await call("apply_import", {token, mode});
  clearPending();
  $("import-outcome").textContent = `批次 ${result.batchId} 已完成。新增 ${integer.format(result.added)} 条，覆盖 ${integer.format(result.replaced)} 条，跳过 ${integer.format(result.skipped)} 条。`;
  status("导入完成", false, "import");
  await reloadSettings();
}

async function startUpload(file) {
  if (!file || uploadBusy) return;
  let token;
  importBusy(true);
  $("import-outcome").textContent = "";
  try {
    status("正在准备上传…", false, "import");
    const job = await call("begin_upload", {filename: file.name, size: file.size});
    token = job.token;
    uploadProgress(0, file.size);
    for (let offset = 0; offset < file.size; offset += job.chunkSize) {
      const bytes = new Uint8Array(await file.slice(offset, offset + job.chunkSize).arrayBuffer());
      const args = {token, offset, content: base64(bytes)};
      try { await call("upload_chunk", args); }
      catch (error) { if (!error.retryable) throw error; await call("upload_chunk", args); }
      uploadProgress(offset + bytes.length, file.size);
    }
    $("progress").hidden = true;
    status("正在校验表头、数据和重复键…", false, "import");
    const report = await call("preview_import", {token});
    if (report.needsConfirmation) {
      pendingImport = token;
      renderDuplicates(report);
      status("请选择重复记录的处理方式", false, "import");
    } else {
      await commitUpload(token, "append");
    }
  } catch (error) {
    if (token && !pendingImport) await call("cancel_import", {token}).catch(() => {});
    fail(error, "import");
  } finally {
    $("progress").hidden = true;
    importBusy(false);
  }
}

async function settleImport(mode) {
  if (!pendingImport || uploadBusy) return;
  const token = pendingImport;
  importBusy(true);
  try {
    if (mode === "cancel") {
      await call("cancel_import", {token});
      clearPending();
      status("已取消导入", false, "import");
    } else await commitUpload(token, mode);
  } catch (error) {
    fail(error, "import");
  } finally {
    importBusy(false);
  }
}

async function downloadTemplate() {
  try {
    const payload = await call("workbook_template");
    const bytes = Uint8Array.from(atob(payload.content), (character) => character.charCodeAt(0));
    const blob = new Blob([bytes], {type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
    const url = URL.createObjectURL(blob);
    const link = node("a");
    link.href = url;
    link.download = payload.name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    status("已生成当前配置的 Excel 模板", false, "import");
  } catch (error) { fail(error, "import"); }
}

function defaultRange() {
  const now = new Date();
  chartsForm.elements.start.value = `${now.getFullYear()}-01`;
  chartsForm.elements.end.value = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

queryForm.addEventListener("submit", (event) => { event.preventDefault(); if (settings) refreshRows({...Object.fromEntries(new FormData(queryForm)), page: 1}); });
queryForm.addEventListener("reset", () => { setTimeout(() => { if (settings) refreshRows({page: 1}); }, 0); });
$("previous").onclick = () => refreshRows({...lastQuery, page: lastResult.page - 1});
$("next").onclick = () => refreshRows({...lastQuery, page: lastResult.page + 1});
chartsForm.addEventListener("submit", (event) => { event.preventDefault(); if (settings) refreshCharts(); });
chartsForm.addEventListener("change", (event) => { if (settings && event.target.name === "mode") refreshCharts(); });
$("add-metric").onclick = () => {
  const id = $("chart-metric").value;
  if (!settings || !id || selectedMetrics.length >= 5 || selectedMetrics.includes(id)) return;
  selectedMetrics.push(id);
  metricButtons();
  refreshCharts();
};
document.querySelectorAll("[data-add]").forEach((button) => button.addEventListener("click", () => {
  const group = button.dataset.add;
  if (!settings) return;
  const present = new Set([...$(`${group}-editor`).children].map((row) => Number(row.dataset.slot)));
  const slot = Array.from({length: 10}, (_, index) => index + 1).find((item) => !present.has(item));
  if (group === "scopes" && !slot) return status("最多可以配置 10 个口径", true, "config");
  editorDirty = true;
  addEditor(group, {slot}).querySelector("input").focus();
}));
document.querySelectorAll("[data-paste]").forEach((button) => button.addEventListener("click", () => {
  if (!settings) return;
  try { bulkPaste(button.dataset.paste); } catch (error) { fail(error, "config"); }
}));
$("restore-config").onclick = () => { if (settings) { renderEditor(); status("已恢复当前已保存的配置", false, "config"); } };
configForm.addEventListener("input", (event) => { if (event.target.dataset.key) editorDirty = true; });
configForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!settings) return;
  if (JSON.stringify(settings.config) !== editorBaseline) {
    status("已保存的模板已变化，请先恢复当前配置，再重新编辑。", true, "config");
    return;
  }
  const button = configForm.querySelector('[type="submit"]');
  button.disabled = true;
  const draft = readEditor();
  try {
    const result = await call("save_config", {config: draft, revision: settings.revision});
    settings = {...settings, ...result};
    updateHeader(); fillFilters(); renderEditor();
    status("模板配置已保存", false, "config");
  } catch (error) { fail(error, "config"); }
  finally { button.disabled = false; }
});
importForm.addEventListener("submit", (event) => { event.preventDefault(); if (settings) startUpload($("workbook").files[0]); });
$("skip-duplicates").onclick = () => settleImport("skip");
$("replace-duplicates").onclick = () => settleImport("replace");
$("cancel-import").onclick = () => settleImport("cancel");
$("download-template").onclick = () => downloadTemplate();
window.addEventListener("hashchange", showPage);

defaultRange();
showPage();
status("正在连接本机数据…");
reloadSettings(true).then(showPage).catch((error) => fail(error));
