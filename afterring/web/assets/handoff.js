import {api, download} from "./api.js";

const el = selector => document.querySelector(selector);
let claim;

function currentClaim() {
  const value = el("#handoff-claim").value.trim() || claim;
  if (!value) throw new Error("请先领取，或填入领取记录号");
  return value;
}

function report(text, error = false) {
  el("#feedback").textContent = text;
  el("#feedback").dataset.error = error;
}

function paint(plan) {
  claim = plan.claim;
  el("#handoff-claim").value = claim;
  const facts = [
    ["领取记录", claim.slice(0, 8)], ["轮次", plan.round],
    ["区间", `[${plan.start}, ${plan.end})`], ["段数", plan.segments_total],
    ["已收齐", plan.received_contiguous],
    ["续领段", plan.resume_from === null ? "已齐" : plan.resume_from],
    ["记录摘要", plan.sha256.slice(0, 12)],
  ];
  el("#handoff-facts").replaceChildren(...facts.map(([name, value]) =>
    Object.assign(document.createElement("span"), {textContent: `${name} ${value}`})));
  const labels = [];
  for (let index = 0; index < plan.segments_total; index++) {
    const got = plan.received.includes(index);
    const label = Object.assign(document.createElement("span"), {textContent: index});
    label.className = `block${got ? "" : " missing"}`;
    label.title = got ? `段 ${index} 已收` : `段 ${index} 未收`;
    labels.push(label);
  }
  el("#handoff-segments").replaceChildren(...labels);
  const resume = el("#handoff-resume");
  resume.disabled = plan.resume_from === null;
  resume.textContent = plan.resume_from === null ? "该领取记录已收齐" : `下载并确认续领段 ${plan.resume_from}`;
}

async function withButton(control, action) {
  control.disabled = true;
  try { await action(); }
  catch (error) { report(error.message, true); }
  finally { control.disabled = false; }
}

async function fetchPlan(index) {
  const data = await api("handoff", {claim: currentClaim()});
  paint(data);
  return data;
}

async function take(index) {
  const data = await fetchPlan();
  const segment = index ?? data.resume_from;
  if (segment === null) throw new Error("该领取记录已收齐");
  const body = await api("handoff-segment", {claim: data.claim, index: segment});
  download(`afterring-claim-${data.claim}-seg-${segment}.json`, body);
  await api("acknowledgements", {}, {claim: data.claim, received: [segment]});
  const after = await fetchPlan();
  report(`已确认段 ${segment} · 续领段 ${after.resume_from ?? "已齐"}`);
}

export function handoffControls() {
  el("#handoff-open").addEventListener("click", event => withButton(event.currentTarget, async () => {
    const track = el("#window select").value;
    if (!track) throw new Error("请先选择采集道");
    const data = await api("handoffs", {}, {
      track, start: Number(el("#handoff-start").value), end: Number(el("#handoff-end").value),
      segment_blocks: Number(el("#handoff-size").value),
    });
    download(`afterring-claim-${data.record.claim}.json`, data);
    paint({...data.plan, sha256: data.record.sha256});
    report(`${data.replayed ? "原领取记录" : "已领取"} ${data.record.track} [${data.record.start}, ${data.record.end}) · 轮次 ${data.record.round}`);
  }));
  el("#handoff-fetch").addEventListener("click", event => withButton(event.currentTarget, async () => {
    const plan = await fetchPlan();
    report(`续领段 ${plan.resume_from ?? "已齐"} · 已收 ${plan.received_contiguous}/${plan.segments_total}`);
  }));
  el("#handoff-resume").addEventListener("click", event => withButton(event.currentTarget, () => take()));
  el("#handoff-record").addEventListener("click", event => withButton(event.currentTarget, async () => {
    const data = await api("handoff", {claim: currentClaim()});
    download(`afterring-claim-${data.claim}.json`, {record: data.record});
    report(`已保存领取记录 ${data.claim.slice(0, 8)}`);
  }));
}
