"use strict";

const SERVER = "fslite-metrics";
const ratioScopes = new Set(["yoy_growth", "mom_growth", "budget_progress"]);
const byId = (id) => document.getElementById(id);
const fields = [...document.querySelectorAll("select")];
const integer = new Intl.NumberFormat("zh-CN");
const decimal = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 4});
const percent = new Intl.NumberFormat("zh-CN", {style: "percent", maximumFractionDigits: 2});
let catalog;
let result;
let selection;

async function call(tool, args) {
  const mcp = await window.claude?.use("mcp");
  if (!mcp) throw new Error("请从本机 Magpie 打开此 Artifact，以连接本地 MCP。");
  const {payload} = await mcp.callTool(SERVER, tool, args, {cache: false});
  return payload;
}

function message(value, error = false) {
  byId("status").textContent = value;
  byId("status").toggleAttribute("data-error", error);
}

function showError(error) {
  message(error.result?.content?.find((item) => item.type === "text")?.text || error.message, true);
}

function selectOptions(id, choices) {
  byId(id).replaceChildren(...choices.map(([value, label]) => new Option(label, value)));
}

function mode() {
  const kind = byId("kind").value;
  byId("period-field").hidden = kind === "trend";
  byId("company-field").hidden = kind === "companies";
  byId("metric-field").hidden = kind === "report";
  byId("scope-field").hidden = kind === "report";
}

function parameters(page) {
  return {kind: byId("kind").value, period: byId("period").value, company: Number(byId("company").value),
          metric: Number(byId("metric").value), scope: byId("scope").value, page};
}

function display(value, unit, scope) {
  if (value === null) return "空";
  return (unit === "%" || ratioScopes.has(scope) ? percent : decimal).format(value);
}

function drawTrend() {
  if (!result || selection.kind !== "trend" || !result.rows.some(([, value]) => value !== null)) return;
  const canvas = byId("trend");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (width < 110 || !height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const numbers = result.rows.filter(([, value]) => value !== null).map(([, value]) => Number(value));
  const unit = catalog.metrics.find(([id]) => id === selection.metric)[2];
  const low = Math.min(0, ...numbers);
  const interval = Math.max(0, ...numbers) - low || 1;
  const left = 65, right = width - 27, top = 16, bottom = height - 30;
  const x = (index) => left + index / Math.max(1, result.rows.length - 1) * (right - left);
  const y = (number) => bottom - (number - low) / interval * (bottom - top);
  ctx.font = "11px system-ui";
  ctx.textAlign = "right";
  ctx.fillStyle = "#46556b";
  for (let step = 0; step < 4; step += 1) {
    const value = low + interval * step / 3;
    const line = y(value);
    ctx.strokeStyle = "#dce3ec";
    ctx.beginPath(); ctx.moveTo(left, line); ctx.lineTo(right, line); ctx.stroke();
    ctx.fillText(display(value, unit, selection.scope), left - 7, line + 4, left - 8);
  }
  ctx.textAlign = "center";
  const ticks = Math.min(result.rows.length, Math.max(2, Math.floor((right - left) / 75)));
  for (let tick = 0; tick < ticks; tick += 1) {
    const index = Math.round(tick * (result.rows.length - 1) / Math.max(1, ticks - 1));
    ctx.fillText(result.rows[index][0], x(index), height - 8);
  }
  ctx.strokeStyle = "#2759ca";
  ctx.fillStyle = ctx.strokeStyle;
  ctx.lineWidth = 2;
  result.rows.forEach(([, value], index) => {
    if (value === null) return;
    const px = x(index), py = y(Number(value));
    ctx.beginPath();
    if (index && result.rows[index - 1][1] !== null) {
      ctx.moveTo(x(index - 1), y(Number(result.rows[index - 1][1]))); ctx.lineTo(px, py); ctx.stroke();
    } else {
      ctx.arc(px, py, 2.5, 0, Math.PI * 2); ctx.fill();
    }
  });
}

function render() {
  const {kind, metric, scope} = selection;
  const [, metricName, unit] = catalog.metrics.find(([id]) => id === metric);
  const companyName = catalog.companies.find(([id]) => id === selection.company)[1];
  const isReport = kind === "report";
  const showTrend = kind === "trend" && result.rows.some(([, value]) => value !== null);
  const firstColumn = kind === "trend" ? "期数" : "公司";
  const scopeLabel = catalog.scopes.find(([key]) => key === scope)[1];
  const valueUnit = ratioScopes.has(scope) ? "%" : unit;
  const columns = isReport ? ["指标", "单位", ...catalog.scopes.map(([, label]) => label)] : [firstColumn, `${scopeLabel} (${valueUnit})`];
  byId("results").hidden = false;
  byId("chart-panel").hidden = !showTrend;
  byId("pagination").hidden = !isReport;
  byId("count").textContent = integer.format(result.total);
  byId("sql").textContent = `${decimal.format(result.sqlMs)} ms`;
  byId("table-title").textContent = isReport ? `${companyName} · ${selection.period} 月报` : `查询明细 · ${metricName}`;
  byId("chart-title").textContent = `${companyName} · ${metricName} · ${scopeLabel}`;
  byId("trend").setAttribute("aria-label", byId("chart-title").textContent);
  const headings = document.createElement("tr");
  columns.forEach((label, index) => {
    const th = document.createElement("th");
    th.scope = "col"; th.textContent = label;
    if (index >= (isReport ? 2 : 1)) th.className = "amount";
    headings.append(th);
  });
  byId("columns").replaceChildren(headings);
  const body = document.createDocumentFragment();
  result.rows.forEach((item) => {
    const row = body.appendChild(document.createElement("tr"));
    const textColumns = isReport ? 2 : 1;
    item.forEach((value, index) => {
      const cell = row.insertCell();
      if (index < textColumns) cell.textContent = value;
      else {
        cell.className = "amount";
        cell.textContent = display(value, isReport ? item[1] : unit, isReport ? catalog.scopes[index - 2][0] : scope);
      }
    });
  });
  if (!result.total) {
    const cell = body.appendChild(document.createElement("tr")).insertCell();
    cell.colSpan = columns.length;
    cell.textContent = "这个筛选条件下暂无记录";
  }
  byId("rows").replaceChildren(body);
  byId("page-label").textContent = `第 ${result.page} / ${Math.max(1, Math.ceil(result.total / result.pageSize))} 页`;
  if (showTrend) drawTrend();
}

function busy(active) {
  fields.forEach((field) => { field.disabled = active; });
  byId("search").disabled = active;
  byId("prev").disabled = active || !result || result.page <= 1;
  byId("next").disabled = active || !result || result.page * result.pageSize >= result.total;
  byId("results").setAttribute("aria-busy", String(active));
}

async function search(args) {
  const started = performance.now();
  busy(true);
  message("正在查询…");
  byId("elapsed").textContent = "…";
  try {
    const data = await call("query", args);
    selection = args;
    result = data;
    render();
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    byId("elapsed").textContent = `${decimal.format(Math.round(performance.now() - started))} ms`;
    message("查询完成");
  } catch (error) {
    showError(error);
  } finally {
    busy(false);
  }
}

async function load() {
  busy(true);
  try {
    catalog = await call("catalog", {});
    selectOptions("period", catalog.periods.map((period) => [period, period]));
    selectOptions("company", catalog.companies);
    selectOptions("metric", catalog.metrics.map(([id, name, unit]) => [id, `${name} (${unit})`]));
    selectOptions("scope", catalog.scopes);
    byId("dataset").textContent = `${integer.format(catalog.count)} 条 · ${catalog.periods.at(-1)} 至 ${catalog.periods[0]} · ${catalog.metrics.length} 个指标`;
    await search(parameters(1));
  } catch (error) {
    showError(error);
    byId("dataset").textContent = "数据集尚未连接，请刷新页面重试";
  }
}

byId("kind").addEventListener("change", mode);
byId("controls").addEventListener("submit", (event) => { event.preventDefault(); search(parameters(1)); });
byId("prev").addEventListener("click", () => search({...selection, page: result.page - 1}));
byId("next").addEventListener("click", () => search({...selection, page: result.page + 1}));
new ResizeObserver(drawTrend).observe(byId("chart-panel"));
mode();
load();
