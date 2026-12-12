"""Accept one sealed, segmented handoff from a live volume, two browsers and a restart.

The scenario fills one track with 4096 sealed 64-sample blocks, claims a
segmented interval, hands out part of it from one browser, continues from the
same claim record in a second browser, keeps the collector writing the
unsealed suffix with flushes and a compaction in between, restarts the service
and continues again.  A receiver-side folder of downloaded segment files is
then checked offline twice: once as a complete handoff, once with one segment
missing and once with a replacement segment from another claim round.

Run as ``python3 examples/handoff.py [destination]``.  Without a destination the
whole run uses a temporary directory.  With one, the downloaded segment files
and the receiver report are kept for inspection.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from walkthrough import Link, ROOT, batch, block, launch, running, seal, track  # noqa: E402

from afterring.encoding import canonical  # noqa: E402
from afterring.receiver import verify as verify_handoff  # noqa: E402

WIDTH = 64
PERIOD = 250
ROWS = 4096
SEGMENT = 512


def fill(link, start, count):
    for head in range(start, start + count, 64):
        items = [block(index, [index % 121 - 60] * WIDTH)
                 for index in range(head, min(start + count, head + 64))]
        batch(link, f"fill-{head}", items)


def seal_prefix(link, end):
    current = 0
    while current < end:
        step = min(end, current + 512)
        current = seal(link, step, expected=current)["sealed_to"]


def handoff(link, payload):
    return link.call("handoffs", payload)


def segment(link, claim, index):
    return link.call("handoff-segment", claim=claim, index=index)


def acknowledge(link, claim, received):
    return link.call("acknowledgements", {"claim": claim, "received": received})


def download(directory, body, name):
    path = directory / name
    path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return path


def collect(directory, link, claim, indices):
    for index in indices:
        body = segment(link, claim, index)
        download(directory, body, f"claim-{claim}-seg-{index}.json")
    acknowledge(link, claim, list(indices))


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("destination", type=Path, nargs="?")
    args = parser.parse_args()
    holder = TemporaryDirectory(prefix="afterring-handoff-") if args.destination is None else None
    base = Path(holder.name) if holder else args.destination
    if holder is None:
        base.mkdir(parents=True, exist_ok=False)
    root = base / "volume"
    receiver_a = base / "receiver-a"
    receiver_b = base / "receiver-b"
    receiver_c = base / "receiver-notes"
    for directory in (receiver_a, receiver_b, receiver_c):
        directory.mkdir(parents=True, exist_ok=True)
    result = {}
    started = monotonic()

    with running(root) as (link, _):
        track(link, width=WIDTH, period=PERIOD)
        fill(link, 0, ROWS)
        seal_prefix(link, ROWS)
        before_writes = link.window(start=0, end=512)

        claim = handoff(link, {"track": "coil-a", "start": 0, "end": ROWS, "segment_blocks": SEGMENT})
        record = claim["record"]
        assert len(record["segments"]) == ROWS // SEGMENT and record["blocks_total"] == ROWS
        assert all(item["blocks"] == SEGMENT for item in record["segments"])
        served = [segment(link, record["claim"], index) for index in (0, 1)]
        result["claim"] = {"claim": record["claim"], "round": record["round"],
                           "segments": len(record["segments"]), "sha256": record["sha256"],
                           "segment_bytes": [len(canonical(value)) for value in served],
                           "segment_blocks": SEGMENT}
        handed_out = [canonical(value) for value in served]

        # First browser takes segments 0, 1, 2 from the tail, and the collector
        # keeps writing the unsealed suffix while maintenance flushes and compacts.
        collector = {"batch": "suffix-a", "blocks": [block(index, [index % 89 - 44] * WIDTH)
                                                    for index in range(ROWS, ROWS + 64)]}
        with ThreadPoolExecutor(max_workers=2) as pool:
            take = pool.submit(collect, receiver_a, link, record["claim"], [0, 1, 2])
            write = pool.submit(link.call, "batches", collector)
            take.result(); write.result()
        link.job("flush")
        link.job("flush")
        plan = link.call("handoff", claim=record["claim"])
        assert plan["resume_from"] == 3 and plan["received_contiguous"] == 3
        result["browser_a"] = {"received": plan["received"], "resume_from": plan["resume_from"]}
        stable = [canonical(segment(link, record["claim"], index)) for index in (0, 1)]
        assert stable == handed_out

        # A compaction swaps every published run; already handed-out bytes and
        # the resume position must not move.
        link.job("flush")
        link.job("compact")
        after_compact = link.call("handoff", claim=record["claim"])
        assert after_compact["resume_from"] == 3
        assert [canonical(segment(link, record["claim"], index))
                for index in (0, 1)] == handed_out
        collector_b = {"batch": "suffix-b", "blocks": [block(index, [index % 89 - 44] * WIDTH)
                                                       for index in range(ROWS + 64, ROWS + 128)]}
        batch(link, collector_b["batch"], collector_b["blocks"])
        result["maintenance"] = {"recovered_compaction": True,
                                 "resume_from_after_compact": after_compact["resume_from"],
                                 "stable_segments": 2, "bytes_identical": True}
        mid = link.window(start=0, end=512)
        keys = ("start", "end", "sealed_to", "missing", "present", "continuous_to", "blocks")
        assert {key: mid[key] for key in keys} == {key: before_writes[key] for key in keys}
        first_batch_bytes = handed_out

    # Restart: the same claim record must resume where browser A stopped.
    with running(root) as (link, _):
        plan = link.call("handoff", claim=record["claim"])
        assert plan["resume_from"] == 3 and plan["received_contiguous"] == 3
        reopened = [canonical(segment(link, record["claim"], index)) for index in (0, 1)]
        assert reopened == first_batch_bytes
        # Browser B continues from exactly that point and also takes one out of order.
        for index in (3, 4, 5, 6, 7):
            body = segment(link, record["claim"], index)
            download(receiver_b, body, f"claim-{record['claim']}-seg-{index}.json")
            acknowledge(link, record["claim"], [index])
            current = link.call("handoff", claim=record["claim"])
            assert current["received_contiguous"] >= index + 1
        duplicate = acknowledge(link, record["claim"], [7])
        assert duplicate["replayed"] is True
        final = link.call("handoff", claim=record["claim"])
        assert final["complete"] is True
        result["browser_b"] = {"resumed_at": 3, "received": final["received"],
                               "contiguous": final["received_contiguous"],
                               "after_restart_ok": True, "bytes_identical": True}
        # Another claim over the same interval makes distinct replacement segments.
        other = handoff(link, {"track": "coil-a", "start": 0, "end": ROWS})
        assert other["record"]["round"] == record["round"] + 1
        download(receiver_c, segment(link, other["record"]["claim"], 3), "replacement-3.json")
        download(receiver_c, {"record": link.call("handoff", claim=other["record"]["claim"])},
                 "replacement-record.json")
        download(receiver_c, {"record": final["record"]}, "primary-record.json")

    combined = base / "receiver-combined"
    combined.mkdir(exist_ok=True)
    for source in (receiver_a, receiver_b):
        for path in source.iterdir():
            (combined / path.name).write_bytes(path.read_bytes())

    mark = monotonic()
    complete = verify_handoff(combined, record["claim"])
    complete_ms = (monotonic() - mark) * 1000
    assert complete["ok"] and complete["complete"]
    assert complete["blocks"] == ROWS and complete["segments_total"] == 8
    assert complete["replacements"] == []
    assert complete["received"] == list(range(8))
    served_bytes = [path.stat().st_size for path in combined.iterdir()]
    assert max(served_bytes) <= 256 * 1024 and complete_ms < 3000

    partial_dir = base / "receiver-partial"
    partial_dir.mkdir(exist_ok=True)
    for path in combined.iterdir():
        if path.name != f"claim-{record['claim']}-seg-3.json":
            (partial_dir / path.name).write_bytes(path.read_bytes())
    partial = verify_handoff(partial_dir, record["claim"])
    assert not partial["ok"] and partial["missing"] == [3]

    mixed = base / "receiver-mixed"
    mixed.mkdir(exist_ok=True)
    for path in partial_dir.iterdir():
        (mixed / path.name).write_bytes(path.read_bytes())
    for path in receiver_c.iterdir():
        (mixed / path.name).write_bytes(path.read_bytes())
    mixed_report = verify_handoff(mixed, record["claim"])
    assert not mixed_report["ok"] and mixed_report["replacements"]
    assert mixed_report["replacements"][0]["round"] == record["round"] + 1

    tampered = base / "receiver-tampered"
    tampered.mkdir(exist_ok=True)
    for path in combined.iterdir():
        (tampered / path.name).write_bytes(path.read_bytes())
    victim = tampered / f"claim-{record['claim']}-seg-0.json"
    value = json.loads(victim.read_text())
    value["blocks"][0][2][0] = 4321
    victim.write_text(json.dumps(value))
    bad = verify_handoff(tampered, record["claim"])
    assert not bad["ok"] and bad["unreadable"]

    total_ms = (monotonic() - started) * 1000
    result["receiver"] = {
        "complete": {key: complete[key] for key in ("ok", "complete", "missing", "blocks",
                                                    "segments_total", "replacements")},
        "partial_missing": partial["missing"], "partial_problems": partial["problems"],
        "replacement_rounds": [entry["round"] for entry in mixed_report["replacements"]],
        "mixed_problems": mixed_report["problems"], "tampered": bad["unreadable"],
        "verify_ms": round(complete_ms, 2), "under_three_seconds": complete_ms < 3000,
    }
    result["limits"] = {"max_segment_bytes": max(len(path.read_bytes())
                                                 for path in combined.iterdir()),
                        "segment_blocks": SEGMENT, "body_limit_kib": 256}
    result["total_ms"] = round(total_ms, 2)

    notes = {"claim": record["claim"], "track": "coil-a", "interval": [0, ROWS],
             "source_volume": root.name, "received_by_a": [0, 1, 2], "received_by_b": [3, 4, 5, 6, 7],
             "round": record["round"], "replacements": mixed_report["replacements"]}
    (base / "handoff-report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) +
                                              "\n", encoding="utf-8")
    (receiver_c / "receiver-notes.json").write_text(json.dumps(notes, ensure_ascii=False, indent=2),
                                                    encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if holder is not None:
        holder.cleanup()


if __name__ == "__main__":
    main()
