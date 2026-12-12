from .coordinates import block_key, track_name
from .coverage import present
from .errors import RequestError
from .tracks import require

MAX_TRACES = 4
REVIEW_BLOCK_LIMIT = 512
TIME_LIMIT = 2**63 - 1


def time_number(value, name):
    if type(value) is not int or not 0 <= value <= TIME_LIMIT:
        raise RequestError(400, "invalid_number", f"{name}需为 0 至 {TIME_LIMIT} 的整数微秒")
    return value


def select_tracks(value):
    if not isinstance(value, str) or not value:
        raise RequestError(400, "invalid_tracks", "请选择 1 至 4 个采集道")
    names = []
    for part in value.split(","):
        name = track_name(part)
        if name in names:
            raise RequestError(400, "duplicate_track", "并排复核不能重复选择同一采集道", track=name)
        names.append(name)
    if not 1 <= len(names) <= MAX_TRACES:
        raise RequestError(400, "track_limit", "并排复核最多选择 4 个采集道")
    return names


def block_span(geometry):
    return geometry["period_us"] * geometry["width"]


def ceil_div(a, b):
    return -((-a) // b)


def intersect_blocks(geometry, start_us, end_us):
    """块号区间，使块时间 [block*span+origin, next*span+origin) 与 [start_us, end_us) 相交。"""
    origin = geometry["origin_us"]
    span = block_span(geometry)
    first = max(0, (start_us - origin) // span)
    last = max(0, ceil_div(end_us - origin, span))
    return first, last


def merge_present(intervals):
    merged = []
    for left, right in sorted(intervals):
        if merged and left <= merged[-1][1]:
            if right > merged[-1][1]:
                merged[-1][1] = right
        else:
            merged.append([left, right])
    return merged


def intersect_all(interval_sets, start_us, end_us):
    common = [[start_us, end_us]]
    for intervals in interval_sets:
        advanced = []
        for window in common:
            for left, right in intervals:
                if right <= window[0]:
                    continue
                if left >= window[1]:
                    break
                advanced.append([max(window[0], left), min(window[1], right)])
        common = advanced
        if not common:
            break
    return common


def trace(view, name, start_us, end_us):
    geometry = require(view.row, name)
    origin = geometry["origin_us"]
    period = geometry["period_us"]
    span = block_span(geometry)
    first, last = intersect_blocks(geometry, start_us, end_us)
    if last - first > REVIEW_BLOCK_LIMIT:
        raise RequestError(400, "window_limit", "单道在该微秒区间内涉及超过 512 块，请缩小区间")

    present_ranges = []
    missing_ranges = []
    points = []
    revisions = set()
    zero_samples = 0
    for index in range(first, last):
        row = view.row(block_key(name, index))
        if not present(row):
            missing_ranges.append([index, index + 1])
            continue
        block_left = origin + index * span
        present_ranges.append([block_left, block_left + span])
        revisions.add(row.seq)
        for offset, value in enumerate(row.value):
            sample_time = block_left + offset * period
            if start_us <= sample_time < end_us:
                points.append([sample_time, value, row.seq, index])
                if value == 0:
                    zero_samples += 1

    covered = merge_present(present_ranges)
    blank = [start_us, min(end_us, origin)] if origin > start_us else [start_us, start_us]
    return {
        "track": name,
        "geometry": geometry,
        "blocks": [first, last],
        "blank": blank,
        "missing": missing_ranges,
        "points": points,
        "revisions": sorted(revisions),
        "zero_samples": zero_samples,
        "covered": covered,
    }


def read(view, tracks, start_us, end_us):
    names = select_tracks(tracks)
    start_us = time_number(start_us, "起点")
    end_us = time_number(end_us, "终点")
    if end_us <= start_us:
        raise RequestError(400, "invalid_range", "微秒区间须为非空半开区间，终点需大于起点")
    details = [trace(view, name, start_us, end_us) for name in names]
    common = intersect_all([item["covered"] for item in details], start_us, end_us)
    for item in details:
        del item["covered"]
    return {
        "volume": view.volume,
        "seq": view.seq,
        "start_us": start_us,
        "end_us": end_us,
        "traces": details,
        "common": common,
    }
