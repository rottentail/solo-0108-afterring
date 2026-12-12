"""按道归档已封存前缀：证据交接、重复声明、维护与重启后的同一结论。"""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from walkthrough import Link, batch, block, launch, seal, track


SPAN = 512
SEALED = 4096
TOTAL = 8192
WIDTH = 64


def fill(link, start, count, skip=()):
    """按 64 块一批写入，返回批号到修订的映射。"""
    receipts = {}
    for head in range(start, start + count, 64):
        indices = [index for index in range(head, min(start + count, head + 64))
                   if index not in skip]
        if not indices:
            continue
        items = [block(index, [index % 121 - 60] * WIDTH, expected=0) for index in indices]
        label = f"fill-{head:05d}"
        receipts[label] = batch(link, label, items)
    return receipts


def seal_prefix(link, start, target):
    sealed = start
    while sealed < target:
        step = min(sealed + SPAN, target)
        seal(link, step, expected=sealed)
        sealed = step
    return sealed


def coverage(link, start, end, ticket=None):
    """单窗最多 512 块，跨窗累加覆盖事实。"""
    total = {"present": 0, "missing": [], "archived": 0, "sealed_to": 0,
             "archived_to": 0, "continuous_to": end}
    extra = {"ticket": ticket} if ticket else {}
    first = True
    for head in range(start, end, SPAN):
        piece = link.call("coverage", track="coil-a", start=head,
                          end=min(end, head + SPAN), **extra)
        total["present"] += piece["present"]
        total["archived"] += piece["archived"]
        total["missing"].extend(piece["missing"])
        total["sealed_to"] = piece["sealed_to"]
        total["archived_to"] = piece["archived_to"]
        if first:
            total["continuous_to"] = piece["continuous_to"]
            first = False
    return total


def persisted(root):
    return sorted((path.name, path.stat().st_size) for path in root.iterdir()
                  if path.is_file() and path.name.endswith((".ars", ".arw")))


def persisted_bytes(root):
    return sum(size for _, size in persisted(root))


def start(volume):
    process = launch(volume)
    line = process.stdout.readline().strip()
    if not line.startswith("http://"):
        raise RuntimeError(process.stderr.read())
    return Link(line), process


def stop(process, force=False):
    if process.poll() is None:
        if force:
            process.kill()
        else:
            process.terminate()
    process.communicate(timeout=10)
    return process.returncode


def exercise(root, result):
    link, process = start(root)
    try:
        track(link, width=WIDTH)
        first = fill(link, 0, SEALED)
        seal_prefix(link, 0, SEALED)
        flushed = link.job("flush")
        result["before_interruption"] = {
            "blocks": SEALED, "receipts": len(first), "covered": flushed["result"]["covered"],
            "segment_bytes": persisted_bytes(root),
        }
    finally:
        code = stop(process, force=True)
    result["interruption"] = {"exit": code, "forced": True}

    link, process = start(root)
    try:
        recovery = link.call("status")["recovery"]
        result["interruption"]["recovered"] = {
            "head": recovery["head"], "replayed": recovery["replayed"],
            "tail_bytes": recovery["discarded_tail_bytes"],
        }
        assert coverage(link, 0, SEALED)["present"] == SEALED
        track(link, "coil-b", width=2, origin=1500, period=420)
        for head in range(0, SPAN, 64):
            batch(link, f"pulse-b-{head}",
                  [block(index, [index % 17 - 8, 4], "coil-b")
                   for index in range(head, head + 64)])
        seal(link, SPAN, name="coil-b")

        gap = set(range(SEALED + 388, SEALED + 393))
        fill(link, SEALED, TOTAL - SEALED, skip=gap)
        refused = seal(link, SEALED + SPAN, expected=SEALED, status=409)
        assert refused["error"] == "seal_gap" and refused["missing"] == [[SEALED + 388, SEALED + 393]]
        staged = link.job("flush")

        # 缺块为 0，补写时以 0 为前置修订。
        patched = batch(link, "suffix-patch",
                        [block(index, [index % 121 - 60] * WIDTH, expected=0)
                         for index in sorted(gap)])
        seal_prefix(link, SEALED, TOTAL)
        final = link.job("flush")
        result["staging"] = {
            "gap_refused": refused["missing"], "staged_covered": staged["result"]["covered"],
            "patched_blocks": patched["blocks"], "sealed_to": TOTAL,
            "segments": persisted(root),
        }

        pinned = link.call("observations", {})["ticket"]
        original = link.window(start=0, end=SPAN, ticket=pinned)
        assert original["present"] == SPAN and original["missing"] == []
        evidences = [link.call("evidence", track="coil-a", start=start_index,
                               end=start_index + SPAN, ticket=pinned)
                     for start_index in range(0, SEALED, SPAN)]
        result["evidence"] = {"count": len(evidences),
                              "bytes": sum(len(json.dumps(item)) for item in evidences)}

        # 先试被拒绝的三类声明：跨道取证、偏离当前归档界线、重复提交。
        foreign = link.call("evidence", track="coil-b", start=0, end=SPAN)
        wrong_track = link.call("archives", {"track": "coil-a", "evidence": foreign}, status=409)
        ahead = link.call("archives", {"track": "coil-a", "evidence": evidences[1]}, status=409)
        result["refusals"] = {"wrong_track": wrong_track["error"],
                              "not_at_boundary": ahead["error"], "ahead_to": ahead["archived_to"]}

        before_bytes = persisted_bytes(root)
        before_files = persisted(root)
        archives = []
        for evidence in evidences:
            archives.append(link.call("archives", {"track": "coil-a", "evidence": evidence}))
        repeat = link.call("archives", {"track": "coil-a", "evidence": evidences[-1]})
        assert repeat["replayed"] and repeat["archived_to"] == archives[-1]["archived_to"]
        archived = link.window(start=0, end=SPAN)
        suffix = coverage(link, SEALED, TOTAL)
        assert archived["archived"] == SPAN and archived["missing"] == []
        assert archived["present"] == 0 and suffix["present"] == TOTAL - SEALED
        assert archived["sealed_to"] == TOTAL and suffix["sealed_to"] == TOTAL
        # 归档后前缀不再是"缺块"，但仍保留封存承诺和旧批次回执。
        assert link.call("coverage", track="coil-a", start=0, end=SPAN)["missing"] == []
        assert link.window(start=0, end=SPAN, ticket=pinned) == original
        receipt = link.call("receipts", batch="fill-00000")
        result["archive"] = {
            "spans": len(archives), "archived_to": archives[-1]["archived_to"],
            "archived_blocks": archived["archived"], "suffix_present": suffix["present"],
            "sealed_to": archived["sealed_to"], "old_receipt_blocks": receipt["blocks"],
            "repeat": repeat, "pinned_window_unchanged": True,
            "before_bytes": before_bytes, "before_files": before_files,
        }

        link.job("flush")
        compacted = link.job("compact")
        link.call("observations", {"release": pinned})
        result["maintenance"] = {"compaction": compacted["result"],
                                 "after_files": persisted(root),
                                 "after_bytes": persisted_bytes(root)}
    finally:
        stop(process)

    link, process = start(root)
    try:
        recovery = link.call("status")["recovery"]
        after_restart = link.window(start=0, end=SPAN)
        replay = link.call("archives", {"track": "coil-a", "evidence": evidences[0]})
        replay_last = link.call("archives", {"track": "coil-a", "evidence": evidences[-1]})
        assert replay["replayed"] and replay["archived_to"] == archives[0]["archived_to"]
        assert replay_last["replayed"] and replay_last["archived_to"] == archives[-1]["archived_to"]
        assert after_restart["archived"] == SPAN and after_restart["missing"] == []
        assert link.call("receipts", batch="suffix-patch")["blocks"] == 5
        after_bytes = persisted_bytes(root)
        result["restart"] = {
            "recovery": {"head": recovery["head"], "replayed": recovery["replayed"],
                         "tail_bytes": recovery["discarded_tail_bytes"]},
            "archive_replay": replay, "last_span_replay": replay_last,
            "segment_bytes": after_bytes, "files": persisted(root),
        }
        ratio = 1 - after_bytes / before_bytes
        assert ratio >= 0.30, (before_bytes, after_bytes)
        result["result"] = {
            "total_blocks": TOTAL, "archivable_sealed_blocks": SEALED,
            "width": WIDTH, "before_bytes": before_bytes, "after_bytes": after_bytes,
            "reduction": round(ratio, 4),
            "same_handover": replay_last["archived_to"] == archives[-1]["archived_to"],
        }
    finally:
        stop(process)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", type=Path, help="保留卷目录到此新路径")
    options = parser.parse_args()
    result = {}
    started = monotonic()
    with TemporaryDirectory(prefix="afterring-archive-") as directory:
        root = Path(directory) / "volume"
        exercise(root, result)
        result["elapsed_ms"] = round((monotonic() - started) * 1000, 2)
        if options.keep:
            import shutil
            shutil.copytree(root, options.keep, ignore=shutil.ignore_patterns("volume.lock"))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
