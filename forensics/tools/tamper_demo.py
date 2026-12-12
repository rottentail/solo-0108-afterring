#!/usr/bin/env python3
"""取证包交接演练（全程离线，针对一次性副本，不改动交付原件）。

演示任务要求的完整事实链：
  1. 交班修订阶段：外审只能引用第一段；第二段在指定修订明确缺块，第三段缺证。
  2. 补入保存于指定修订的第三段证据后，复算把可引用范围扩展到第三段，第二段仍缺。
  3. 在副本上交换包内两个文件、删除一个文件：可引用范围按发生的事实缩小，
     报告点名对应原件，且绝不把取证包当作新的采集卷。

用法：
    python3 -I forensics/tools/tamper_demo.py
输出：forensics/recompute/ 下各阶段报告，以及控制台摘要。
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "forensics" / "tools"
PKG = ROOT / "forensics"
OUT = PKG / "recompute"
FIELD = Path("evidence/field")


def run_recompute(pkg_dir, tag):
    out_file = OUT / f"{tag}.json"
    proc = subprocess.run(
        [sys.executable, "-I", str(TOOLS / "offline_recompute.py"), str(pkg_dir),
         "--json", str(out_file)],
        cwd=ROOT, text=True, capture_output=True, check=True)
    return json.loads(out_file.read_text())


def summarize(tag, report):
    citable = [item["block_range"] for item in report["citable"]]
    gaps = [(g["segment"], g["kind"], g["ranges"]) for g in report["gaps"]]
    events = [(e["kind"], e["file"]) for e in report.get("integrity_events", [])]
    print(f"\n=== {tag} ===")
    print(f"  可引用块区间 : {citable}（{report['citable_block_count']} 块）")
    for segment, kind, rng in gaps:
        print(f"  缺口 {segment}: {kind} {rng}")
    for kind, file in events:
        print(f"  完整性事件   : {kind} -> {file}")
    print(f"  取证包被当作采集卷: {report['package_treated_as_volume']}")
    return citable, gaps, events


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    # ---- 阶段一：只构建到交班修订 ----
    subprocess.run([sys.executable, "-I", str(TOOLS / "build_package.py"), "--stage", "handoff"],
                   cwd=ROOT, check=True)
    handoff = run_recompute(PKG, "stage1-handoff")
    c1, g1, _ = summarize("阶段一 交班修订（无补证）", handoff)
    assert c1 == [[0, 4]], c1
    kinds = {segment: kind for segment, kind, _ in g1}
    assert kinds == {"seg2": "missing_content", "seg3": "missing_source"}, kinds

    # ---- 阶段二：补入第三段证据（真实服务导出，保存于其指定修订） ----
    subprocess.run([sys.executable, "-I", str(TOOLS / "build_package.py")],
                   cwd=ROOT, check=True)
    complete = run_recompute(PKG, "stage2-complete")
    c2, g2, _ = summarize("阶段二 补入第三段证据后", complete)
    assert c2 == [[0, 4], [8, 12]], c2
    assert [item for item in g2 if item[0] == "seg2"][0][1] == "missing_content"

    # ---- 阶段三：在一次性副本上做交换/删除演练 ----
    work = OUT / "tamper-copies"
    if work.exists():
        shutil.rmtree(work)

    # 3a. 交换包内两个文件的内容（E1 <-> E2），文件名与登记摘要不再相符。
    # 两份原件都被判失效；但同卷补证 E4 独立承载第一段与第三段，
    # 故可引用范围按事实缩小为 E4 的在场部分（第二段依旧缺块）。
    swap_dir = work / "swap"
    shutil.copytree(PKG, swap_dir, ignore=shutil.ignore_patterns("recompute", "volumes"))
    e1 = swap_dir / FIELD / "E1-handoff-observation.json"
    e2 = swap_dir / FIELD / "E2-stale-current-export.json"
    blob1, blob2 = e1.read_bytes(), e2.read_bytes()
    e1.write_bytes(blob2)
    e2.write_bytes(blob1)
    swap_report = run_recompute(swap_dir, "stage3a-swap")
    c3, _, ev3 = summarize("阶段三a 交换 E1/E2 两个原件", swap_report)
    assert c3 == [[0, 4], [8, 12]], c3      # E1/E2 失效，改由补证 E4 独立支撑
    assert {file for kind, file in ev3 if kind == "digest_mismatch"} == {
        "evidence/field/E1-handoff-observation.json",
        "evidence/field/E2-stale-current-export.json"}

    # 3b. 再在交换副本上删除补证 E4：所有同卷可信原件失效，可引用范围缩为空，
    # 第一、三段转为缺可信出处，第二段仍为指定修订缺块。
    (swap_dir / "evidence" / "follow-up" / "E4-seg3-backfill.json").unlink()
    swap_delete = run_recompute(swap_dir, "stage3b-swap-then-delete")
    c3b, g3b, ev3b = summarize("阶段三b 交换后再删除补证 E4", swap_delete)
    assert c3b == [], c3b
    assert any(kind == "file_missing" and "E4-seg3-backfill" in file for kind, file in ev3b)
    kinds = {segment: kind for segment, kind, _ in g3b}
    assert kinds == {"seg1": "missing_source", "seg2": "missing_content",
                     "seg3": "missing_source"}, kinds

    # 3c. 在完整包副本上单独删除补证 E4：回退到交班阶段结论
    delete_dir = work / "delete"
    shutil.copytree(PKG, delete_dir, ignore=shutil.ignore_patterns("recompute", "volumes"))
    target = delete_dir / "evidence" / "follow-up" / "E4-seg3-backfill.json"
    target.unlink()
    delete_report = run_recompute(delete_dir, "stage3c-delete")
    c4, g4, ev4 = summarize("阶段三c 删除第三段补证原件", delete_report)
    assert c4 == [[0, 4]], c4
    assert any(kind == "file_missing" and "E4-seg3-backfill" in file for kind, file in ev4)
    assert [item for item in g4 if item[0] == "seg3"][0][1] == "missing_source"

    # 3d. 篡改补证 E4 的样点字节（保持文件存在）：E4 失效，第三段失去唯一可信出处，
    # 可引用范围缩回首段，报告点名被篡改原件。
    alter_dir = work / "alter"
    shutil.copytree(PKG, alter_dir, ignore=shutil.ignore_patterns("recompute", "volumes"))
    victim = alter_dir / "evidence" / "follow-up" / "E4-seg3-backfill.json"
    payload = json.loads(victim.read_text())
    payload["window"]["blocks"][0]["samples"][0] = 999
    victim.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    alter_report = run_recompute(alter_dir, "stage3d-alter")
    c5, g5, ev5 = summarize("阶段三d 篡改补证 E4 样点", alter_report)
    assert c5 == [[0, 4]], c5
    assert any(kind == "digest_mismatch" and "E4-seg3-backfill" in file
               for kind, file in ev5)
    assert [item for item in g5 if item[0] == "seg3"][0][1] == "missing_source"

    print("\n全部演练断言通过。交付原件未被改动，篡改仅发生在 recompute/tamper-copies 副本内。")


if __name__ == "__main__":
    main()
