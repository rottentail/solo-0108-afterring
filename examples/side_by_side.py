"""并排复核（GET review）端到端验证与本机 p90 测量。

用不同原点、块宽和采样间隔造一组交错覆盖的采集道，以并发跨道批次补块，
在刷段/压实前后核对固定观察票窗口，并测量 128 块 × 64 点负载下 30 次调用的 p90。
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from statistics import quantiles
from tempfile import TemporaryDirectory
from time import monotonic
from pathlib import Path

from walkthrough import batch, block, running, track

GEOMETRIES = [
    {"track": "lane-a", "origin_us": 1000, "period_us": 250, "width": 8},
    {"track": "lane-b", "origin_us": 1500, "period_us": 420, "width": 2},
    {"track": "lane-c", "origin_us": 3200, "period_us": 125, "width": 16},
    {"track": "lane-d", "origin_us": 0, "period_us": 600, "width": 4},
]
# 每道缺块安排，覆盖起录前空白、内部断线、撤回与有值零样点。
SKIP = {"lane-a": {1, 5}, "lane-b": {2}, "lane-c": {0, 3, 7}, "lane-d": {4}}


def register(link, geometries):
    for geometry in geometries:
        track(link, name=geometry["track"], width=geometry["width"],
              origin=geometry["origin_us"], period=geometry["period_us"])


def submit_blocks(link, label, items):
    outcome = batch(link, label, items)
    # 并发补块可能撞上其他提交的修订，冲突后按实际修订重投同一批内容。
    if outcome.get("error") == "block_changed":
        for item in items:
            item["expected"] = outcome["actual"]
        outcome = batch(link, label, items)
    return outcome


def fill_lane(link, geometry, count, skip=()):
    name = geometry["track"]
    width = geometry["width"]
    outcomes = []
    for head in range(0, count, 64):
        items = []
        for index in range(head, min(count, head + 64)):
            if index in skip:
                continue
            values = [((index * 7 + offset * 3) % 201) - 100 for offset in range(width)]
            if index % 3 == 0:
                values[width // 2] = 0  # 有值的零样点，必须与缺块区分
            items.append(block(index, values, name))
        if items:
            outcomes.append(submit_blocks(link, f"{name}-fill-{head}", items))
    return outcomes


def block_time(geometry, index):
    span = geometry["period_us"] * geometry["width"]
    return geometry["origin_us"] + index * span, geometry["origin_us"] + (index + 1) * span


def expected_present(geometry, count):
    merged = []
    for index in range(count):
        if index in SKIP[geometry["track"]]:
            continue
        left, right = block_time(geometry, index)
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return merged


def review(link, names, start_us, end_us, **params):
    return link.call("review", tracks=",".join(names), start_us=start_us, end_us=end_us, **params)


def correctness(root, result):
    with running(root) as (link, _):
        register(link, GEOMETRIES)
        count = 12
        # 并发跨道补块：四个线程分别负责一道，批次在服务端串行落 WAL。
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(lambda geometry: fill_lane(
                link, geometry, count, SKIP[geometry["track"]]), GEOMETRIES))
        assert all(all("seq" in item for item in group) for group in receipts)

        start_us, end_us = 0, 9000
        data = review(link, [g["track"] for g in GEOMETRIES], start_us, end_us)
        # 一次查看只用同一修订。
        assert data["seq"] == link.call("status")["head"]
        by_name = {trace["track"]: trace for trace in data["traces"]}
        for geometry in GEOMETRIES:
            trace = by_name[geometry["track"]]
            assert trace["geometry"] == geometry
            # 块区间：端点落在块中间时也纳入相交块。
            first, last = trace["blocks"]
            assert block_time(geometry, first)[1] > start_us
            assert block_time(geometry, last - 1)[0] < end_us
            # 缺块断线与有值零样点各自可辨（微秒窗口只覆盖相交块）。
            expected_missing = sorted(index for index in SKIP[geometry["track"]] if first <= index < last)
            assert [a for a, b in trace["missing"] if b == a + 1] == expected_missing
            window_data = link.call("window", track=geometry["track"], start=0, end=count)
            assert [[a, b] for a, b in window_data["missing"]] == [
                [index, index + 1] for index in sorted(SKIP[geometry["track"]])]
            zero_in_window = sum(
                1 for item in window_data["blocks"]
                for offset, value in enumerate(item["samples"])
                if value == 0 and start_us <= block_time(geometry, item["index"])[0]
                + offset * geometry["period_us"] < end_us)
            assert trace["zero_samples"] == zero_in_window
            # 修订去重且有序。
            assert trace["revisions"] == sorted(set(trace["revisions"]))
            # 起录前空白半开区间。
            assert trace["blank"] == [start_us, min(end_us, geometry["origin_us"])]

        # 共同有数据时间段：独立复算交集并与接口结果对照。
        common = [[start_us, end_us]]
        for geometry in GEOMETRIES:
            common = [[max(a, window[0]), min(b, window[1])] for window in common
                      for a, b in expected_present(geometry, count)
                      if b > window[0] and a < window[1]]
        assert data["common"] == common

        # 半开区间：端点恰好对齐块边界只取该侧，落在块中间同样可复核。
        aligned = review(link, ["lane-a"], 1000, 3000)
        assert aligned["traces"][0]["blocks"] == [0, 1]
        inside = review(link, ["lane-a"], 1100, 3100)
        assert inside["traces"][0]["blocks"] == [0, 2]
        points = inside["traces"][0]["points"]
        assert all(1100 <= point[0] < 3100 for point in points)
        # 块 1 是缺块，块 0 仅保留落在区间内的样点。
        assert [point[0] for point in points] == [1250, 1500, 1750, 2000, 2250, 2500, 2750]

        # 撤回一块：现行缺块增加，固定观察票保持原样。
        ticket = link.call("observations", {})["ticket"]
        pinned = review(link, ["lane-a"], start_us, end_us, ticket=ticket)
        target_seq = link.call("window", track="lane-a", start=0, end=1)["blocks"][0]["seq"]
        batch(link, "withdraw-lane-a-0", [block(0, None, "lane-a", expected=target_seq)])
        live = review(link, ["lane-a"], start_us, end_us)
        assert [0, 1] in live["traces"][0]["missing"]
        assert review(link, ["lane-a"], start_us, end_us, ticket=ticket) == pinned
        # 同一查看固定到同一修订，expected_seq 不符时拒绝。
        assert link.call("review", status=409, tracks="lane-a", start_us=start_us, end_us=end_us,
                         ticket=ticket, expected_seq=live["seq"])["error"] == "view_changed"

        # 刷段与压实期间，固定观察票下的窗口保持原样。
        flush = link.job("flush")
        assert flush["state"] == "done"
        assert review(link, ["lane-a"], start_us, end_us, ticket=ticket) == pinned
        compact = link.wait_job(link.call("jobs", {"kind": "compact"})["job"])
        assert compact["state"] == "done"
        assert review(link, ["lane-a"], start_us, end_us, ticket=ticket) == pinned
        result["correctness"] = {
            "tracks": len(GEOMETRIES), "common": data["common"],
            "pinned_seq": pinned["seq"], "live_seq": live["seq"],
            "flush_covered": flush["result"]["covered"],
            "compact_inputs": compact["result"]["inputs"],
        }


def performance(root, result):
    # 每道 128 块、每块 64 点的受控容量，间隔/原点仍然交错。
    geometries = [
        {"track": "perf-a", "origin_us": 0, "period_us": 100, "width": 64},
        {"track": "perf-b", "origin_us": 500, "period_us": 125, "width": 64},
        {"track": "perf-c", "origin_us": 900, "period_us": 200, "width": 64},
        {"track": "perf-d", "origin_us": 2000, "period_us": 250, "width": 64},
    ]
    with running(root) as (link, _):
        register(link, geometries)

        def fill(geometry, count):
            return fill_lane(link, geometry, count)

        # 先各填 64 块并刷段，再并发补后 64 块，读取同时穿过不可变段与内存层。
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda geometry: fill(geometry, 64), geometries))
        flush = link.job("flush")
        assert flush["state"] == "done"
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda geometry: fill_lane(link, geometry, 128), geometries))

        # 终点取各道第 128 块结束时刻的最小值，保证每道至多涉及 128 块。
        end_us = min(g["origin_us"] + 128 * g["period_us"] * 64 for g in geometries)
        names = [g["track"] for g in geometries]
        review(link, names, 0, end_us)
        timings = []
        for _ in range(30):
            mark = monotonic()
            data = review(link, names, 0, end_us)
            timings.append((monotonic() - mark) * 1000)
            assert len(data["traces"]) == 4
            assert all(trace["blocks"][1] - trace["blocks"][0] <= 128 for trace in data["traces"])
        p90 = round(quantiles(timings, n=30, method="inclusive")[-1], 3)
        result["performance"] = {"calls": 30, "blocks_per_track": 128, "points_per_block": 64,
                                 "p90_ms": p90, "max_ms": round(max(timings), 3),
                                 "within_budget": p90 <= 150}
        assert p90 <= 150, timings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="可选：复用指定卷目录（默认使用临时目录）")
    options = parser.parse_args()
    result = {}
    if options.root:
        options.root.mkdir(parents=True, exist_ok=True)
        correctness(options.root / "correctness", result)
        performance(options.root / "performance", result)
    else:
        with TemporaryDirectory(prefix="afterring-review-") as directory:
            base = Path(directory)
            correctness(base / "correctness", result)
            performance(base / "performance", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
