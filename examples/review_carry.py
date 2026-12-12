"""Carry a same-shift review into a correction batch and record what it covered.

Every scenario runs a real service process against an isolated temporary volume. The
withdrawal scenario reopens its volume to retrieve the receipt again; the final
scenario checks that a fixed observation keeps the blocks it saw.
"""
import argparse
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from walkthrough import batch, block, running, track


def review(link, label, items, status=200):
    return link.call("reviews", {"review": label, "blocks": items}, status=status)


def seen(name, index, revision):
    return {"track": name, "index": index, "expected": revision}


def receipt(link, label):
    return link.call("receipts", batch=label)


def zero_review(root, result):
    """Review genuine zero-valued blocks, then carry that review unchanged."""
    with running(root) as (link, _):
        track(link)
        first = batch(link, "zero-seed", [block(index, [0, 0, 0, 0]) for index in range(4)])
        items = [seen("coil-a", index, first["seq"]) for index in range(4)]
        authored = review(link, "zero-review", items)
        assert authored["count"] == 4 and authored["seq"] > first["seq"]
        replayed = review(link, "zero-review", items)
        assert replayed["replayed"] is True and replayed["seq"] == authored["seq"]
        result["zero_review"] = {"authored": authored, "replayed": replayed}

        again = batch(link, "zero-carry", [block(index, [0, 0, 0, 0], expected=first["seq"])
                                           for index in range(4)], review="zero-review")
        assert again["seq"] == authored["seq"] + 1
        assert [item["index"] for item in again["carried"]] == [0, 1, 2, 3]
        assert again["written"] == [] and again["review_seq"] == authored["seq"]
        result["zero_review"]["carried"] = again
        for index in range(4):
            assert link.window(start=index, end=index + 1)["blocks"][0]["samples"] == [0, 0, 0, 0]
        result["zero_review"]["window_unchanged"] = True


def twice_written_elsewhere(root, result):
    """Two writes on another track leave the original review carryable."""
    with running(root) as (link, _):
        track(link)
        track(link, "coil-b", width=2, origin=1500, period=420)
        seed = batch(link, "twice-seed", [block(0, [1, 2, 3, 4])])
        held = review(link, "twice-review", [seen("coil-a", 0, seed["seq"])])
        first = batch(link, "twice-other-1", [block(0, [2, -2], "coil-b")])
        second = batch(link, "twice-other-2", [block(1, [-3, 3], "coil-b")])
        assert held["seq"] < first["seq"] < second["seq"]
        carried = batch(link, "twice-carry",
                        [block(0, [1, 2, 3, 4], expected=seed["seq"])], review="twice-review")
        assert [item["index"] for item in carried["carried"]] == [0]
        assert carried["written"] == [] and carried["review_seq"] == held["seq"]
        result["twice_written"] = {"review": held, "other_1": first["seq"], "other_2": second["seq"],
                                   "carried": carried}
        assert link.window(start=0, end=1)["blocks"][0]["samples"] == [1, 2, 3, 4]
        assert link.window("coil-b", 0, 2)["present"] == 2


def withdraw_and_refill(root, result):
    """A withdrawn and byte-identical refill loses the old review; the whole batch stalls."""
    with running(root) as (link, _):
        track(link)
        seed = batch(link, "withdraw-seed", [block(0, [2, 4, 6, 8]), block(4, [1, 1, 1, 1])])
        held = review(link, "withdraw-review", [seen("coil-a", 4, seed["seq"])])
        gone = batch(link, "withdraw-gone", [block(4, None, expected=seed["seq"])])
        refilled = batch(link, "withdraw-refill", [block(4, [1, 1, 1, 1], expected=0)])
        assert refilled["seq"] == gone["seq"] + 1
        assert link.window(start=4, end=5)["blocks"][0]["samples"] == [1, 1, 1, 1]

        # Block 1 is an ordinary new block that would be accepted on its own; block 4
        # handles the stale review. Neither may change because the batch stalls.
        payload = [block(1, [7, 7, 7, 7]), block(4, [1, 1, 1, 1], expected=refilled["seq"])]
        conflict = batch(link, "withdraw-mixed", payload, review="withdraw-review", status=409)
        assert conflict["error"] == "review_stale"
        assert conflict["index"] == 4 and conflict["reviewed_revision"] == seed["seq"]
        assert link.window(start=1, end=2)["present"] == 0
        assert link.window(start=4, end=5)["blocks"][0]["seq"] == refilled["seq"]
        result["withdraw_mixed"] = {"review": held, "conflict": conflict,
                                    "unchanged": {"block1_present": 0, "block4_seq": refilled["seq"]}}

        fresh = review(link, "withdraw-fresh", [seen("coil-a", 4, refilled["seq"])])
        retried = batch(link, "withdraw-mixed", payload, review="withdraw-fresh")
        assert [item["index"] for item in retried["carried"]] == [4]
        assert [item["index"] for item in retried["written"]] == [1]
        assert retried["review"] == "withdraw-fresh" and retried["review_seq"] == fresh["seq"]
        result["withdraw_retry"] = {"review": fresh, "receipt": retried}

    # Reopen the same volume and find that exact receipt again.
    with running(root) as (link, _):
        recovered = receipt(link, "withdraw-mixed")
        assert recovered == {key: value for key, value in retried.items() if key != "replayed"}
        assert link.call("reviews", review="withdraw-fresh")["count"] == 1
        result["withdraw_reopen"] = {"receipt": recovered,
                                     "recovery": link.call("status")["recovery"]}


def mixed_32(root, result):
    """A 32-block mix of carries and new writes; replaying its batch id adds one revision."""
    with running(root) as (link, _):
        track(link)
        seed = batch(link, "bulk-seed", [block(index, [index - 16] * 4) for index in range(16)])
        rubric = review(link, "bulk-review", [seen("coil-a", index, seed["seq"]) for index in range(16)])
        payload = [block(index, [index - 16] * 4, expected=seed["seq"]) for index in range(16)]
        payload += [block(index, [100 + index] * 4) for index in range(16, 32)]
        head_before = link.call("status")["head"]
        accepted = batch(link, "bulk-mixed", payload, review="bulk-review")
        assert len(accepted["carried"]) == 16 and len(accepted["written"]) == 16
        assert accepted["carried"][0]["index"] == 0 and accepted["written"][0]["index"] == 16
        head_after_write = link.call("status")["head"]
        replay = batch(link, "bulk-mixed", payload, review="bulk-review")
        assert replay["replayed"] is True and replay["seq"] == accepted["seq"]
        head_after_replay = link.call("status")["head"]
        assert head_after_write - head_before == 1 and head_after_replay == head_after_write
        result["mixed_32"] = {"review": rubric, "accepted": accepted, "replay": replay,
                              "batch_added_revision": head_after_write - head_before,
                              "replay_added_revision": head_after_replay - head_after_write}
        assert link.window(start=0, end=32)["present"] == 32


def fixed_view(root, result, sample_destination):
    """A fixed observation keeps the blocks it saw even as carries and writes land."""
    with running(root) as (link, _):
        track(link)
        seed = batch(link, "pin-seed", [block(0, [10] * 4), block(1, [20] * 4)])
        review(link, "pin-review", [seen("coil-a", 0, seed["seq"]), seen("coil-a", 1, seed["seq"])])
        ticket = link.call("observations", {})["ticket"]
        pinned = link.window(start=0, end=2, ticket=ticket)
        assert pinned["blocks"][0]["samples"] == [10] * 4

        batch(link, "pin-carry", [block(0, [10] * 4, expected=seed["seq"]),
                                  block(1, [20] * 4, expected=seed["seq"])], review="pin-review")
        batch(link, "pin-write", [block(0, [99] * 4, expected=seed["seq"])])
        assert link.window(start=0, end=2, ticket=ticket) == pinned
        live = link.window(start=0, end=2)
        assert live["blocks"][0]["samples"] == [99] * 4
        result["fixed_view"] = {"pinned": pinned, "live_samples": live["blocks"][0]["samples"],
                                "live_seq": live["seq"]}
        if sample_destination:
            shutil.copytree(root, sample_destination, ignore=shutil.ignore_patterns("volume.lock"))
    return pinned


def reopen_pinned(root, result, pinned):
    with running(root) as (link, _):
        recovered = receipt(link, "pin-carry")
        assert recovered["carried"] and recovered["review_seq"]
        assert link.call("status")["needs_restart"] is False
        current = link.window(start=0, end=2)
        assert current["blocks"][0]["samples"] == [99] * 4
        assert link.call("reviews", review="pin-review")["count"] == 2
        result["fixed_reopen"] = {"receipt": recovered, "live_seq": current["seq"],
                                  "pinned_seq": pinned["seq"],
                                  "recovery": link.call("status")["recovery"]}


def replay_rules(root, result):
    """A batch id binds to the review it carried, and a review id binds to its blocks."""
    with running(root) as (link, _):
        track(link)
        seed = batch(link, "rules-seed", [block(0, [1] * 4), block(1, [2] * 4)])
        made = review(link, "rules-review", [seen("coil-a", 0, seed["seq"])])
        reused = review(link, "rules-review", [seen("coil-a", 1, seed["seq"])], status=409)
        assert reused["error"] == "review_reused"
        missing = link.call("reviews", review="rules-absent", status=404)
        assert missing["error"] == "unknown_review"
        bad_batch = batch(link, "rules-batch", [block(0, [1] * 4, expected=seed["seq"])],
                          review="rules-absent", status=409)
        assert bad_batch["error"] == "unknown_review"

        carried = batch(link, "rules-batch", [block(0, [1] * 4, expected=seed["seq"])],
                        review="rules-review")
        changed = batch(link, "rules-batch",
                        [block(0, [1] * 4, expected=seed["seq"]), block(1, [2] * 4)],
                        review="rules-review", status=409)
        assert changed["error"] == "batch_reused"
        result["replay_rules"] = {"review": made, "receipt": carried,
                                  "review_reused": reused["error"],
                                  "unknown_review": bad_batch["error"],
                                  "batch_reused": changed["error"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=Path, help="将固定观察的卷复制到指定的新目录")
    args = parser.parse_args()
    result = {}
    with TemporaryDirectory(prefix="afterring-review-") as directory:
        base = Path(directory)
        zero_review(base / "zero", result)
        twice_written_elsewhere(base / "twice", result)
        withdraw_and_refill(base / "withdraw", result)
        mixed_32(base / "bulk", result)
        replay_rules(base / "rules", result)
        if args.samples:
            args.samples.mkdir(parents=True, exist_ok=False)
        pinned = fixed_view(base / "fixed", result, args.samples and args.samples / "fixed-volume")
        reopen_pinned(base / "fixed", result, pinned)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
