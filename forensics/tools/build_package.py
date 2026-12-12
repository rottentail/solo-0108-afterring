"""外审余振取证包构建脚本。

用真实的 afterring 采集服务（独立子进程 + HTTP 工作面）在两个隔离卷上重放
交班观察修订场景，导出未经手改的原始证据 JSON，并把每个原件的采集事实写入
取证包清单。所有证据均由服务端 GET /evidence 生成，脚本只做保存与登记；
每个原件再经服务端 POST /verify 复算，结果一并入册。

交班窗口 [0,12) 三段：
  第一段 [0,4)  实采全零块，并封存为连续前缀
  第二段 [4,8)  先实采，随后撤回；交班观察修订固定在撤回之后，明确缺块
  第三段 [8,12) 现行卷交班时漏导；同名异源卷有完好证据但采样原点不同

运行：
    python3 -I forensics/tools/build_package.py                 # 完整构建（含第三段补证）
    python3 -I forensics/tools/build_package.py --stage handoff # 只到交班修订
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "forensics"
EVID = PKG / "evidence"
FIELD = EVID / "field"
FOLLOW = EVID / "follow-up"
VOLUMES = PKG / "volumes"
TRACK = "coil-a"
WINDOW_START, WINDOW_END = 0, 12
SEGMENTS = {"seg1": [0, 4], "seg2": [4, 8], "seg3": [8, 12]}


class Link:
    def __init__(self, base):
        self.base = base + "/afterring/v1/"

    def call(self, action, data=None, status=200, **params):
        url = self.base + action + "?" + urlencode(params)
        request = Request(url, data=json.dumps(data).encode() if data is not None else None,
                          headers={"Content-Type": "application/json"})
        try:
            response = urlopen(request, timeout=15)
        except HTTPError as error:
            response = error
        with response:
            payload = json.load(response)
            assert response.code == status, (action, response.code, payload)
            return payload

    def job(self, kind):
        initial = self.call("jobs", {"kind": kind})
        for _ in range(2000):
            job = self.call("jobs", job=initial["job"])
            if job["state"] in ("done", "failed"):
                assert job["state"] == "done", job
                return job
            sleep(0.003)
        raise RuntimeError("维护作业超时")


def launch(volume):
    proc = subprocess.Popen(
        [sys.executable, "-m", "afterring.server", "--port", "0", "--volume", str(volume)],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    line = proc.stdout.readline().strip()
    if not line.startswith("http://"):
        raise RuntimeError(proc.stderr.read())
    return proc, Link(line)


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.communicate(timeout=15)


def samples(pattern, width):
    return [pattern + i for i in range(width)]


def block(index, values, expected=0):
    return {"track": TRACK, "index": index, "expected": expected, "samples": values}


def save_evidence(link, path, start, end, ticket=None, expected_seq=None):
    params = {"track": TRACK, "start": start, "end": end}
    if ticket is not None:
        params["ticket"] = ticket
    if expected_seq is not None:
        params["expected_seq"] = expected_seq
    envelope = link.call("evidence", **params)
    # 原件经真实服务复算后再落盘
    verified = link.call("verify", envelope)
    assert verified["sha256"] == envelope["sha256"]
    path.write_text(json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return envelope, verified


def reset_outputs():
    for directory in (EVID, FIELD, FOLLOW, VOLUMES):
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True)


def build(stop_at_handoff):
    reset_outputs()
    timeline = []
    files = []

    with TemporaryDirectory(prefix="afterring-forensic-") as tmp:
        tmp = Path(tmp)
        current_dir, sibling_dir = tmp / "current", tmp / "sibling"

        # ========== 现行卷（审计单指定卷） ==========
        proc, link = launch(current_dir)
        try:
            geo = link.call("tracks", {"track": TRACK, "origin_us": 1_000_000,
                                       "period_us": 250, "width": 4})
            timeline.append({"seq": 1, "event": "登记采集道", "geometry": geo})

            receipt_seg1 = link.call("batches", {"batch": "seg1-zero", "blocks": [
                block(i, [0, 0, 0, 0]) for i in range(0, 4)]})
            timeline.append({"seq": receipt_seg1["seq"], "event": "第一段实采全零块 [0,4)"})

            seg2 = [block(i, samples(200 + i * 10, 4)) for i in range(4, 8)]
            receipt_seg2 = link.call("batches", {"batch": "seg2-captured", "blocks": seg2})
            timeline.append({"seq": receipt_seg2["seq"], "event": "第二段实采 [4,8)（随后撤回）"})

            link.job("flush")
            seal = link.call("seals", {"track": TRACK, "end": 4, "expected": 0})
            timeline.append({"seq": seal["seq"], "event": "封存连续前缀 [0,4)", "sealed_to": 4})

            # 撤回前固定一张观察票：它此后仍停留在撤回前修订
            old_ticket = link.call("observations", {})["ticket"]
            pre_withdraw_seq = link.call("window", track=TRACK, start=0, end=8,
                                         ticket=old_ticket)["seq"]

            # 撤回第二段：内部删除标记，现行读取归入缺块
            withdrawn = link.call("batches", {"batch": "seg2-withdrawn", "blocks": [
                {"track": TRACK, "index": i, "expected": receipt_seg2["seq"], "samples": None}
                for i in range(4, 8)]})
            handoff_seq = withdrawn["seq"]
            timeline.append({"seq": handoff_seq,
                             "event": "撤回第二段 [4,8)，删除标记对现行读取呈现为缺块"})
            assert link.call("window", track=TRACK, start=4, end=8)["present"] == 0

            # 交班观察票固定在撤回之后 —— 审计单指定修订即 handoff_seq
            handoff = link.call("observations", {})
            handoff_ticket, pinned_seq = handoff["ticket"], handoff["seq"]
            assert pinned_seq == handoff_seq

            # E1：交班观察修订原件，窗口只覆盖 [0,8)
            env_e1, ver_e1 = save_evidence(
                link, FIELD / "E1-handoff-observation.json", 0, 8,
                ticket=handoff_ticket, expected_seq=handoff_seq)
            assert env_e1["window"]["missing"] == [[4, 8]]
            assert env_e1["window"]["sealed_to"] == 4

            # E2：撤回之后仍用撤回前的旧观察票从现行卷导出 —— 错位显示第二段有采样。
            # 原件真实、摘要自洽、服务复算通过，但修订早于指定修订且与指定修订事实冲突。
            conflict = link.call("evidence", track=TRACK, start=0, end=8,
                                 ticket=handoff_ticket, expected_seq=pre_withdraw_seq, status=409)
            assert conflict["error"] == "view_changed"
            env_e2, ver_e2 = save_evidence(
                link, FIELD / "E2-stale-current-export.json", 0, 8,
                ticket=old_ticket, expected_seq=pre_withdraw_seq)
            assert env_e2["window"]["present"] == 8 and env_e2["window"]["missing"] == []

            link.call("observations", {"release": old_ticket})
            link.call("observations", {"release": handoff_ticket})
            current_volume = link.call("status")["volume"]
        finally:
            stop(proc)

        # ========== 同名异源卷（道名相同、采样原点不同） ==========
        proc, sib = launch(sibling_dir)
        try:
            geo_sib = sib.call("tracks", {"track": TRACK, "origin_us": 2_500_000,
                                          "period_us": 200, "width": 8})
            sib.call("batches", {"batch": "sibling-seg3", "blocks": [
                block(i, samples(900 + i, 8)) for i in range(8, 12)]})
            sib.job("flush")
            env_e3, ver_e3 = save_evidence(sib, FIELD / "E3-sibling-volume.json", 0, 12)
            assert env_e3["window"]["missing"] == [[0, 8]]
            sibling_volume = sib.call("status")["volume"]
        finally:
            stop(proc)

        shutil.copytree(current_dir, VOLUMES / "current")
        shutil.copytree(sibling_dir, VOLUMES / "sibling")

        # ========== 第三段补证：漏导后补，固定票导出，保存于其指定修订 ==========
        env_e4 = None
        backfill_seq = None
        if not stop_at_handoff:
            proc, link = launch(current_dir)
            try:
                assert link.call("status")["head"] == handoff_seq
                backfill = link.call("batches", {"batch": "seg3-backfill", "blocks": [
                    block(i, samples(500 + i, 4)) for i in range(8, 12)]})
                backfill_seq = backfill["seq"]
                timeline.append({"seq": backfill_seq, "event": "漏导补交第三段 [8,12)"})
                pinned = link.call("observations", {})
                env_e4, ver_e4 = save_evidence(
                    link, FOLLOW / "E4-seg3-backfill.json", 0, 12,
                    ticket=pinned["ticket"], expected_seq=pinned["seq"])
                link.call("observations", {"release": pinned["ticket"]})
                assert env_e4["window"]["missing"] == [[4, 8]]
            finally:
                stop(proc)
            shutil.rmtree(VOLUMES / "current")
            shutil.copytree(current_dir, VOLUMES / "current")

    def record(rel_path, role, note, verified):
        path = EVID / rel_path
        raw = path.read_bytes()
        env = json.loads(raw)
        files.append({
            "file": f"evidence/{rel_path}",
            "role": role,
            "volume": env["window"]["volume"],
            "seq": env["window"]["seq"],
            "geometry": env["window"]["geometry"],
            "window": [env["window"]["start"], env["window"]["end"]],
            "sealed_to": env["window"]["sealed_to"],
            "present": env["window"]["present"],
            "missing": env["window"]["missing"],
            "sha256": env["sha256"],
            "file_sha256": hashlib.sha256(raw).hexdigest(),
            "service_verify": {"ok": True, "verified": verified},
            "note": note})

    record("field/E1-handoff-observation.json",
           "交班观察修订原件（审计单指定修订）",
           f"固定观察票 seq={handoff_seq} 导出；第二段撤回在该修订明确缺块，第一段全零块已封存",
           ver_e1)
    record("field/E2-stale-current-export.json",
           "现场错位导出（撤回后仍从现行卷用旧票导出）",
           f"旧观察票 seq={pre_withdraw_seq} 停留撤回前修订，显示第二段有采样；"
           "原件自洽但与指定修订冲突，只能作为撤回前历史，不可引用第二段",
           ver_e2)
    record("field/E3-sibling-volume.json",
           "同名异源卷证据（第三段完好）",
           f"道名同为 {TRACK}，但卷标与采样原点 {geo_sib['origin_us']}us 均不同于审计单 "
           f"{geo['origin_us']}us；不是同一观察的可信出处，第三段在指定修订仍属缺证",
           ver_e3)
    if env_e4 is not None:
        record("follow-up/E4-seg3-backfill.json",
               "第三段漏导补证（后补原件，固定修订保存）",
               f"补交后固定观察票 seq={backfill_seq} 导出；复算据此把可引用范围扩展到第三段，"
               "第二段仍缺",
               ver_e4)

    manifest = {
        "audit_order": {
            "volume": current_volume,
            "track": TRACK,
            "geometry": {"origin_us": geo["origin_us"], "period_us": geo["period_us"],
                         "width": geo["width"]},
            "window": [WINDOW_START, WINDOW_END],
            "segments": SEGMENTS,
            "handoff_seq": handoff_seq,
            "handoff_seq_note": "交班观察票固定的修订；观察票为进程内句柄不跨进程，离线以卷标+seq指认修订"},
        "timeline": timeline,
        "volumes": {
            "current": {"volume": current_volume, "path": "volumes/current", "geometry": geo},
            "sibling": {"volume": sibling_volume, "path": "volumes/sibling", "geometry": geo_sib}},
        "files": files,
    }
    (PKG / "package-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"stage": "handoff" if stop_at_handoff else "complete",
                      "handoff_seq": handoff_seq,
                      "files": [item["file"] for item in files]}, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=["handoff", "complete"], default="complete")
    args = parser.parse_args()
    build(stop_at_handoff=args.stage == "handoff")


if __name__ == "__main__":
    main()
