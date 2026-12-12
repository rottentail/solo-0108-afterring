"""Run the shift-handover investigation on throwaway copies of the two volumes.

The retained volumes under ``handover/volumes`` are forensic originals and are
never opened in place.  A fresh copy of each box is made in a temporary
directory, opened twice in a row, and read only through the public HTTP
surface.  The output in ``handover/records`` is the auditable record:

* raw status/recovery facts of the first and the second open (the rows a
  reviewer needs to see which cleanup happened only once);
* the original receipt and the effective sample points of the same copy;
* the exported evidence envelope for ``coil-a`` blocks ``[0, 17)``;
* the derivation of the time fence, the continuous prefix, the handover cap,
  the resume point and the ranges that need re-collection;
* the paper handover sheet checked against the registered geometry (the
  control row with the right batch id and the wrong sampling origin).

Usage:
    python3 handover/investigate.py
"""
import argparse
import hashlib
import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from volclient import REPO, call, open_copy, stop

TRACK = "coil-a"
WINDOW_END = 17
BATCHES = ("shift-0906-anchor", "shift-0906-late")
EVIDENCE_NAME = "window-{box}-0-17.json"


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def file_hashes(root):
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.iterdir()) if path.is_file() and path.name != "volume.lock"}


def manifest(root):
    return json.loads((root / "volume.arc").read_text())["manifest"]


def probe(root):
    """Open one copy, read through HTTP, close.  Never used on the originals."""
    process, base = open_copy(root)
    try:
        status = call(base, "status")[1]
        ticket = call(base, "observations", {})[1]["ticket"]
        try:
            window = call(base, "window", track=TRACK, start=0, end=WINDOW_END,
                          ticket=ticket)[1]
            envelope = call(base, "evidence", track=TRACK, start=0, end=WINDOW_END,
                            ticket=ticket)[1]
            receipts = {}
            for batch in BATCHES:
                code, receipt = call(base, "receipts", batch=batch, ticket=ticket)
                receipts[batch] = {"status": code, "receipt": receipt}
        finally:
            call(base, "observations", {"release": ticket})
        return {"status": status, "window": window, "evidence": envelope, "receipts": receipts}
    finally:
        stop(process)


def fence_boundary(geometry, time_us):
    """Whole blocks that end at or before ``time_us``: the certified handover span."""
    origin, period, width = geometry["origin_us"], geometry["period_us"], geometry["width"]
    if time_us < origin:
        return 0
    return max(0, ((time_us - origin) // period) // width)


def block_end(geometry, index):
    return geometry["origin_us"] + geometry["period_us"] * (index + 1) * geometry["width"]


def gaps(indexes, end):
    missing = [index for index in range(end) if index not in indexes]
    ranges = []
    for index in missing:
        if ranges and ranges[-1][1] == index:
            ranges[-1][1] += 1
        else:
            ranges.append([index, index + 1])
    return ranges


def derive(open_one, open_two, build, paper):
    window = open_one["window"]
    geometry = window["geometry"]
    by_index = {item["index"]: item for item in window["blocks"]}
    present = sorted(by_index)

    receipt = open_one["receipts"][build["anchor_batch"]]["receipt"]
    payload = build["anchor_payload"]
    receipt_seq = receipt["seq"]

    # Rebuild what the receipt vouches for from the copy alone: rows whose
    # revision is at or below the receipt's revision were visible at that
    # receipt, so any hole inside their span can only be a later withdrawal.
    at_receipt = {index: item for index, item in by_index.items() if item["seq"] <= receipt_seq}
    span_end = max(at_receipt) + 1 if at_receipt else 0
    holes = [index for index in range(span_end) if index not in at_receipt]
    count_matches = len(at_receipt) + len(holes) == receipt["blocks"]
    withdrawn = holes if count_matches else []

    continuous = 0
    while continuous in by_index:
        continuous += 1
    fence = fence_boundary(geometry, paper["last_confirmed_us"])
    cap = min(continuous, fence)
    recollect = gaps(at_receipt.keys(), span_end) if count_matches else []

    after_receipt = sorted(index for index, item in by_index.items() if item["seq"] > receipt_seq)
    late_withdrawn = [index for index in after_receipt if index not in by_index]

    zero_present = sorted(index for index, item in by_index.items()
                          if item["samples"] and set(item["samples"]) == {0})
    zero_at_receipt = sorted(index for index, item in at_receipt.items()
                             if item["samples"] and set(item["samples"]) == {0})

    first_cleanup = open_one["status"]["recovery"]
    second_cleanup = open_two["status"]["recovery"]
    first_cap = min(continuous_from(open_one["window"]),
                    fence_boundary(open_one["window"]["geometry"], paper["last_confirmed_us"]))
    second_cap = min(continuous_from(open_two["window"]),
                     fence_boundary(open_two["window"]["geometry"], paper["last_confirmed_us"]))

    return {
        "geometry": geometry,
        "specified_time_us": paper["last_confirmed_us"],
        "block_spans_us": {str(index): [block_end(geometry, index) - geometry["period_us"]
                                        * geometry["width"], block_end(geometry, index)]
                           for index in (0, cap - 1, cap, continuous)},
        "time_fence_boundary": fence,
        "time_fence_rule": "块 b 的末样点时刻为 origin_us + period_us*(b+1)*width；"
                           "指定时间前可交出的整块为上界",
        "continuous_prefix_boundary": continuous,
        "handover_cap": cap,
        "handover_through_block": cap - 1,
        "handover_blocks": list(range(cap)),
        "resume_at_block": continuous,
        "recollect_ranges": recollect,
        "withdrawn_after_receipt": withdrawn,
        "late_confirmed_indexes": after_receipt,
        "late_withdrawn": late_withdrawn,
        "resume_blocked": continuous in withdrawn,
        "receipt": {
            "batch": receipt["batch"], "seq": receipt_seq, "digest": receipt["digest"],
            "blocks": receipt["blocks"],
            "digest_recomputed_from_recorded_payload": digest(payload),
            "digest_matches_recorded_payload": digest(payload) == receipt["digest"],
            "recorded_payload_block_count": len(payload),
            "block_count_matches_recorded_payload": receipt["blocks"] == len(payload),
            "visible_rows_at_or_before_receipt_seq": len(at_receipt),
            "span_of_those_rows": [min(at_receipt) if at_receipt else span_end, span_end],
            "holes_inside_span": holes,
            "count_reconciles_from_copy": count_matches,
        },
        "effective_samples": {
            "present_indexes": present,
            "missing_indexes": [index for index in range(WINDOW_END) if index not in by_index],
            "zero_valued_present": zero_present,
            "zero_valued_at_receipt_revision": zero_at_receipt,
            "zero_blocks_agree": zero_present == zero_at_receipt,
            "blocks_after_receipt": after_receipt,
            "revision_mix": sorted({item["seq"] for item in window["blocks"]}),
            "row_revision_by_index": {str(index): item["seq"] for index, item in by_index.items()},
        },
        "sealed_to": window["sealed_to"],
        "cleanup": {
            "first_open_removed_orphans": first_cleanup["removed_orphans"],
            "second_open_removed_orphans": second_cleanup["removed_orphans"],
            "first_open_only": bool(first_cleanup["removed_orphans"])
                               and not second_cleanup["removed_orphans"],
            "first_open_discarded_tail_bytes": first_cleanup["discarded_tail_bytes"],
            "second_open_discarded_tail_bytes": second_cleanup["discarded_tail_bytes"],
            "first_open_replayed": first_cleanup["replayed"],
            "second_open_replayed": second_cleanup["replayed"],
        },
        "stability": {
            "first_open_continuous": continuous_from(open_one["window"]),
            "second_open_continuous": continuous_from(open_two["window"]),
            "first_open_cap": first_cap,
            "second_open_cap": second_cap,
            "cap_same_both_opens": first_cap == second_cap == cap,
            "window_same_both_opens": open_one["window"] == open_two["window"],
            "receipts_same_both_opens": open_one["receipts"] == open_two["receipts"],
            "covered_same_both_opens": (open_one["status"]["covered"]
                                        == open_two["status"]["covered"]),
            "head_same_both_opens": open_one["status"]["head"] == open_two["status"]["head"],
        },
    }


def continuous_from(window):
    present = {item["index"] for item in window["blocks"]}
    boundary = 0
    while boundary in present:
        boundary += 1
    return boundary


def paper_checks(paper, derivation, build):
    geometry = derivation["geometry"]
    paper_fence = fence_boundary(paper["geometry"], paper["last_confirmed_us"])
    origin_ok = paper["geometry"]["origin_us"] == geometry["origin_us"]
    fence_ok = paper_fence == derivation["time_fence_boundary"]
    return {
        "batch": paper["batch"],
        "batch_id_matches_volume_receipt": paper["batch"] == build["anchor_batch"],
        "declared_digest_matches_receipt": paper["batch_digest"] == build["anchor_digest"],
        "declared_origin_us": paper["geometry"]["origin_us"],
        "registered_origin_us": geometry["origin_us"],
        "origin_matches": origin_ok,
        "declared_continuation_block": paper["declared_continuation_block"],
        "observed_continuous_prefix": derivation["continuous_prefix_boundary"],
        "declared_continuation_matches": (paper["declared_continuation_block"]
                                          == derivation["continuous_prefix_boundary"]),
        "declared_sealed_to": paper["declared_sealed_to"],
        "observed_sealed_to": derivation["sealed_to"],
        "paper_time_fence_boundary": paper_fence,
        "volume_time_fence_boundary": derivation["time_fence_boundary"],
        "paper_fence_matches_volume": fence_ok,
        "verdict": "retain" if origin_ok and fence_ok else "return",
        "reason": ("原点与卷登记几何一致，时间边界可复算" if origin_ok and fence_ok else
                   "原点与卷登记几何不符；按纸面原点算出的边界与卷实测边界不同，"
                   "纸面记录的接续位置不能作为交接依据"),
    }


def verify_envelope(envelope, window):
    payload = envelope["window"]
    positions = {item["index"] for item in payload["blocks"]}
    missing = gaps(positions, payload["end"])
    missing = [entry for entry in missing if entry[0] >= payload["start"]]
    checks = {
        "format": envelope["format"] == "afterring-evidence/1",
        "sha256": envelope["sha256"] == digest(payload),
        "same_window": payload == window,
        "volume_label_present": isinstance(payload["volume"], str) and len(payload["volume"]) == 32,
        "present": payload["present"] == len(positions),
        "missing": payload["missing"] == missing,
        "continuous_to": payload["continuous_to"] == (missing[0][0] if missing else payload["end"]),
        "sealed_blocks_all_present": all(index in positions
                                          for index in range(payload["start"], payload["sealed_to"])),
    }
    checks["all"] = all(checks.values())
    return checks


def investigate(records, volumes):
    paper = json.loads((records / "paper-handover.json").read_text())
    builds = json.loads((records / "build.json").read_text())
    evidence_dir = records / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "track": TRACK,
        "window": [0, WINDOW_END],
        "specified_time_us": paper["last_confirmed_us"],
        "retained_volumes": str(volumes.relative_to(REPO)) if volumes.is_relative_to(REPO)
                            else str(volumes),
        "method": "原始卷只做哈希取证；每次调查在工作副本上通过 HTTP 打开，连续两次，"
                  "读取回执、窗口和证据信封并复算。",
        "volumes": {},
    }
    for box in ("box-a", "box-b"):
        source = volumes / box
        hashes_before = file_hashes(source)
        entry = {
            "retained_hashes_before": hashes_before,
            "manifest_before": manifest(source),
            "bed_files_before": sorted(path.name for path in source.glob("bed-*.ars")),
            "tail_files_before": sorted(path.name for path in source.glob("tail-*.arw")),
        }
        with tempfile.TemporaryDirectory(prefix=f"afterring-investigate-{box}-") as scratch:
            copy = Path(scratch) / box
            shutil.copytree(source, copy)
            first = probe(copy)
            second = probe(copy)
            derivation = derive(first, second, builds[box], paper)
            evidence_path = evidence_dir / EVIDENCE_NAME.format(box=box)
            evidence_path.write_text(json.dumps(first["evidence"], ensure_ascii=False,
                                                indent=2) + "\n", encoding="utf-8")
            entry.update({
                "open_1": first,
                "open_2": second,
                "derivation": derivation,
                "evidence_file": f"evidence/{evidence_path.name}",
                "evidence_file_sha256": hashlib.sha256(evidence_path.read_bytes()).hexdigest(),
                "evidence_independent_checks": verify_envelope(first["evidence"], first["window"]),
            })
        hashes_after = file_hashes(source)
        entry["retained_hashes_after"] = hashes_after
        entry["retained_unchanged"] = hashes_before == hashes_after
        result["volumes"][box] = entry
    result["paper_control"] = {
        box: paper_checks(paper, result["volumes"][box]["derivation"], builds[box])
        for box in result["volumes"]
    }
    result["summary"] = {
        box: {
            "published_covered": result["volumes"][box]["open_1"]["status"]["covered"],
            "head": result["volumes"][box]["open_1"]["status"]["head"],
            "handover_before_us": result["specified_time_us"],
            "time_fence_boundary": result["volumes"][box]["derivation"]["time_fence_boundary"],
            "continuous_prefix_boundary": result["volumes"][box]["derivation"]["continuous_prefix_boundary"],
            "handover_cap_boundary": result["volumes"][box]["derivation"]["handover_cap"],
            "handover_through_block": result["volumes"][box]["derivation"]["handover_through_block"],
            "resume_at_block": result["volumes"][box]["derivation"]["resume_at_block"],
            "recollect_ranges": result["volumes"][box]["derivation"]["recollect_ranges"],
            "resume_blocked": result["volumes"][box]["derivation"]["resume_blocked"],
            "first_open_cleanup_only": result["volumes"][box]["derivation"]["cleanup"]["first_open_only"],
            "cap_same_both_opens": result["volumes"][box]["derivation"]["stability"]["cap_same_both_opens"],
            "paper_verdict": result["paper_control"][box]["verdict"],
        }
        for box in result["volumes"]
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, default=REPO / "handover" / "records")
    parser.add_argument("--volumes", type=Path, default=REPO / "handover" / "volumes")
    args = parser.parse_args()
    result = investigate(args.records.resolve(), args.volumes.resolve())
    target = args.records.resolve() / "investigation.json"
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
