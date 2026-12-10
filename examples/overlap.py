"""Measure one local workload against a live service and the same volume after recovery."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from statistics import quantiles
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from walkthrough import batch, block, running, seal, track


def fill(link, start, count, revision=0):
    for head in range(start, start + count, 64):
        items = [block(index, [index % 121 - 60] * 64, expected=revision)
                 for index in range(head, min(start + count, head + 64))]
        batch(link, f"fill-{head}", items)


def exercise(root, rows):
    with running(root) as (link, _):
        track(link, width=64)
        track(link, "coil-b", width=2, origin=1500, period=420)
        fill(link, 0, rows)
        seal(link, 256)
        flush = link.job("flush")
        fill(link, rows, rows)
        link.job("flush")
        track_ticket = link.call("observations", {})["ticket"]
        pinned = link.window(start=0, end=512, ticket=track_ticket)
        b_writer = {"batch": "overlap", "blocks": [block(0, [2, -2], "coil-b")]}
        mark = monotonic()
        started = link.call("jobs", {"kind": "compact"})["job"]
        busy = False
        for _ in range(100):
            state = link.call("jobs", job=started)["state"]
            if state != "queued":
                busy = state == "running"
                break
            sleep(.001)
        with ThreadPoolExecutor(max_workers=2) as pool:
            future_write = pool.submit(link.call, "batches", b_writer)
            future_read = pool.submit(link.window, start=0, end=512, ticket=track_ticket)
            receipt = future_write.result()
            old_window = future_read.result()
        live_ms = (monotonic() - mark) * 1000
        write_before_job_done = link.call("jobs", job=started)["state"] == "running"
        result = link.wait_job(started)
        assert old_window == pinned and link.window("coil-b", 0, 1)["present"] == 1
        assert result["result"]["inputs"] == 2
        # Compare the work of transmitting the full fixed window with a coverage-only request.
        timings = {"window": [], "coverage": [], "evidence": [], "verify": []}
        evidence = None
        for _ in range(10):
            for action in timings:
                start = monotonic()
                if action == "verify":
                    link.call(action, evidence)
                else:
                    data = link.call(action, track="coil-a", start=0, end=512, ticket=track_ticket)
                    if action == "evidence":
                        evidence = data
                timings[action].append((monotonic() - start) * 1000)
        evidence_bytes = len(json.dumps(evidence, separators=(",", ":")).encode())
        samples = link.window(start=0, end=512)
    mark = monotonic()
    with running(root) as (link, _):
        ready_ms = (monotonic() - mark) * 1000
        recovery = link.call("status")["recovery"]
        assert link.window(start=0, end=512) == samples
        assert link.call("receipts", batch="overlap") == {k: v for k, v in receipt.items() if k != "replayed"}
    return {"blocks": 2 * rows, "samples_per_block": 64, "observed_running": busy,
            "write_before_job_done": write_before_job_done, "job_to_write_and_fixed_read_ms": round(live_ms, 2),
            "compaction": result, "flush_ms": flush["elapsed_ms"], "evidence_bytes": evidence_bytes,
            "http_p90_ms": {k: round(quantiles(v, n=10, method="inclusive")[8], 2) for k, v in timings.items()},
            "ready_ms": round(ready_ms, 2), "recovery": recovery}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=4096, choices=[512, 4096, 8192])
    options = parser.parse_args()
    with TemporaryDirectory(prefix="afterring-overlap-") as directory:
        result = exercise(Path(directory), options.rows)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
