"""Build the two crash-at-flush handover volumes and the paper control record.

Each volume is a real crash artifact, not a hand-made file tree:

* the collection process registers ``coil-a`` and commits one anchor batch
  containing blocks 0..12 (real zero-valued blocks at 2, 4, 7 and 10);
* it seals up to block 5 and runs a first flush, which publishes
  ``covered = 3`` and retires the first log;
* it commits one late batch (seq 4) and starts a second flush;
* the child dies *after* the new sorted run is durable but *before* the
  manifest advances, so the published coverage watermark stays at 3 and an
  unreferenced run is left on disk for the next open to reclaim.

Box A's late batch withdraws block 6, which the anchor receipt had captured.
Box B's late batch appends block 13 with four real zero samples.

Both copies are copied out of the scratch directory and are never opened in
place afterwards; the investigation and review always work on fresh copies.

Usage:
    python3 handover/build_handover.py --destination handover
"""
import argparse
import json
import shutil
import tempfile
from pathlib import Path

from volclient import REPO, call, open_copy, stop, wait_job

TRACK = "coil-a"
ORIGIN_US = 1000
PERIOD_US = 250
WIDTH = 4
ANCHOR = "shift-0906-anchor"
LATE = "shift-0906-late"
ZERO_BLOCKS = [2, 4, 7, 10]
FIRST_FLUSH_SEAL = 5
FIRST_FLUSH_COVERED = 3
ANCHOR_BLOCKS = list(range(13))
LATE_BLOCK_A = 6
LATE_BLOCK_B = 13
LAST_CONFIRMED_US = 14000

CRASH_CHILD = r'''
import os, sys
from pathlib import Path
from afterring import server, sorted_run
crash, volume = Path(sys.argv[1]), sys.argv[2]
original = sorted_run.write
def write(*a, **k):
    run = original(*a, **k)
    if crash.exists():
        os._exit(77)
    return run
sorted_run.write = write
sys.argv = ["afterring", "--port", "0", "--volume", volume]
raise SystemExit(server.main())
'''
def samples_for(index):
    if index in ZERO_BLOCKS:
        return [0, 0, 0, 0]
    base = (index + 1) * 10
    return [base, base + 1, base + 2, base + 3]


def block(index, values=None, expected=0):
    return {"track": TRACK, "index": index, "expected": expected, "samples": values}


def build(box, root):
    crash = root.parent / (root.name + ".crash")
    process, base = open_copy(root, CRASH_CHILD, [crash, root])
    try:
        assert call(base, "tracks", {"track": TRACK, "origin_us": ORIGIN_US,
                                     "period_us": PERIOD_US, "width": WIDTH})[0] == 200
        anchor_payload = [block(i, samples_for(i)) for i in ANCHOR_BLOCKS]
        status, anchor = call(base, "batches", {"batch": ANCHOR, "blocks": anchor_payload})
        assert status == 200 and anchor["replayed"] is False, anchor
        status, sealed = call(base, "seals", {"track": TRACK, "end": FIRST_FLUSH_SEAL,
                                              "expected": 0})
        assert status == 200 and sealed["sealed_to"] == FIRST_FLUSH_SEAL, sealed
        status, queued = call(base, "jobs", {"kind": "flush"})
        assert status == 200, queued
        job = wait_job(base, queued["job"])
        assert job["state"] == "done" and job["result"]["covered"] == FIRST_FLUSH_COVERED, job
        status, state = call(base, "status")
        assert state["covered"] == FIRST_FLUSH_COVERED and state["head"] == FIRST_FLUSH_COVERED, state
        assert state["generation"] == 1 and len(state["runs"]) == 1 and len(state["logs"]) == 1, state

        if box == "box-a":
            late_payload = [block(LATE_BLOCK_A, None, expected=anchor["seq"])]
        else:
            late_payload = [block(LATE_BLOCK_B, [0, 0, 0, 0], expected=0)]
        status, late_receipt = call(base, "batches", {"batch": LATE, "blocks": late_payload})
        assert status == 200, late_receipt
        assert late_receipt["seq"] == state["head"] + 1, late_receipt

        crash.write_text("die after the next run is durable\n")
        call(base, "jobs", {"kind": "flush"})
        process.wait(timeout=15)
        assert process.returncode == 77, (process.returncode, process.stderr.read())
        return {
            "box": box,
            "track": TRACK,
            "anchor_batch": ANCHOR,
            "anchor_payload": anchor_payload,
            "anchor_seq": anchor["seq"],
            "anchor_digest": anchor["digest"],
            "late_batch": LATE,
            "late_payload": late_payload,
            "late_seq": late_receipt["seq"],
            "late_digest": late_receipt["digest"],
            "first_flush_job": queued["job"],
            "first_flush_covered": FIRST_FLUSH_COVERED,
            "sealed_to_before_crash": FIRST_FLUSH_SEAL,
        }
    finally:
        stop(process)


def write_paper(records, facts):
    """The successor's paper sheet: right batch id, wrong sampling origin."""
    anchor = facts["box-a"]
    paper = {
        "record": "paper-shift-handover",
        "shift": "2026-12-12 night handover",
        "target_track": TRACK,
        "geometry": {"origin_us": 0, "period_us": PERIOD_US, "width": WIDTH},
        "last_confirmed_us": LAST_CONFIRMED_US,
        "batch": anchor["anchor_batch"],
        "batch_seq": anchor["anchor_seq"],
        "batch_digest": anchor["anchor_digest"],
        "declared_continuation_block": 5,
        "declared_sealed_to": FIRST_FLUSH_SEAL,
        "note": "接班员按此纸面记录从第 5 块接续；原点取自纸面，未与卷登记几何核对。",
    }
    (records / "paper-handover.json").write_text(
        json.dumps(paper, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=REPO / "handover")
    args = parser.parse_args()
    destination = args.destination.resolve()
    volumes = destination / "volumes"
    records = destination / "records"
    for directory in (volumes, records):
        if directory.exists() and any(directory.iterdir()):
            raise SystemExit(f"目标目录必须为空：{directory}")
        directory.mkdir(parents=True, exist_ok=True)

    facts = {}
    for box in ("box-a", "box-b"):
        with tempfile.TemporaryDirectory(prefix="afterring-handover-") as scratch:
            origin = Path(scratch) / box
            facts[box] = build(box, origin)
            shutil.copytree(origin, volumes / box,
                            ignore=shutil.ignore_patterns("volume.lock"))
    (records / "build.json").write_text(json.dumps(facts, ensure_ascii=False, indent=2) + "\n",
                                        encoding="utf-8")
    write_paper(records, facts)
    print(json.dumps({box: {key: value for key, value in facts[box].items()
                            if key not in ("anchor_payload", "late_payload")}
                      for box in facts}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
