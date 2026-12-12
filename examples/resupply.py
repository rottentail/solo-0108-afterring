"""Exercise the read-only resupply plan: two disconnected boxes, batched corrections, replay order."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep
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

    def plan(self, batches, ticket=None, expected_seq=None, status=200):
        data = {"batches": batches}
        if ticket:
            data["ticket"] = ticket
        if expected_seq is not None:
            data["expected_seq"] = expected_seq
        return self.call("resupply", data, status=status)

    def job(self, kind):
        key = self.call("jobs", {"kind": kind})["job"]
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
        yield Link(line)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


def track(link, name, width=4):
    return link.call("tracks", {"track": name, "origin_us": 1000, "period_us": 250, "width": width})


def block(index, name="coil-a", expected=0, values=(1, 2, 3, 4)):
    return {"track": name, "index": index, "expected": expected,
            "samples": None if values is None else list(values)}


def item(batch, blocks, depends_on=None):
    entry = {"batch": batch, "blocks": blocks}
    if depends_on is not None:
        entry["depends_on"] = list(depends_on)
    return entry


def states(plan):
    return {entry["batch"]: entry["status"] for entry in plan["batches"]}


def by_batch(plan):
    return {entry["batch"]: entry for entry in plan["batches"]}


def check_replay(plan):
    """The replay list must already be in an order where each batch's expected revision matches."""
    revisions = {}
    for entry in plan["replay"]:
        for block in entry["blocks"]:
            key = (block["track"], block["index"])
            expected = revisions.get(key)
            assert expected is None or expected == block["expected"], ("replay out of order", key)
            revisions[key] = block["expected"] + 1
    return True


def scenario_cross_box(root, result):
    """两盒断线时各自缓存：甲后批修正前批块，乙另一道独立采样；两个盒都已提交过原批。"""
    with running(root / "volume") as link:
        track(link, "coil-a", width=4)
        track(link, "coil-b", width=2)
        alpha = link.call("batches", {"batch": "boxa-alpha", "blocks": [
            block(0), block(1), block(0, "coil-b", values=(5, -5))]})
        beta = link.call("batches", {"batch": "boxa-beta", "blocks": [
            block(1, expected=alpha["seq"], values=(9, 9, 9, 9))]})
        gamma = link.call("batches", {"batch": "boxb-gamma", "blocks": [
            block(0, "coil-b", expected=alpha["seq"], values=(7, 7)),
            block(1, "coil-b", values=(8, 8))]})
        delta = link.call("batches", {"batch": "boxb-delta", "blocks": [
            block(2, "coil-b", values=(3, 3))]})
        lost = link.call("batches", {"batch": "boxb-lost", "blocks": [
            block(4, "coil-b", values=(1, 1))]})

        known = [
            item("boxa-alpha", [block(0), block(1), block(0, "coil-b", values=(5, -5))]),
            item("boxa-beta", [block(1, expected=alpha["seq"], values=(9, 9, 9, 9))],
                 depends_on=["boxa-alpha"]),
            item("boxb-gamma", [block(0, "coil-b", expected=alpha["seq"], values=(7, 7)),
                                block(1, "coil-b", values=(8, 8))],
                 depends_on=["boxa-alpha"]),
            item("boxb-delta", [block(2, "coil-b", values=(3, 3))], depends_on=["boxb-gamma"]),
            item("boxb-lost", [block(4, "coil-b", values=(1, 1))], depends_on=["boxb-delta"]),
        ]
        plan = link.plan(known)
        assert set(states(plan).values()) == {"confirmed"}, plan
        assert plan["summary"]["confirmed"] == 5 and plan["replay"] == []
        facts = by_batch(plan)
        for name, entry in facts.items():
            citation = entry["evidence"][0]
            assert citation["source"] == "receipt" and citation["batch"] == name
            assert citation["seq"] in (alpha["seq"], beta["seq"], gamma["seq"], delta["seq"], lost["seq"])

        pending = link.plan([
            item("boxa-eps", [block(5, "coil-b", values=(2, 2))], depends_on=["boxb-lost"]),
            item("boxa-zeta", [block(6, "coil-b", values=(4, 4))], depends_on=["boxa-eps"]),
            item("boxb-eta", [block(5, "coil-a")]),
        ])
        status = states(pending)
        assert status == {"boxa-eps": "ready", "boxa-zeta": "ready", "boxb-eta": "ready"}, pending
        assert [entry["batch"] for entry in pending["replay"]] == ["boxa-eps", "boxa-zeta", "boxb-eta"]
        waiting = by_batch(pending)["boxa-zeta"]["evidence"]
        assert waiting == [] and by_batch(pending)["boxa-zeta"]["dependencies"][0]["state"] == "ready"
        check_replay(pending)
        result["cross_box"] = {
            "confirmed": plan["summary"],
            "receipts": {name: facts[name]["evidence"][0]["seq"] for name in facts},
            "pending": status,
            "ready_order": [entry["batch"] for entry in pending["replay"]],
            "waiting_on": waiting,
        }


def scenario_rewrite(root, result):
    """甲前批收下回执后一个指定块被改写一次；后批仍期待前批修订，不能照旧单重投。"""
    with running(root / "volume") as link:
        track(link, "coil-a", width=4)
        first = link.call("batches", {"batch": "boxa-first", "blocks": [block(0), block(1)]})
        before = link.call("receipts", batch="boxa-first")
        rewrite = link.call("batches", {"batch": "boxa-rewrite", "blocks": [
            block(1, expected=first["seq"], values=(9, 9, 9, 9))]})
        after = link.call("receipts", batch="boxa-first")
        assert before == after == {"batch": "boxa-first", "seq": first["seq"],
                                   "digest": first["digest"], "blocks": 2}
        stale = link.plan([
            item("boxa-first", [block(0), block(1)]),
            item("boxa-second", [block(1, expected=first["seq"], values=(7, 7, 7, 7))],
                 depends_on=["boxa-first"]),
        ])
        status = states(stale)
        assert status == {"boxa-first": "confirmed", "boxa-second": "redo"}, stale
        fact = by_batch(stale)["boxa-second"]["evidence"][0]
        assert fact == {"source": "block", "track": "coil-a", "index": 1,
                        "reason": "revision_changed", "expected": first["seq"], "actual": rewrite["seq"]}
        assert by_batch(stale)["boxa-second"]["cause"] == "position"
        fresh = link.plan([
            item("boxa-second", [block(1, expected=rewrite["seq"], values=(7, 7, 7, 7))],
                 depends_on=["boxa-first"]),
        ], expected_seq=rewrite["seq"])
        assert states(fresh) == {"boxa-second": "ready"}, fresh
        assert by_batch(fresh)["boxa-second"]["dependencies"][0]["receipt"]["seq"] == first["seq"]
        check_replay(fresh)
        result["rewrite"] = {
            "receipt_before": before, "receipt_after": after, "rewrite_seq": rewrite["seq"],
            "stale_plan": status, "stale_evidence": fact,
            "fresh_plan": states(fresh), "fresh_expected": rewrite["seq"],
        }


def scenario_absent(root, result):
    """甲前批在目标卷根本没出现；后批等前批确认才可复核，乙盒独立批仍进补投安排。"""
    with running(root / "volume") as link:
        track(link, "coil-a", width=4)
        track(link, "coil-b", width=2)
        other = link.call("batches", {"batch": "boxb-independent", "blocks": [
            block(0, "coil-b", values=(6, 6))]})
        plan = link.plan([
            item("boxa-target-first", [block(0), block(1)]),
            item("boxa-target-second", [block(2)], depends_on=["boxa-target-first"]),
            item("boxa-target-last", [block(3)], depends_on=["boxa-target-second"]),
            item("boxb-independent", [block(0, "coil-b", values=(6, 6))]),
            item("boxb-continued", [block(1, "coil-b", values=(1, 1))], depends_on=["boxb-independent"]),
        ])
        status = states(plan)
        assert status == {"boxa-target-first": "ready", "boxa-target-second": "ready",
                          "boxa-target-last": "ready", "boxb-independent": "confirmed",
                          "boxb-continued": "ready"}, plan
        before_squatter = status
        assert [entry["batch"] for entry in plan["replay"]] == [
            "boxa-target-first", "boxa-target-second", "boxa-target-last", "boxb-continued"]
        assert by_batch(plan)["boxa-target-second"]["dependencies"][0]["state"] == "ready"
        independent = by_batch(plan)["boxb-independent"]
        assert independent["evidence"][0]["source"] == "receipt"

        link.call("batches", {"batch": "boxa-squatter", "blocks": [
            block(0, values=(0, 0, 0, 0)), block(1, values=(0, 0, 0, 0))]})
        blocked = link.plan([
            item("boxa-target-first", [block(0), block(1)]),
            item("boxa-target-second", [block(2)], depends_on=["boxa-target-first"]),
            item("boxa-target-last", [block(3)], depends_on=["boxa-target-second"]),
        ])
        first = by_batch(blocked)["boxa-target-first"]
        assert first["status"] == "redo"
        assert first["evidence"][0]["reason"] == "revision_changed"
        status = states(blocked)
        assert status == {"boxa-target-first": "redo", "boxa-target-second": "blocked",
                          "boxa-target-last": "blocked"}, blocked
        second = by_batch(blocked)["boxa-target-second"]
        last = by_batch(blocked)["boxa-target-last"]
        assert second["stopped_after"] == "boxa-target-first"
        assert last["stopped_after"] == "boxa-target-first"
        assert second["evidence"][0]["source"] == "dependency"
        assert second["evidence"][0]["root"]["evidence"][0]["reason"] == "revision_changed"
        result["absent"] = {
            "plan": before_squatter, "independent": independent["evidence"][0],
            "blocked": status,
            "redirect": {"second": second["stopped_after"], "last": last["stopped_after"]},
            "root_evidence": second["evidence"][0]["root"]["evidence"][0],
        }


def scenario_sixteen(root, result):
    """跨两道 16 批，其中一个同号异文；所有依赖它的批停在该批之后，对账不新增回执。"""
    with running(root / "volume") as link:
        track(link, "coil-a", width=4)
        track(link, "coil-b", width=2)
        entries = []
        for order in range(16):
            lane = "coil-a" if order % 2 == 0 else "coil-b"
            values = (order, order + 1) if lane == "coil-b" else (order, 1, 2, 3)
            entries.append(item(f"batch-{order:02d}", [block(order, lane, values=values)],
                                depends_on=[f"batch-{order - 1:02d}"] if order else []))
        twin = b'{"batch": "batch-05", "blocks": [{"track": "coil-a", "index": 40, "expected": 0, "samples": [4, 5, 6, 7]}]}'
        entries.append(json.loads(twin))
        entries[0]["depends_on"] = []
        head_before = link.call("status")["head"]
        plan = link.plan(entries, expected_seq=head_before)
        lookup = by_batch(plan)
        assert lookup["batch-05"]["status"] == "redo", plan
        collision = lookup["batch-05"]["evidence"][0]
        assert collision["source"] == "plan" and collision["reason"] == "batch_number_collision"
        assert len(collision["digests"]) == 2
        for order in range(6, 16):
            name = f"batch-{order:02d}"
            assert lookup[name]["status"] == "blocked", (name, lookup[name])
            assert lookup[name]["stopped_after"] == "batch-05", lookup[name]
        for order in range(0, 5):
            assert lookup[f"batch-{order:02d}"]["status"] == "ready", lookup[f"batch-{order:02d}"]
        again = link.plan(entries, expected_seq=head_before)
        assert again == plan
        assert link.call("status")["head"] == head_before
        check_replay(plan)
        result["sixteen"] = {
            "summary": plan["summary"], "states": states(plan),
            "stop_after": {name: lookup[name].get("stopped_after")
                           for name in lookup if lookup[name]["status"] == "blocked"},
            "collision_digests": len(collision["digests"]),
            "head_before": head_before, "head_after": link.call("status")["head"],
            "replay_order": [entry["batch"] for entry in plan["replay"]],
        }


def scenario_window(root, result):
    """改写和刷段穿插一次；旧观察给相同安排，新观察可以改变安排，对账不新增采样回执。"""
    with running(root / "volume") as link:
        track(link, "coil-a", width=4)
        first = link.call("batches", {"batch": "win-first", "blocks": [block(0)]})
        ticket = link.call("observations", {})["ticket"]
        frozen_seq = link.call("window", track="coil-a", start=0, end=1, ticket=ticket)["seq"]
        work = [
            item("win-first", [block(0)]),
            item("win-second", [block(0, expected=first["seq"], values=(2, 2, 2, 2))],
                 depends_on=["win-first"]),
        ]
        old = link.plan(work, ticket=ticket)
        assert states(old)["win-second"] == "ready", old
        head_before = link.call("status")["head"]
        link.call("batches", {"batch": "win-rewrite", "blocks": [
            block(0, expected=first["seq"], values=(0, 0, 0, 0))]})
        link.job("flush")
        link.call("batches", {"batch": "win-later", "blocks": [block(2)]})
        link.job("flush")
        head_after = link.call("status")["head"]
        assert head_after > head_before
        same = link.plan(work, ticket=ticket)
        assert same == old, "固定观察票应给出相同安排"
        assert link.call("status")["head"] == head_after
        now = link.plan(work, expected_seq=head_after)
        changed = states(now)
        assert changed == {"win-first": "confirmed", "win-second": "redo"}, now
        assert now["batches"][1]["evidence"][0]["actual"] > first["seq"]
        late = link.plan([item("win-later", [block(2)])])
        assert states(late) == {"win-later": "confirmed"}
        stale = link.plan(work, expected_seq=head_before, status=409)
        assert stale["error"] == "view_changed"
        assert link.call("status")["head"] == head_after
        result["window"] = {
            "frozen_seq": frozen_seq, "old": states(old), "same_plan": same == old,
            "new": changed, "head_before": head_before, "head_after": head_after,
            "stale_guard": stale["error"], "late_receipt": late["batches"][0]["evidence"][0]["seq"],
        }


def scenario_rejection(root, result):
    """安排入口只拒绝清单本身不合法，不产生卷变更。"""
    with running(root / "volume") as link:
        track(link, "coil-a", width=4)
        before = link.call("status")["head"]
        bad = [
            ({"batches": []}, 400, "plan_size"),
            ({"batches": [item("x", [block(0)])], "extra": 1}, 400, "invalid_plan"),
            ({"batches": [item("x", [block(0)], depends_on=["y", "y"])]}, 400, "duplicate_dependency"),
            ({"batches": [{"batch": "x", "blocks": [block(0)], "stray": 1}]}, 400, "invalid_plan"),
            ({"batches": [{"batch": "x"}]}, 400, "invalid_plan"),
        ]
        seen = []
        for body, status, code in bad:
            failure = link.call("resupply", body, status=status)
            assert failure["error"] == code, failure
            seen.append(code)
        same_number = link.plan([item("twice", [block(0)]), item("twice", [block(1)])])
        assert states(same_number) == {"twice": "redo"}
        assert same_number["batches"][0]["evidence"][0]["reason"] == "batch_number_collision"
        empty = link.plan([item("empty-track", [block(0, "ghost", values=(1, 1))])])
        assert states(empty) == {"empty-track": "redo"}
        assert empty["batches"][0]["evidence"][0]["reason"] == "unknown_track"
        assert link.call("status")["head"] == before
        result["rejection"] = {"errors": seen, "head_unchanged": before,
                               "collision": "batch_number_collision",
                               "unknown_track": empty["batches"][0]["evidence"][0]["reason"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    result = {}
    with TemporaryDirectory(prefix="afterring-resupply-") as directory:
        base = Path(directory)
        scenario_cross_box(base / "cross", result)
        scenario_rewrite(base / "rewrite", result)
        scenario_absent(base / "absent", result)
        scenario_sixteen(base / "sixteen", result)
        scenario_window(base / "window", result)
        scenario_rejection(base / "rejection", result)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
