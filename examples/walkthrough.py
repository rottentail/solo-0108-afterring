"""Exercise the public HTTP interface and isolated, real volume files."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]


class Link:
    def __init__(self, base):
        self.base = base + "/afterring/v1/"

    def call(self, action, data=None, status=200, **params):
        url = self.base + action + "?" + urlencode(params)
        request = Request(url, data=json.dumps(data).encode() if data is not None else None,
                          headers={"Content-Type": "application/json"})
        try:
            response = urlopen(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            payload = json.load(response)
            assert response.code == status, (action, response.code, payload)
            return payload

    def window(self, track="coil-a", start=0, end=8, **params):
        return self.call("window", track=track, start=start, end=end, **params)

    def job(self, kind):
        initial = self.call("jobs", {"kind": kind})
        return self.wait_job(initial["job"])

    def wait_job(self, key):
        for _ in range(1000):
            job = self.call("jobs", job=key)
            if job["state"] in ("done", "failed"):
                assert job["state"] == "done", job
                return job
            sleep(.003)
        raise RuntimeError("维护作业超时")


def launch(volume):
    return subprocess.Popen([sys.executable, "-m", "afterring.server", "--port", "0", "--volume", str(volume)],
                            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


@contextmanager
def running(volume):
    process = launch(volume)
    try:
        line = process.stdout.readline().strip()
        if not line.startswith("http://"):
            raise RuntimeError(process.stderr.read())
        yield Link(line), process
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


def track(link, name="coil-a", width=4, origin=1000, period=250):
    return link.call("tracks", {"track": name, "origin_us": origin, "period_us": period, "width": width})


def block(index, values=None, name="coil-a", expected=0):
    return {"track": name, "index": index, "expected": expected, "samples": values}


def batch(link, label, items, status=200, review=None):
    payload = {"batch": label, "blocks": items}
    if review is not None:
        payload["review"] = review
    return link.call("batches", payload, status=status)


def seal(link, end, name="coil-a", expected=0, status=200):
    return link.call("seals", {"track": name, "end": end, "expected": expected}, status=status)


def watch(result, name, **data):
    result[name] = data


def workflow(root, result):
    with running(root) as (link, process):
        geometry = track(link)
        track(link, "coil-b", width=2, origin=1500, period=420)
        duplicate = link.call("tracks", geometry, status=409)
        assert duplicate["error"] == "track_exists"
        watch(result, "register", geometry=geometry, duplicate=duplicate["error"])

        initial = [block(0, [0, 0, 0, 0]), block(2, [7, 8, 9, 10]), block(0, [1, -1], "coil-b")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            submissions = list(pool.map(lambda _: batch(link, "pulse-alpha", initial), range(2)))
        revision = submissions[0]["seq"]
        assert {entry["replayed"] for entry in submissions} == {True, False}
        assert all(entry["seq"] == revision for entry in submissions)
        collision = batch(link, "pulse-alpha", [block(3, [9]*4)], 409)
        assert collision["error"] == "batch_reused"
        watch(result, "commit", shared_seq=revision, reused=collision["error"], submissions=submissions)

        old = link.call("observations", {})["ticket"]
        original = link.window(ticket=old)
        assert original["missing"] == [[1, 2], [3, 8]]
        assert original["blocks"][0]["samples"] == [0]*4
        missing = seal(link, 3, status=409)
        assert missing["missing"] == [[1, 2]] and missing["sealed_to"] == 0
        watch(result, "coverage", old_gaps=original["missing"], zero_present=True, seal_gap=missing["missing"])

        update = batch(link, "pulse-beta", [block(1, [2, 3, 6, 8]), block(2, None, expected=revision)])
        conflict = batch(link, "pulse-conflict", [block(0, [7]*4, expected=revision-1), block(5, [8]*4)], 409)
        assert conflict["error"] == "block_changed" and link.window(start=5, end=6)["present"] == 0
        assert link.window(ticket=old) == original and link.window()["missing"] == [[2, 8]]
        watch(result, "correction", seq=update["seq"], conflict=conflict["error"], gap_after=link.window()["missing"])
        finished = seal(link, 2)
        denied = batch(link, "pulse-protect", [block(0, [7]*4, expected=revision)], 409)
        assert denied["error"] == "sealed_block" and link.window(ticket=old)["sealed_to"] == 0
        watch(result, "seal", sealed_to=finished["sealed_to"], old_sealed_to=0, rejection=denied["error"])

        first = link.job("flush")
        assert first["result"]["covered"] == finished["seq"] and len(link.call("status")["logs"]) == 1
        assert not link.job("flush")["result"]["changed"]
        watch(result, "flush", covered=first["result"]["covered"], elapsed_ms=first["elapsed_ms"])
        batch(link, "pulse-gamma", [block(2, [9]*4), block(3, [4]*4)])
        discarded = batch(link, "pulse-withdraw", [block(3, None, expected=link.call("receipts", batch="pulse-gamma")["seq"])])
        second = link.job("flush")
        assert second["result"]["covered"] == discarded["seq"]
        before = link.call("status")
        pinned = link.call("observations", {})["ticket"]
        pinned_window = link.window(ticket=pinned)
        job_id = link.call("jobs", {"kind": "compact"})["job"]
        batch(link, "pulse-delta", [block(5, [8]*4), block(1, [2, 5], "coil-b")])
        merged = link.wait_job(job_id)
        after = link.call("status")
        assert len(before["runs"]) == 2 and len(after["runs"]) == 1
        assert link.window(ticket=old) == original and link.window(ticket=pinned) == pinned_window
        assert link.window(start=3, end=4)["present"] == 0
        assert not link.job("compact")["result"]["changed"]
        watch(result, "compact", before_runs=len(before["runs"]), after_runs=len(after["runs"]),
              input_bytes=merged["result"]["input_bytes"], output_bytes=merged["result"]["bytes"],
              elapsed_ms=merged["elapsed_ms"], online_seq=after["head"])

        evidence = link.call("evidence", track="coil-a", start=0, end=8, ticket=old)
        verified = link.call("verify", evidence)
        assert verified["missing"] == original["missing"] and evidence["window"] == original
        evidence["window"]["blocks"][0]["samples"][0] = 15
        assert link.call("verify", evidence, status=422)["error"] == "evidence_invalid"
        watch(result, "evidence", size=len(json.dumps(evidence)), verified=verified)
        link.call("observations", {"release": old})
        assert link.window(ticket=old, status=404)["error"] == "unknown_observation"
        watch(result, "observation", old_seq=original["seq"], pinned_seq=pinned_window["seq"], live_seq=after["head"])
        second_opener = launch(root)
        _, error = second_opener.communicate(timeout=8)
        assert second_opener.returncode == 2 and "已有持有进程" in error
        live_window = link.window()
        assert link.call("status")["observations"] == 1
        watch(result, "status", open_observations=1, own_process=process.pid, independent_open="refused")
    with running(root) as (link, _):
        assert link.window() == live_window
        assert link.call("receipts", batch="pulse-delta")["blocks"] == 2
        assert link.window(ticket=pinned, status=404)["error"] == "unknown_observation"
        watch(result, "recovery", **link.call("status")["recovery"])


def active_log(volume):
    info = json.loads((volume / "volume.arc").read_text())["manifest"]
    return volume / info["logs"][-1]


def split_wal(raw):
    frames = []
    while raw:
        assert len(raw) >= 12 and raw[:4] == b"ARW1"
        size = int.from_bytes(raw[4:8], "big") + 12
        assert len(raw) >= size
        frames.append(raw[:size])
        raw = raw[size:]
    return frames


def recovery_samples(base, result, samples=None):
    source = base / "source"
    with running(source) as (link, _):
        track(link)
        batch(link, "acknowledged", [block(0, [0]*4)])
        seal(link, 1)
        link.job("flush")
        batch(link, "during-lull", [block(2, [2]*4)])
        batch(link, "last-candidate", [block(1, [3]*4)])
        end = link.window()
    log = active_log(source)
    older, last = split_wal(log.read_bytes())
    torn_count = len(last) // 2
    if samples:
        samples.mkdir(parents=True, exist_ok=False)
    for name, payload in (("complete", older + last), ("partial", older + last[:torn_count]),
                          ("reordered", last + older), ("checksum", older + last[:-1] + bytes([last[-1] ^ 1]))):
        target = base / name
        shutil.copytree(source, target)
        active_log(target).write_bytes(payload)
        if samples:
            shutil.copytree(target, samples / name, ignore=shutil.ignore_patterns("volume.lock"))
        if name in ("complete", "partial"):
            started = monotonic()
            with running(target) as (link, _):
                view = link.window()
                facts = link.call("status")["recovery"]
                facts["ready_ms"] = round((monotonic() - started) * 1000, 2)
                assert view["sealed_to"] == 1 and view["blocks"][0]["samples"] == [0]*4
                if name == "complete":
                    assert view == end and facts["discarded_tail_bytes"] == 0
                else:
                    assert view["missing"] == [[1, 2], [3, 8]] and facts["discarded_tail_bytes"] == torn_count
                link.call("receipts", batch="last-candidate", status=200 if name == "complete" else 404)
            with running(target) as (link, _):
                assert link.window() == view and link.call("status")["recovery"]["discarded_tail_bytes"] == 0
            result[name] = {**facts, "missing": view["missing"], "sealed_to": view["sealed_to"], "second_open_same": True}
        else:
            proc = launch(target)
            _, error = proc.communicate(timeout=8)
            assert proc.returncode == 2 and active_log(target).read_bytes() == payload
            result[name] = {"exit": proc.returncode, "unchanged": True, "reason": error.strip()}
    if samples:
        notes = {"recorded_client_receipts": ["acknowledged", "during-lull"],
                 "last_response_observed": False, "track": "coil-a", "window": [0, 8],
                 "source": "将示例最后一批视为客户端未取得回执，随后从同一状态制作四份独立卷"}
        (samples / "client-observations.json").write_text(json.dumps(notes, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=Path, help="将四份独立恢复样本写入指定的新目录")
    args = parser.parse_args()
    result = {}
    with TemporaryDirectory(prefix="afterring-example-") as directory:
        base = Path(directory)
        workflow(base / "workflow", result)
        recovery_samples(base / "recovery", result, args.samples)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
