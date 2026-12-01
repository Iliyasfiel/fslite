"use strict";

window.monthlyCharts = (() => {
  const palette = ["#2759ca", "#087867", "#a94f16", "#8537a4", "#a12954"];
  const figures = new Map();
  const observer = new ResizeObserver((entries) => {
    for (const {target} of entries) {
      const data = figures.get(target);
      if (data) draw(target, data);
    }
  });

  function node(tag, value = "") {
    const element = document.createElement(tag);
    element.textContent = value;
    return element;
  }

  function draw(figure, {periods, series, chartFormat, unit, title}) {
    const canvas = figure.querySelector("canvas");
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (width < 110 || !height) return;
    const scale = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext("2d");
    ctx.scale(scale, scale);
    const values = series.flatMap(({values}) => values.filter((value) => value !== null).map(Number));
    const minimum = Math.min(0, ...values);
    const maximum = Math.max(0, ...values);
    const span = maximum - minimum || 1;
    const left = 66, right = width - 27, top = 18, bottom = height - 36;
    const x = (index) => periods.length === 1 ? (left + right) / 2 : left + index / (periods.length - 1) * (right - left);
    const y = (value) => bottom - (value - minimum) / span * (bottom - top);
    const format = new Intl.NumberFormat("zh-CN", {style: chartFormat,
      notation: chartFormat === "decimal" ? "compact" : "standard", maximumFractionDigits: 2});
    canvas.setAttribute("aria-label", `${title}${unit ? `，${unit}` : ""}。${series.map(({name}) => name).join("、")}。详细数值见下方数据表。`);
    ctx.font = "11px system-ui";
    ctx.textAlign = "right";
    ctx.fillStyle = "#475569";
    ctx.lineWidth = 1;
    for (let tick = 0; tick <= 4; tick += 1) {
      const value = minimum + span * tick / 4;
      const py = y(value);
      ctx.strokeStyle = "#dce3ec";
      ctx.beginPath(); ctx.moveTo(left, py); ctx.lineTo(right, py); ctx.stroke();
      ctx.fillText(format.format(value), left - 7, py + 4, left - 10);
    }
    ctx.textAlign = "center";
    const labels = Math.min(periods.length, Math.max(2, Math.floor((right - left) / 74)));
    for (let tick = 0; tick < labels; tick += 1) {
      const index = labels === 1 ? 0 : Math.round(tick * (periods.length - 1) / (labels - 1));
      ctx.fillText(periods[index], x(index), height - 13);
    }
    for (const {values: line, color} of series) {
      ctx.strokeStyle = ctx.fillStyle = color;
      ctx.lineWidth = 2;
      for (let index = 0; index < line.length; index += 1) {
        if (line[index] === null) continue;
        const px = x(index), py = y(Number(line[index]));
        ctx.beginPath();
        if (index && line[index - 1] !== null) {
          ctx.moveTo(x(index - 1), y(Number(line[index - 1])));
          ctx.lineTo(px, py);
          ctx.stroke();
        } else {
          ctx.arc(px, py, 2.5, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
  }

  function dataTable(periods, series, format, type) {
    const details = node("details");
    details.className = "vis-data";
    details.append(node("summary", "查看图表数据"));
    const scroll = node("div");
    scroll.className = "table-scroll";
    scroll.tabIndex = 0;
    const table = node("table"), head = node("thead"), body = node("tbody");
    const headings = head.insertRow();
    for (const name of ["期数", ...series.map(({name}) => name)]) {
      const cell = headings.appendChild(node("th", name));
      cell.scope = "col";
    }
    periods.forEach((period, index) => {
      const row = body.insertRow();
      row.insertCell().textContent = period;
      for (const item of series) {
        const suffix = type === "yoy" && item.sources[index] === "computed" ? "（计算）" : "";
        row.insertCell().textContent = format(item.values[index], item.metric, type === "yoy" ? {format: "percent"} : null) + suffix;
      }
    });
    table.append(head, body);
    scroll.append(table);
    details.append(scroll);
    return details;
  }

  function clear(container) {
    for (const figure of container.querySelectorAll("figure")) {
      observer.unobserve(figure);
      figures.delete(figure);
    }
    container.replaceChildren();
  }

  function section(container, periods, series, chartFormat, unit, title, type, format) {
    const figure = node("figure");
    const caption = node("figcaption", unit ? `单位 ${unit}` : "");
    const legend = node("ul");
    legend.className = "legend";
    for (const item of series) {
      const mark = node("i");
      mark.style.backgroundColor = item.color;
      mark.setAttribute("aria-hidden", "true");
      const line = node("li");
      line.append(mark, node("span", item.name));
      legend.append(line);
    }
    const canvas = node("canvas");
    canvas.setAttribute("role", "img");
    figure.append(caption, legend);
    if (series.some(({values}) => values.some((value) => value !== null))) {
      figure.append(canvas);
      figures.set(figure, {periods, series, chartFormat, unit, title});
      observer.observe(figure);
    } else figure.append(node("p", type === "yoy" ? "所选范围暂无可用同比。" : "所选范围暂无数据。"));
    figure.append(dataTable(periods, series, format, type));
    container.append(figure);
  }

  function render(absolute, yoy, result, metrics, format) {
    clear(absolute);
    clear(yoy);
    const groups = new Map();
    const comparisons = [];
    result.series.forEach(({metric, points}, index) => {
      const item = metrics.get(metric);
      const key = `${item.format}:${item.unit}`;
      const info = {metric: item, name: item.name, color: palette[index]};
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push({...info, values: points.map(([value]) => value)});
      comparisons.push({...info, values: points.map((point) => point[1]), sources: points.map((point) => point[2])});
    });
    for (const series of groups.values()) {
      const {format: kind, unit} = series[0].metric;
      section(absolute, result.periods, series, kind === "percent" ? "percent" : "decimal", unit, "绝对值趋势", "absolute", format);
    }
    section(yoy, result.periods, comparisons, "percent", "%", "同比增长趋势", "yoy", format);
  }

  return {render, clear};
})();
