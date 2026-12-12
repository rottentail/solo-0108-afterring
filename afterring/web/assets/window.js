const canvas = document.querySelector("#trace");
let shown;

function plot() {
  const ratio = window.devicePixelRatio || 1;
  const {width, height} = canvas.getBoundingClientRect();
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  ctx.strokeStyle = "#354245";
  for (const y of [0.15, 0.5, 0.85]) {
    ctx.beginPath(); ctx.moveTo(0, height * y); ctx.lineTo(width, height * y); ctx.stroke();
  }
  if (!shown) return;
  const {blocks, start, end, geometry, missing, archived_to = 0} = shown;
  const span = end - start;
  ctx.fillStyle = "#594732";
  for (const [a, b] of missing) ctx.fillRect((a-start)*width/span, 0, (b-a)*width/span, height);
  ctx.fillStyle = "#2b3f52";
  for (let i = start; i < Math.min(archived_to, end); i++) {
    ctx.fillRect((i-start)*width/span, 0, width/span, height);
  }
  let peak = 1;
  for (const block of blocks) for (const value of block.samples) peak = Math.max(peak, Math.abs(value));
  ctx.strokeStyle = "#a7e7cc";
  ctx.fillStyle = "#a7e7cc";
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  let previous = start - 2;
  for (const item of blocks) {
    item.samples.forEach((value, i) => {
      const x = (item.index - start + (i + 0.5)/geometry.width) * width/span;
      const y = height * (0.5 - value / peak * 0.39);
      if (i === 0 && item.index !== previous + 1) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
      if (geometry.width === 1) ctx.fillRect(x - 1, y - 1, 2, 2);
    });
    previous = item.index;
  }
  ctx.stroke();
  document.querySelector("#trace-note").textContent = `样点值 ±${peak} · 块 [${start}, ${end}) · 橙色区间为缺块 · 蓝色区间为已归档`;
}

export function render(data, fixed) {
  shown = data;
  const {geometry, seq, sealed_to, missing, continuous_to, present, start, end, blocks,
    archived = 0, archived_to = 0} = data;
  document.querySelector("#view-label").textContent = `${fixed ? "固定" : "现行"}视图 · 修订 ${seq}`;
  document.querySelector("#geometry").textContent = `${geometry.track} · 原点 ${geometry.origin_us} 微秒 · 间隔 ${geometry.period_us} 微秒 · 每块 ${geometry.width} 点`;
  const facts = [`已收到 ${present} 块`, `连续至 ${continuous_to}`, `封存至 ${sealed_to}`,
    archived ? `归档至 ${archived_to}（${archived} 块）` : null,
    missing.length ? `缺块 ${missing.map(([a,b]) => `[${a}, ${b})`).join("、")}` : "窗口完整"].filter(Boolean);
  document.querySelector("#facts").replaceChildren(...facts.map(text => Object.assign(document.createElement("p"), {textContent: text})));
  const byIndex = new Map(blocks.map(item => [item.index, item]));
  const labels = [];
  for (let i = start; i < end; i++) {
    const block = byIndex.get(i);
    const archive = !block && i < archived_to;
    const label = document.createElement("span");
    label.className = `block${block ? "" : " missing"}${archive ? " archived" : ""}${i < sealed_to ? " sealed" : ""}`;
    label.textContent = i;
    label.title = block ? `块 ${i}，修订 ${block.seq}${i < sealed_to ? "，已封存" : ""}`
      : archive ? `块 ${i}，已归档` : `块 ${i}，缺块`;
    labels.push(label);
  }
  document.querySelector("#blocks").replaceChildren(...labels);
  plot();
}

new ResizeObserver(plot).observe(canvas);
