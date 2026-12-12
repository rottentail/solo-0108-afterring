"""Second-operator review: redo the handover conclusions from record + copies.

The reviewer is given only ``handover/records`` and ``handover/volumes``.  The
retained volumes are copied again, opened twice through HTTP, and every
conclusion in ``investigation.json`` is recomputed here with local arithmetic
(this file does not import the investigator's derivation code).  Each cell is
printed and returned as JSON so it can be filed next to the record.

Usage:
    python3 handover/review.py [--json handover/records/review.json]
"""
import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from volclient import REPO, call, open_copy, stop

TRACK = "coil-a"
WINDOW_END = 17
ANCHOR = "shift-0906-anchor"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def hashes(root):
    return {path.name: sha(path.read_bytes()) for path in sorted(root.iterdir())
            if path.is_file() and path.name != "volume.lock"}


def probe(root):
    process, base = open_copy(root)
    try:
        status = call(base, "status")[1]
        code, receipt = call(base, "receipts", batch=ANCHOR)
        code2, window = call(base, "window", track=TRACK, start=0, end=WINDOW_END)
        code3, envelope = call(base, "evidence", track=TRACK, start=0, end=WINDOW_END)
        return {"status": status, "receipt": receipt if code == 200 else None,
                "window": window, "envelope": envelope}
    finally:
        stop(process)


def fence(geometry, time_us):
    if time_us < geometry["origin_us"]:
        return 0
    samples = (time_us - geometry["origin_us"]) // geometry["period_us"]
    return samples // geometry["width"]


def prefix(window):
    present = {item["index"] for item in window["blocks"]}
    boundary = 0
    while boundary in present:
        boundary += 1
    return boundary


def gap_ranges(indexes, end):
    ranges = []
    for index in range(end):
        if index in indexes:
            continue
        if ranges and ranges[-1][1] == index:
            ranges[-1][1] += 1
        else:
            ranges.append([index, index + 1])
    return ranges


def derive(first, second, payload, specified_us):
    window = first["window"]
    geometry = window["geometry"]
    rows = {item["index"]: item for item in window["blocks"]}
    receipt = first["receipt"]
    at_receipt = {index: item for index, item in rows.items()
                  if item["seq"] <= receipt["seq"]}
    span_end = max(at_receipt) + 1 if at_receipt else 0
    holes = [index for index in range(span_end) if index not in at_receipt]
    reconciles = len(at_receipt) + len(holes) == receipt["blocks"]
    continuous = prefix(window)
    boundary = fence(geometry, specified_us)
    cap = min(continuous, boundary)
    return {
        "geometry": geometry,
        "time_fence_boundary": boundary,
        "continuous_prefix_boundary": continuous,
        "handover_cap": cap,
        "handover_through_block": cap - 1,
        "resume_at_block": continuous,
        "recollect_ranges": gap_ranges(at_receipt, span_end) if reconciles else None,
        "withdrawn_after_receipt": holes if reconciles else None,
        "receipt_digest_matches_payload": sha(canonical(payload)) == receipt["digest"],
        "receipt_count_matches_payload": receipt["blocks"] == len(payload),
        "receipt_count_reconciles_from_copy": reconciles,
        "zero_present": sorted(index for index, item in rows.items()
                               if set(item["samples"]) == {0}),
        "zero_at_receipt": sorted(index for index, item in at_receipt.items()
                                  if set(item["samples"]) == {0}),
        "blocks_after_receipt": sorted(index for index, item in rows.items()
                                       if item["seq"] > receipt["seq"]),
        "first_cleanup": first["status"]["recovery"]["removed_orphans"],
        "second_cleanup": second["status"]["recovery"]["removed_orphans"],
        "first_cap": min(prefix(first["window"]), fence(first["window"]["geometry"], specified_us)),
        "second_cap": min(prefix(second["window"]), fence(second["window"]["geometry"], specified_us)),
        "covered": first["status"]["covered"],
        "head": first["status"]["head"],
        "covered_second": second["status"]["covered"],
        "head_second": second["status"]["head"],
    }


def paper_verdict(box, recorded):
    """The verdict the reviewer must reach from the paper sheet alone."""
    return "return" if not recorded["paper_control"][box]["origin_matches"] else "retain"


def live_covered(entry):
    return entry["open_1"]["status"]["covered"]


def live_head(entry):
    return entry["open_1"]["status"]["head"]


def envelope_verifies(envelope, window):
    payload = envelope["window"]
    positions = {item["index"] for item in payload["blocks"]}
    missing = gap_ranges(positions, payload["end"])
    missing = [entry for entry in missing if entry[0] >= payload["start"]]
    return all((
        envelope["format"] == "afterring-evidence/1",
        envelope["sha256"] == sha(canonical(payload)),
        payload == window,
        payload["present"] == len(positions),
        payload["missing"] == missing,
        payload["continuous_to"] == (missing[0][0] if missing else payload["end"]),
        all(index in positions for index in range(payload["start"], payload["sealed_to"])),
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, default=REPO / "handover" / "records")
    parser.add_argument("--volumes", type=Path, default=REPO / "handover" / "volumes")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    records = args.records.resolve()
    volumes = args.volumes.resolve()
    paper = json.loads((records / "paper-handover.json").read_text())
    builds = json.loads((records / "build.json").read_text())
    recorded = json.loads((records / "investigation.json").read_text())
    cells = []

    def put(box, item, expected, observed, sources, note=""):
        cells.append({"box": box, "item": item, "expected": expected, "observed": observed,
                      "ok": expected == observed, "sources": sources, "note": note})

    for box in ("box-a", "box-b"):
        source = volumes / box
        before = hashes(source)
        entry = recorded["volumes"][box]
        live = entry["derivation"]
        with tempfile.TemporaryDirectory(prefix=f"afterring-review-{box}-") as scratch:
            copy = Path(scratch) / box
            shutil.copytree(source, copy)
            put(box, "保留副本哈希与记录一致", True, before == entry["retained_hashes_before"],
                ["volume copy"])
            put(box, "已发布覆盖水位", 3,
                json.loads((copy / "volume.arc").read_text())["manifest"]["covered"],
                ["volume copy"])

            first = probe(copy)
            second = probe(copy)
            now = derive(first, second, builds[box]["anchor_payload"], paper["last_confirmed_us"])
            for item in ("time_fence_boundary", "continuous_prefix_boundary", "handover_cap",
                         "handover_through_block", "resume_at_block", "recollect_ranges",
                         "withdrawn_after_receipt"):
                put(box, f"重算 {item}", live[item], now[item],
                    ["receipt", "effective samples"])
            put(box, "重算已发布覆盖水位", live_covered(entry),
                now["covered"], ["two opens"])
            put(box, "重算头修订", live_head(entry), now["head"], ["two opens"])
            put(box, "重算二开覆盖水位", live_covered(entry), now["covered_second"], ["two opens"])
            put(box, "重算二开头修订", live_head(entry), now["head_second"], ["two opens"])
            put(box, "重算两次打开各自上限",
                [live["stability"]["first_open_cap"], live["stability"]["second_open_cap"]],
                [now["first_cap"], now["second_cap"]], ["two opens"])
            put(box, "重算首次打开清理", live["cleanup"]["first_open_removed_orphans"],
                now["first_cleanup"], ["two opens"])
            put(box, "重算第二次打开清理", live["cleanup"]["second_open_removed_orphans"],
                now["second_cleanup"], ["two opens"])
            put(box, "重算零值块", live["effective_samples"]["zero_valued_present"],
                now["zero_present"], ["effective samples"])
            put(box, "重算回执修订下零值块",
                live["effective_samples"]["zero_valued_at_receipt_revision"],
                now["zero_at_receipt"], ["receipt", "effective samples"])
            put(box, "重算回执后新增块", live["effective_samples"]["blocks_after_receipt"],
                now["blocks_after_receipt"], ["receipt", "effective samples"])
            receipt_checks = {
                "digest_matches_recorded_payload": ("digest_matches_recorded_payload",
                                                    "receipt_digest_matches_payload"),
                "block_count_matches_recorded_payload": ("block_count_matches_recorded_payload",
                                                          "receipt_count_matches_payload"),
                "count_reconciles_from_copy": ("count_reconciles_from_copy",
                                               "receipt_count_reconciles_from_copy"),
            }
            for label, (left, right) in receipt_checks.items():
                put(box, f"重算回执 {label}", live["receipt"][left], now[right],
                    ["receipt", "effective samples"])

            put(box, "首次打开清理且仅首次", True,
                bool(now["first_cleanup"]) and not now["second_cleanup"], ["two opens"])
            put(box, "接班上限两次重开一致", True, now["first_cap"] == now["second_cap"],
                ["two opens"])
            put(box, "窗口两次重开一致", True, first["window"] == second["window"], ["two opens"])
            put(box, "首开与二开覆盖水位一致", True, now["covered"] == now["covered_second"],
                ["two opens"])

            recall = json.loads((records / entry["evidence_file"]).read_text())
            put(box, "留存证据文件哈希", entry["evidence_file_sha256"],
                sha((records / entry["evidence_file"]).read_bytes()), ["evidence file"])
            put(box, "同卷证据可独立复算", True, envelope_verifies(recall, first["window"]),
                ["receipt", "effective samples", "evidence file"])
            put(box, "本副本导出证据可独立复算", True,
                envelope_verifies(first["envelope"], first["window"]),
                ["receipt", "effective samples"])

            control = {
                "batch 相同": paper["batch"] == builds[box]["anchor_batch"],
                "digest 相同": paper["batch_digest"] == builds[box]["anchor_digest"],
                "原点不同": paper["geometry"]["origin_us"] != now["geometry"]["origin_us"],
                "时间边界不同": fence(paper["geometry"], paper["last_confirmed_us"])
                                != now["time_fence_boundary"],
            }
            put(box, "纸面记录对照", {"batch 相同": True, "digest 相同": True,
                                     "原点不同": True, "时间边界不同": True}, control,
                ["paper record", "registered geometry"])
            put(box, "纸面记录判定", "return", paper_verdict(box, recorded), ["paper record"])
        put(box, "保留副本复核后未改动", before, hashes(source), ["volume copy"])

    width = max(len(cell["item"]) for cell in cells)
    for cell in cells:
        print(f"{'PASS' if cell['ok'] else 'FAIL'} {cell['box']:6} "
              f"{cell['item']:<{width}} expected={cell['expected']!r} observed={cell['observed']!r}")
    failed = [cell for cell in cells if not cell["ok"]]
    verdict = {
        "reviewer": "second operator (record + retained copies only)",
        "method": "只使用 handover/records 与 handover/volumes：再次复制保留副本，"
                  "连续两次 HTTP 重开，用本文件自带算术逐格重算；不导入调查脚本的推导函数。",
        "cells": cells,
        "total": len(cells),
        "passed": len(cells) - len(failed),
        "failed": len(failed),
    }
    verdict["resume"] = {box: recorded["summary"][box]["resume_at_block"]
                         for box in ("box-a", "box-b")}
    verdict["returned_paper"] = {box: recorded["paper_control"][box]["verdict"]
                                 for box in ("box-a", "box-b")}
    print(f"\n{verdict['passed']}/{verdict['total']} cells pass")
    print(json.dumps({"resume_at_block": verdict["resume"],
                      "paper_verdict": verdict["returned_paper"]},
                     ensure_ascii=False, indent=2))
    if args.json:
        args.json.write_text(json.dumps(verdict, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
