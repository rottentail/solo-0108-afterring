import {api} from "./api.js";

const el = selector => document.querySelector(selector);

export async function status() {
  const data = await api("status");
  el("#head").textContent = `${data.volume.slice(0, 8)} · ${data.needs_restart ? "需重启" : "卷已打开"} · 修订 ${data.head}`;
  const facts = [["清单代数", data.generation], ["已落盘水位", data.covered], ["活动日志", data.logs.length],
    ["不可变段", data.runs.length], ["固定观察票", data.observations], ["领取记录", data.handoffs],
    ["启动重放", `${data.recovery.replayed} 批`],
    ["修剪残尾", `${data.recovery.discarded_tail_bytes} 字节`]];
  el("#storage").replaceChildren(...facts.flatMap(([name, value]) => [
    Object.assign(document.createElement("dt"), {textContent: name}),
    Object.assign(document.createElement("dd"), {textContent: value}),
  ]));
}

export async function job(kind) {
  const label = kind === "flush" ? "刷段" : "压实";
  const {job: id} = await api("jobs", {}, {kind});
  el("#job").textContent = `${label}已受理`;
  for (let poll = 0; poll < 100; poll++) {
    const value = await api("jobs", {job: id});
    if (value.state === "failed") throw new Error(value.message);
    if (value.state === "done") {
      el("#job").textContent = value.result.changed ? `${label}完成 · ${value.elapsed_ms} 毫秒` : `当前没有可${label}的内容`;
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 150));
  }
  el("#job").textContent = `${label}仍在运行 · ${id}`;
}
