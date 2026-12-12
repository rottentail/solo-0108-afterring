const canvas = document.querySelector("#parallel-canvas");
const LANE_COLORS = ["#a7e7cc", "#8fc7ff", "#ffc080", "#e3a7f0"];
let shown;

function laneColor(index) {
  return LANE_COLORS[index % LANE_COLORS.length];
}

function drawLane(ctx, item, index, box) {
  const {x, top, width, height, span, start} = box;
  const toX = time => x + (time - start) * width / span;
  ctx.fillStyle = "#18201f";
  ctx.fillRect(x, top, width, height);
  // 起录前空白
  if (item.blank[1] > item.blank[0]) {
    ctx.fillStyle = "rgba(164,180,177,.28)";
    ctx.fillRect(toX(item.blank[0]), top, toX(item.blank[1]) - toX(item.blank[0]), height);
  }
  // 缺块断线（按块时间换算到同一时间轴）
  const {origin_us, period_us, width: blockWidth} = item.geometry;
  const blockSpan = period_us * blockWidth;
  ctx.fillStyle = "rgba(255,192,128,.22)";
  for (const [a, b] of item.missing) {
    const left = toX(origin_us + a * blockSpan);
    const right = toX(origin_us + b * blockSpan);
    ctx.fillRect(left, top, Math.max(1, right - left), height);
  }
  const mid = top + height / 2;
  ctx.strokeStyle = "rgba(164,180,177,.35)";
  ctx.setLineDash([4, 4]);
  ctx.beginPath(); ctx.moveTo(x, mid); ctx.lineTo(x + width, mid); ctx.stroke();
  ctx.setLineDash([]);

  let peak = 1;
  for (const [, value] of item.points) peak = Math.max(peak, Math.abs(value));
  const toY = value => mid - value / peak * height * 0.36;
  const color = laneColor(index);
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  let previousBlock = null;
  for (const [time, value, , blockIndex] of item.points) {
    const px = toX(time);
    const py = toY(value);
    // 块号不连续即跨过缺块，曲线在此断线
    if (previousBlock === null || blockIndex !== previousBlock) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
    previousBlock = blockIndex;
  }
  ctx.stroke();
  for (const [time, value] of item.points) {
    if (value === 0) {
      ctx.beginPath();
      ctx.arc(toX(time), mid, 2.4, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  ctx.fillStyle = color;
  ctx.font = "600 12px system-ui, sans-serif";
  ctx.textBaseline = "top";
  ctx.fillText(item.track, x + 6, top + 4);
}

function plot() {
  const ratio = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const width = rect.width || 600;
  const height = rect.height || 260;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  ctx.fillStyle = "#111819";
  ctx.fillRect(0, 0, width, height);
  if (!shown) return;
  const {start_us, end_us, traces, common} = shown;
  const span = end_us - start_us;
  const toX = time => (time - start_us) * width / span;
  const laneHeight = Math.min(120, (height - 26) / traces.length);
  traces.forEach((item, index) => {
    drawLane(ctx, item, index, {x: 0, top: index * laneHeight, width, height: laneHeight - 4, span, start_us});
  });
  const axisTop = traces.length * laneHeight;
  ctx.strokeStyle = "#354245";
  ctx.beginPath(); ctx.moveTo(0, axisTop); ctx.lineTo(width, axisTop); ctx.stroke();
  ctx.fillStyle = "#a4b4b1";
  ctx.font = "11px system-ui, sans-serif";
  ctx.textBaseline = "top";
  const ticks = 6;
  for (let i = 0; i <= ticks; i++) {
    const time = start_us + Math.round(span * i / ticks);
    const px = toX(time);
    ctx.beginPath(); ctx.moveTo(px, axisTop); ctx.lineTo(px, axisTop + 4); ctx.stroke();
    ctx.fillText(`${time} μs`, Math.min(px, width - 58), axisTop + 6);
  }
  // 共同有数据的时间段在顶部画绿带
  ctx.fillStyle = "rgba(167,231,204,.55)";
  for (const [a, b] of common) ctx.fillRect(toX(a), 0, Math.max(2, toX(b) - toX(a)), 3);
}

export function render(data, fixed) {
  shown = data;
  document.querySelector("#parallel-label").textContent =
    `${fixed ? "固定" : "现行"}视图 · 修订 ${data.seq} · ${data.traces.length} 道 · 区间 [${data.start_us}, ${data.end_us}) 微秒`;
  const facts = [];
  for (const item of data.traces) {
    const missing = item.missing.length ? item.missing.map(([a, b]) => `块[${a},${b})`).join("、") : "无缺块";
    facts.push(`${item.track}：块 [${item.blocks[0]}, ${item.blocks[1]}) · 修订 ${item.revisions.join("/") || "—"}`
      + ` · 零样点 ${item.zero_samples} · 缺块 ${missing} · 空白 [${item.blank[0]}, ${item.blank[1]})`);
  }
  facts.push(data.common.length
    ? `共同有数据：${data.common.map(([a, b]) => `[${a}, ${b})`).join("、")}`
    : "共同有数据：无");
  document.querySelector("#parallel-facts").replaceChildren(
    ...facts.map(text => Object.assign(document.createElement("p"), {textContent: text})));
  document.querySelector("#parallel-note").textContent =
    "灰底为起录前空白，橙带为缺块断线，零值样点以圆点标出，顶部绿带为共同有数据段";
  plot();
}

export function syncTracks(tracks, selected) {
  const box = document.querySelector("#parallel-tracks");
  if (!tracks.length) {
    box.replaceChildren(Object.assign(document.createElement("p"), {className: "hint", textContent: "登记采集道后在此选择。"}));
    return;
  }
  const checks = tracks.map(item => {
    const label = document.createElement("label");
    label.className = "trace-pick";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.name = "track";
    input.value = item.track;
    input.checked = selected.includes(item.track);
    label.append(input, document.createTextNode(item.track));
    return label;
  });
  box.replaceChildren(...checks);
  box.querySelectorAll("input").forEach(input => input.addEventListener("change", () => {
    if (input.checked && box.querySelectorAll("input:checked").length > 4) input.checked = false;
  }));
}

new ResizeObserver(plot).observe(canvas);
