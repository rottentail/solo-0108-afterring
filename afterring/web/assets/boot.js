import {api, download} from "./api.js";
import {job, status} from "./console.js";
import {render} from "./window.js";

const el = selector => document.querySelector(selector);
const picker = el("#window select");
const feedback = el("#feedback");
let ticket;
let displayed;

function report(text, error = false) {
  feedback.textContent = text;
  feedback.dataset.error = error;
}

function handle(selector, action, event = "click") {
  el(selector).addEventListener(event, async ev => {
    ev.preventDefault();
    const control = ev.submitter || ev.currentTarget;
    control.disabled = true;
    try { await action(ev.currentTarget); }
    catch (error) { report(error.message, true); }
    finally { control.disabled = false; }
  });
}

async function tracks() {
  const prior = picker.value;
  const data = await api("tracks", ticket ? {ticket} : {});
  picker.replaceChildren(...data.tracks.map(item => new Option(item.track, item.track)));
  if (data.tracks.some(item => item.track === prior)) picker.value = prior;
}

async function refresh() {
  if (picker.value) {
    const query = Object.fromEntries(new FormData(el("#window")));
    if (ticket) query.ticket = ticket;
    const data = await api("window", query);
    displayed = {...query, expected_seq: data.seq};
    render(data, Boolean(ticket));
  }
  await status();
}

handle("#window", refresh, "submit");
handle("#observe", async button => {
  if (ticket) {
    await api("observations", {}, {release: ticket});
    ticket = undefined;
  } else {
    ticket = (await api("observations", {}, {})).ticket;
  }
  button.textContent = ticket ? "释放观察票" : "固定观察票";
  await tracks(); await refresh();
});
handle("#export", async () => {
  if (!displayed) throw new Error("请先读取窗口");
  const data = await api("evidence", displayed);
  download(`afterring-${data.window.geometry.track}-${data.window.seq}.json`, data);
  report(`已导出修订 ${data.window.seq} 的窗口证据`);
});
handle("#verify", async input => {
  const file = input.files[0];
  if (!file) return;
  try {
    if (file.size > 512 * 1024) throw new Error("证据文件超界");
    const data = await api("verify", {}, JSON.parse(await file.text()));
    report(`证据通过 · ${data.track} · 修订 ${data.seq} · ${data.present} 块`);
  } finally { input.value = ""; }
}, "change");
handle("#register", async form => {
  const data = Object.fromEntries(new FormData(form));
  for (const key of ["origin_us", "period_us", "width"]) data[key] = Number(data[key]);
  const result = await api("tracks", {}, data);
  await tracks(); await refresh(); report(`已登记 ${result.track} · 修订 ${result.seq}`);
}, "submit");
handle("#batch", async form => {
  const data = Object.fromEntries(new FormData(form));
  data.blocks = JSON.parse(data.blocks);
  const result = await api("batches", {}, data);
  await refresh(); report(`${result.replayed ? "原回执" : "已提交"} · ${result.batch} · 修订 ${result.seq}`);
}, "submit");
handle("#receipt", async () => {
  const result = await api("receipts", {batch: el("#batch input").value});
  report(`批号 ${result.batch} · 修订 ${result.seq} · ${result.blocks} 块`);
});
handle("#seal", async form => {
  if (!picker.value) throw new Error("请先选择采集道");
  const data = await api("coverage", {track: picker.value, start: 0, end: 1});
  const result = await api("seals", {}, {track: picker.value, expected: data.sealed_to, end: form.elements.end.valueAsNumber});
  await refresh(); report(`已封存 ${result.track} 至 ${result.sealed_to} · 修订 ${result.seq}`);
}, "submit");

const labels = {confirmed: "已确认", ready: "可照原样投", waiting: "等待前批", blocked: "被前批阻断", redo: "需值班员重做"};
const causes = {receipt: "原回执可疑", block: "块位置不符", dependency: "前批阻断",
  dependency_order: "等前批先投", dependency_unconfirmed: "前批尚未确认", plan: "清单冲突"};

function cite(entry) {
  const evidence = entry.evidence || [];
  if (!evidence.length) return entry.status === "ready" ? "按当前修订可原样投" : "无";
  return evidence.map(item => {
    if (item.source === "receipt") {
      return `回执 ${item.batch} seq ${item.seq}${item.reason ? ` · ${item.reason}` : ""}`;
    }
    if (item.source === "dependency") {
      const root = item.root ? ` · 起于 ${item.root.batch}` : "";
      return `依赖 ${item.batch}（${item.state}）${root}`;
    }
    if (item.source === "plan") return `清单 ${item.reason}`;
    return `块 ${item.track}#${item.index} · ${item.reason}`;
  }).join("；");
}

function showPlan(plan) {
  const summary = `共 ${plan.summary.batches} 批 · 已确认 ${plan.summary.confirmed} · 可投 ${plan.summary.ready}`
    + ` · 等待 ${plan.summary.waiting} · 阻断 ${plan.summary.blocked} · 重做 ${plan.summary.redo}`
    + ` · 视图修订 ${plan.view.seq}`;
  el("#plan-summary").textContent = summary;
  const rows = plan.batches.map(entry => {
    const item = document.createElement("li");
    item.className = `plan-batch ${entry.status}`;
    const head = document.createElement("strong");
    head.textContent = `${entry.batch} · ${labels[entry.status] || entry.status}`;
    const basis = document.createElement("span");
    basis.className = "number";
    basis.textContent = `${causes[entry.cause] ? causes[entry.cause] + " · " : ""}${cite(entry)}`
      + (entry.stopped_after ? ` · 停于 ${entry.stopped_after}` : "");
    item.append(head, basis);
    return item;
  });
  el("#plan-batches").replaceChildren(...rows);
  const order = plan.replay.length ? plan.replay.map(entry => entry.batch).join(" → ") : "无";
  report(`补投安排：${order}`);
}

handle("#resupply-sample", async () => {
  const receipt = el("#batch input").value || "pulse-demo-01";
  const lane = picker.value || "coil-a";
  el("#resupply textarea").value = JSON.stringify({batches: [
    {batch: receipt, blocks: [{track: lane, index: 0, expected: 0, samples: [0, 0, 0, 0]}]},
    {batch: `${receipt}-next`, blocks: [{track: lane, index: 2, expected: 0, samples: [0, 0, 0, 0]}],
     depends_on: [receipt]},
  ]}, null, 2);
  report("已填入演示清单，请按盒端记录核对内容后提交");
});

handle("#resupply", async form => {
  const body = JSON.parse(Object.fromEntries(new FormData(form)).plan);
  if (ticket) body.ticket = ticket;
  showPlan(await api("resupply", {}, body));
}, "submit");

for (const kind of ["flush", "compact"]) handle(`[data-job=${kind}]`, async () => { await job(kind); await status(); });
handle("#sample", async () => {
  const name = "coil-a";
  const data = await api("tracks");
  if (!data.tracks.some(entry => entry.track === name)) {
    await api("tracks", {}, {track: name, origin_us: 1000, period_us: 250, width: 8});
    const samples = [0, 70, 116, 66, -56, -91, -43, 0];
    const blocks = [0, 1, 3, 4, 5, 8, 9, 10].map((index, order) => ({
      track: name, index, expected: 0, samples: samples.map(value => Math.round(value * (1 - order / 10))),
    }));
    await api("batches", {}, {batch: "pulse-demo-01", blocks});
  }
  await tracks();
  if ([...picker.options].some(option => option.value === name)) picker.value = name;
  await refresh(); report("可查看演示采集道 coil-a");
});

try { await tracks(); await refresh(); }
catch (error) { report(error.message, true); }
