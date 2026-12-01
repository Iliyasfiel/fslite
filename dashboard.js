"use strict";

const SERVER = "fslite-bi-demo";
const byId = (id) => document.getElementById(id);
const form = byId("filters");
const results = byId("results");
const number = new Intl.NumberFormat("zh-CN");
const money = new Intl.NumberFormat("zh-CN", {style: "currency", currency: "CNY"});
let applied = {};
let currentPage = 1;
let dashboard = null;

async function call(tool, args) {
  const mcp = await window.claude?.use("mcp");
  if (mcp) {
    const {payload} = await mcp.callTool(SERVER, tool, args, {cache: false});
    return payload;
  }
  if (window.origin !== "http://127.0.0.1:38456") {
    byId("local-preview").hidden = false;
    throw new Error("当前 Magpie 版本没有提供页面 MCP 接口。可继续使用本机 BI 预览。");
  }
  byId("connection").textContent = "DuckDB · 本机兼容模式";
  let response;
  try {
    response = await fetch("/bi", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({tool, args}),
    });
  } catch {
    throw new Error("无法连接本机兼容桥接，请启动 local_bridge.py 后刷新。");
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result.payload;
}

function status(message, error = false) {
  byId("status").textContent = message;
  byId("status").toggleAttribute("data-error", error);
}

function report(error) {
  const messages = {
    server_not_connected: "Magpie Library 未找到 fslite-bi-demo，请检查本地 MCP 注册。",
    not_in_manifest: "请在 Magpie 的权限设置里允许本页使用本地销售 MCP。",
    blocked_by_policy: "Magpie 当前没有启用本地销售 MCP。",
  };
  const detail = error.result?.content?.find((block) => block.type === "text")?.text;
  status(messages[error.code] || detail || error.message || String(error), true);
}

function options(select, values, placeholder, selected = select.value) {
  select.replaceChildren(new Option(placeholder, ""), ...values.map((value) => new Option(value, value)));
  if (values.includes(selected)) select.value = selected;
}

function empty(container) {
  const message = document.createElement("p");
  message.className = "empty";
  message.textContent = "当前范围暂无数据";
  container.replaceChildren(message);
}

function drawTrend(series) {
  const container = byId("trend");
  if (!series.length) return empty(container);
  const canvas = document.createElement("canvas");
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", `月度销售额。${series.map(([label, value]) => `${label} ${money.format(value)}`).join("，")}`);
  container.replaceChildren(canvas);
  const scale = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (width < 80) return;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const context = canvas.getContext("2d");
  context.scale(scale, scale);
  const values = series.map(([, value]) => Number(value));
  const low = Math.min(0, ...values);
  const high = Math.max(0, ...values);
  const range = high - low || 1;
  const left = 58, right = width - 22, top = 12, bottom = height - 29;
  const y = (value) => bottom - (value - low) / range * (bottom - top);
  const x = (index) => series.length === 1 ? (left + right) / 2 : left + index / (series.length - 1) * (right - left);
  const compact = new Intl.NumberFormat("zh-CN", {notation: "compact", maximumFractionDigits: 1});
  context.font = "11px system-ui";
  context.textAlign = "right";
  for (let i = 0; i <= 3; i++) {
    const value = low + (range * i / 3);
    const row = y(value);
    context.strokeStyle = "#dce3ec";
    context.beginPath(); context.moveTo(left, row); context.lineTo(right, row); context.stroke();
    context.fillStyle = "#49576c";
    context.fillText(compact.format(value), left - 7, row + 4);
  }
  context.textAlign = "center";
  const labelCount = Math.min(series.length, Math.max(2, Math.floor((right - left) / 75)));
  for (let i = 0; i < labelCount; i++) {
    const index = labelCount === 1 ? 0 : Math.round(i * (series.length - 1) / (labelCount - 1));
    context.fillText(series[index][0], x(index), height - 7);
  }
  context.strokeStyle = "#2759ca";
  context.lineWidth = 2;
  context.beginPath();
  values.forEach((value, index) => {
    if (index === 0) context.moveTo(x(index), y(value));
    else context.lineTo(x(index), y(value));
  });
  context.stroke();
  if (values.length === 1) {
    context.fillStyle = "#2759ca";
    context.beginPath(); context.arc(x(0), y(values[0]), 3.5, 0, Math.PI * 2); context.fill();
  }
}

function drawCategories(series) {
  const container = byId("categories");
  if (!series.length) return empty(container);
  const values = series.map(([, value]) => Number(value));
  const low = Math.min(0, ...values);
  const high = Math.max(0, ...values);
  const range = high - low || 1;
  const zero = -low / range;
  container.replaceChildren(...series.map(([name, value]) => {
    const row = document.createElement("div");
    const label = document.createElement("div");
    label.className = "bar-label";
    for (const valueText of [name, money.format(value)]) {
      const text = document.createElement("span");
      text.textContent = valueText;
      label.append(text);
    }
    const track = document.createElement("span");
    track.className = "bar-track";
    track.setAttribute("aria-hidden", "true");
    const bar = document.createElement("i");
    bar.style.width = `${Math.abs(Number(value)) / range * 100}%`;
    bar.style.left = `${Math.min(zero, (Number(value) - low) / range) * 100}%`;
    track.append(bar);
    row.append(label, track);
    return row;
  }));
}

function render(data) {
  dashboard = data;
  results.hidden = false;
  currentPage = data.page;
  options(form.elements.region, data.regions, "全部区域", applied.region ?? "");
  options(form.elements.category, data.category_options, "全部品类", applied.category ?? "");
  options(byId("file"), data.files, data.files.length ? "请选择文件" : "暂无文件");
  byId("latest").textContent = data.latest ? `最近导入 ${data.latest[0]} · ${number.format(data.latest[1])} 条` : "尚未导入";
  byId("total").textContent = money.format(data.total);
  byId("count").textContent = number.format(data.count);
  byId("page-label").textContent = `第 ${data.page} / ${data.pages} 页`;
  const table = byId("rows");
  table.replaceChildren();
  for (const row of data.rows) {
    const tr = table.insertRow();
    row.forEach((value, index) => {
      const cell = tr.insertCell();
      if (index === 3) cell.className = "amount";
      cell.textContent = index === 3 ? money.format(value) : value;
    });
  }
  if (!data.rows.length) {
    const cell = table.insertRow().insertCell();
    cell.colSpan = 4;
    cell.className = "empty";
    cell.textContent = data.latest ? "没有符合条件的明细" : "可先导入示例或工作簿";
  }
  drawTrend(data.months);
  drawCategories(data.categories);
}

async function run(message, operation) {
  const buttons = [...document.querySelectorAll("button")];
  buttons.forEach((button) => { button.disabled = true; });
  results.setAttribute("aria-busy", "true");
  status(message);
  try { status(await operation()); }
  catch (error) { report(error); }
  finally {
    buttons.forEach((button) => { button.disabled = false; });
    byId("import").disabled = !byId("file").value;
    byId("prev").disabled = currentPage <= 1;
    byId("next").disabled = currentPage >= (dashboard?.pages || 1);
    if (!dashboard) byId("latest").textContent = "尚未连接";
    results.setAttribute("aria-busy", "false");
  }
}

async function refresh(page, filters = applied) {
  const data = await call("dashboard", {...filters, page});
  applied = filters;
  render(data);
  return `查询完成，共 ${number.format(data.count)} 条`;
}

function runImport(sample) {
  run("正在校验并导入工作簿…", async () => {
    const filename = sample ? "" : byId("file").value;
    const result = await call("import_excel", {filename, sample});
    await refresh(1, {});
    for (const name of ["start", "end"]) form.elements[name].value = "";
    return result.duplicate ? `文件已导入过，共 ${number.format(result.rows)} 条` : `导入完成，新增 ${number.format(result.rows)} 条`;
  });
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  run("正在查询…", () => refresh(1, Object.fromEntries(new FormData(form))));
});
form.addEventListener("reset", (event) => {
  event.preventDefault();
  for (const input of form.querySelectorAll("input, select")) input.value = "";
  run("正在查询…", () => refresh(1, {}));
});
byId("file").addEventListener("change", () => { byId("import").disabled = !byId("file").value; });
byId("refresh").addEventListener("click", () => run("正在刷新…", () => refresh(currentPage)));
byId("sample").addEventListener("click", () => runImport(true));
byId("import").addEventListener("click", () => runImport(false));
byId("prev").addEventListener("click", () => run("正在查上一页…", () => refresh(currentPage - 1)));
byId("next").addEventListener("click", () => run("正在查下一页…", () => refresh(currentPage + 1)));
new ResizeObserver(() => { if (dashboard) drawTrend(dashboard.months); }).observe(byId("trend"));
run("正在连接本地查询工具…", () => refresh(1));
