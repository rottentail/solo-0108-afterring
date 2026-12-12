"""Durable, segment-wise handoff of a sealed track interval.

A claim record binds a track interval, its geometry, the view revision that
observed it and one digest per segment.  The record is committed to the
volatile log like any other volume fact, so the same claim can be fetched and
continued by another browser or after the process restarts.  Segment bodies
are derived on demand from the sealed blocks: those blocks never change, so a
segment already handed out keeps the same bytes while the collector keeps
writing the unsealed suffix and maintenance flushes or compacts the volume.

Receiving progress is kept in a separate row, so acknowledging a segment only
moves the resume position and never changes the claim record or an issued
segment.
"""
import math
import re
from uuid import uuid4

from .coordinates import MAX_BLOCK, block_key, number, track_name
from .coverage import present
from .encoding import canonical, digest
from .errors import RequestError
from .records import Row
from .seals import boundary
from .tracks import require


RECORD_FORMAT = "afterring-handoff/1"
SEGMENT_FORMAT = "afterring-handoff-segment/1"
MAX_SEGMENT_BLOCKS = 512
MAX_CLAIM_BLOCKS = 8192
MAX_SEGMENTS = 128
MAX_SEGMENT_BYTES = 256 * 1024

IDENTITY_KEYS = ("format", "volume", "claim", "round", "track", "geometry", "start",
                 "end", "segment_blocks", "blocks_total", "sealed_to", "seq")
RECORD_KEYS = set(IDENTITY_KEYS) | {"segments", "sha256"}
SEGMENT_KEYS = {"format", "record", "index", "start", "end", "blocks", "sha256"}
DESCRIPTOR_KEYS = {"index", "start", "end", "blocks", "sha256"}
GEOMETRY_KEYS = {"track", "origin_us", "period_us", "width"}
PROGRESS_KEYS = {"claim", "received", "contiguous"}
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")
TRACK_NAME = re.compile(r"[a-z][a-z0-9-]{0,23}")
PROGRESS_KEY = "handoff-progress/{}"
ROUND_KEY = "handoff-round"


def key(claim):
    return f"claim/{claim}"


def claim_id(value):
    if not isinstance(value, str) or not HEX32.fullmatch(value):
        raise RequestError(400, "invalid_claim", "领取记录号须为 32 位十六进制")
    return value


def record_identity(record):
    return {name: record[name] for name in IDENTITY_KEYS}


def _integer(value, name, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{name}须为 {lower} 至 {upper} 的整数")
    return value


def _hex32(value, name):
    if not isinstance(value, str) or not HEX32.fullmatch(value):
        raise ValueError(f"{name}须为 32 位十六进制")
    return value


def validate_record(record):
    """Validate one claim record without consulting a volume."""
    if not isinstance(record, dict) or set(record) != RECORD_KEYS:
        raise ValueError("领取记录字段不符")
    if record["format"] != RECORD_FORMAT:
        raise ValueError("领取记录格式不符")
    if not isinstance(record["sha256"], str) or not HEX64.fullmatch(record["sha256"]):
        raise ValueError("领取记录摘要无效")
    if digest({name: value for name, value in record.items() if name != "sha256"}) != record["sha256"]:
        raise ValueError("领取记录摘要不符")
    _hex32(record["volume"], "来源卷标")
    _hex32(record["claim"], "领取记录号")
    _integer(record["round"], "领取轮次", 1, 2**63 - 1)
    _integer(record["seq"], "领取修订", 1, 2**63 - 1)
    if not isinstance(record["track"], str) or not TRACK_NAME.fullmatch(record["track"]):
        raise ValueError("道名无效")
    geometry = record["geometry"]
    if not isinstance(geometry, dict) or set(geometry) != GEOMETRY_KEYS:
        raise ValueError("采集几何字段不符")
    if geometry["track"] != record["track"]:
        raise ValueError("采集几何与道名不符")
    _integer(geometry["origin_us"], "原点", 0, 10**12)
    _integer(geometry["period_us"], "样点间隔", 1, 10**6)
    _integer(geometry["width"], "每块样点数", 1, 64)
    start = _integer(record["start"], "起点", 0, MAX_BLOCK - 1)
    end = _integer(record["end"], "终点", start + 1, min(start + MAX_CLAIM_BLOCKS, MAX_BLOCK))
    _integer(record["sealed_to"], "封存界线", end, MAX_BLOCK)
    size = _integer(record["segment_blocks"], "每段块数", 1, MAX_SEGMENT_BLOCKS)
    total = _integer(record["blocks_total"], "区间块数", 1, MAX_CLAIM_BLOCKS)
    if total != end - start:
        raise ValueError("区间块数与起止不符")
    expected = math.ceil(total / size)
    if expected > MAX_SEGMENTS:
        raise ValueError("领取记录段数超界")
    segments = record["segments"]
    if not isinstance(segments, list) or len(segments) != expected:
        raise ValueError("领取记录段数不符")
    for expected_index, descriptor in enumerate(segments):
        if not isinstance(descriptor, dict) or set(descriptor) != DESCRIPTOR_KEYS:
            raise ValueError("段描述字段不符")
        _integer(descriptor["index"], "段号", 0, expected - 1)
        if descriptor["index"] != expected_index:
            raise ValueError("段号不连续")
        low = start + expected_index * size
        high = min(low + size, end)
        _integer(descriptor["start"], "段起点", low, low)
        _integer(descriptor["end"], "段终点", high, high)
        _integer(descriptor["blocks"], "段块数", high - low, high - low)
        if not isinstance(descriptor["sha256"], str) or not HEX64.fullmatch(descriptor["sha256"]):
            raise ValueError("段摘要无效")
    return record


def validate_progress(progress, record):
    if not isinstance(progress, dict) or set(progress) != PROGRESS_KEYS:
        raise ValueError("领取进度字段不符")
    if progress["claim"] != record["claim"]:
        raise ValueError("领取进度与记录不符")
    expected = len(record["segments"])
    received = progress["received"]
    if not isinstance(received, list) or len(received) > expected:
        raise ValueError("领取进度段号无效")
    _integer(progress["contiguous"], "续领位置", 0, expected)
    seen = set()
    for index in received:
        _integer(index, "段号", 0, expected - 1)
        if index in seen:
            raise ValueError("领取进度段号重复")
        seen.add(index)
    if sorted(seen) != received:
        raise ValueError("领取进度段号未排序")
    if progress["contiguous"] != contiguous_count(received, expected):
        raise ValueError("续领位置与已收段号不符")
    return progress


def contiguous_count(received, total):
    positions = set(received)
    index = 0
    while index < total and index in positions:
        index += 1
    return index


def validate_blocks(blocks, start, end, width, revision):
    if not isinstance(blocks, list) or len(blocks) != end - start:
        raise ValueError("段块数不足")
    for position, item in enumerate(blocks):
        if not isinstance(item, list) or len(item) != 3:
            raise ValueError("块记录字段不符")
        _integer(item[0], "块号", start + position, start + position)
        _integer(item[1], "块修订", 1, revision)
        samples = item[2]
        if not isinstance(samples, list) or len(samples) != width:
            raise ValueError("块宽不符")
        for sample in samples:
            _integer(sample, "样点", -32768, 32767)
    return blocks


def _missing(get, track, low, high):
    ranges = []
    for index in range(low, high):
        if present(get(block_key(track, index))):
            continue
        if ranges and ranges[-1][1] == index:
            ranges[-1][1] += 1
        else:
            ranges.append([index, index + 1])
    return ranges


def core(identity, index, low, high, blocks):
    return {"format": SEGMENT_FORMAT, "claim": identity, "index": index,
            "start": low, "end": high, "blocks": blocks}


def segment_digest(identity, index, low, high, blocks):
    return digest(core(identity, index, low, high, blocks))


def segment_body(record, index, low, high, blocks):
    value = segment_digest(record_identity(record), index, low, high, blocks)
    return {"format": SEGMENT_FORMAT, "record": record, "index": index, "start": low,
            "end": high, "blocks": blocks, "sha256": value}


def _existing(get, claim, name, start, end, size):
    row = get(key(claim))
    if row is None:
        return None
    record = row.value
    try:
        validate_record(record)
    except ValueError as error:
        raise RequestError(409, "claim_damaged", f"领取记录无法核对：{error}") from error
    if (record["track"], record["start"], record["end"], record["segment_blocks"]) != (
            name, start, end, size):
        raise RequestError(409, "claim_reused", "该领取记录号已用于其他区间", claim=claim)
    return record


def claim(volume, data):
    name = track_name(data.get("track"))
    start = number(data.get("start"), "起点", 0, MAX_BLOCK - 1)
    end = number(data.get("end"), "终点", start + 1, min(start + MAX_CLAIM_BLOCKS, MAX_BLOCK))
    size = number(data.get("segment_blocks", MAX_SEGMENT_BLOCKS), "每段块数", 1, MAX_SEGMENT_BLOCKS)
    if math.ceil((end - start) / size) > MAX_SEGMENTS:
        raise RequestError(400, "claim_segments", f"单份交接最多 {MAX_SEGMENTS} 段")
    requested = data.get("claim")
    fixed = None if requested is None else claim_id(requested)

    def prepare(seq, get):
        geometry = require(get, name)
        sealed = boundary(get, name)
        identity_claim = fixed or uuid4().hex
        prior = _existing(get, identity_claim, name, start, end, size)
        if prior is not None:
            progress = _progress(get, prior)
            return {}, {"record": prior, "progress": progress, "plan": plan(prior, progress),
                        "replayed": True}
        if end > sealed:
            raise RequestError(409, "handoff_unsealed", "领取终点尚未封存",
                               sealed_to=sealed, start=start, end=end)
        gaps = _missing(get, name, start, end)
        if gaps:
            raise RequestError(409, "handoff_gap", "领取区间仍有缺块", sealed_to=sealed, missing=gaps)
        counter = get(ROUND_KEY)
        round_number = (counter.value if counter is not None else 0) + 1
        identity = {
            "format": RECORD_FORMAT, "volume": volume.catalog.volume,
            "claim": identity_claim, "round": round_number, "track": name,
            "geometry": geometry, "start": start, "end": end, "segment_blocks": size,
            "blocks_total": end - start, "sealed_to": sealed, "seq": seq,
        }
        segments = []
        bodies = []
        for index, low in enumerate(range(start, end, size)):
            high = min(low + size, end)
            blocks = [[position, row.seq, row.value] for position, row in
                      ((position, get(block_key(name, position))) for position in range(low, high))]
            descriptor = {"index": index, "start": low, "end": high, "blocks": len(blocks),
                          "sha256": segment_digest(identity, index, low, high, blocks)}
            segments.append(descriptor)
            bodies.append((index, low, high, blocks))
        record = {**identity, "segments": segments}
        record["sha256"] = digest(record)
        validate_record(record)
        for index, low, high, blocks in bodies:
            if len(canonical(segment_body(record, index, low, high, blocks))) > MAX_SEGMENT_BYTES:
                raise RequestError(400, "claim_too_large",
                                   "该段下载体超过 256 KiB，请缩小领取区间或每段块数")
        progress = {"claim": identity_claim, "received": [], "contiguous": 0}
        rows = {key(identity_claim): Row(seq, record),
                PROGRESS_KEY.format(identity_claim): Row(seq, progress),
                ROUND_KEY: Row(seq, round_number)}
        return rows, {"record": record, "progress": progress, "plan": plan(record, progress),
                      "replayed": False}

    return volume.commit(prepare)


def _progress(get, record):
    row = get(PROGRESS_KEY.format(record["claim"]))
    if row is None:
        return {"claim": record["claim"], "received": [], "contiguous": 0}
    try:
        return validate_progress(row.value, record)
    except ValueError as error:
        raise RequestError(409, "claim_damaged", f"领取进度无法核对：{error}") from error


def find(view, value):
    claim = claim_id(value)
    row = view.row(key(claim))
    if row is None:
        raise RequestError(404, "unknown_handoff", "领取记录不存在", claim=claim)
    record = row.value
    try:
        validate_record(record)
        progress = _progress(view.row, record)
    except ValueError as error:
        raise RequestError(409, "claim_damaged", f"领取记录无法核对：{error}") from error
    return record, progress


def plan(record, progress):
    total = len(record["segments"])
    received = progress["received"]
    missing = [index for index in range(total) if index not in set(received)]
    return {"claim": record["claim"], "round": record["round"], "track": record["track"],
            "start": record["start"], "end": record["end"],
            "segment_blocks": record["segment_blocks"], "segments_total": total,
            "received": list(received), "received_contiguous": progress["contiguous"],
            "resume_from": missing[0] if missing else None, "missing": missing,
            "complete": not missing, "sha256": record["sha256"]}


def acknowledge(volume, data):
    value = claim_id(data.get("claim"))
    received = data.get("received")

    def prepare(seq, get):
        record, progress = find(_Getter(get), value)
        total = len(record["segments"])
        if not isinstance(received, list) or len(received) > total:
            raise RequestError(400, "invalid_received", "已收段号须为不重复的段号数组")
        positions = set(progress["received"])
        for index in received:
            number(index, "段号", 0, total - 1)
            positions.add(index)
        ordered = sorted(positions)
        updated = {"claim": value, "received": ordered,
                   "contiguous": contiguous_count(ordered, total)}
        changed = ordered != progress["received"]
        rows = {PROGRESS_KEY.format(value): Row(seq, updated)} if changed else {}
        return rows, {**plan(record, progress), "progress": updated,
                      "replayed": not changed, "plan": plan(record, updated)}

    return volume.commit(prepare)


def summaries(view, name=None):
    if name is not None:
        name = track_name(name)
    claims = []
    for candidate in view.keys("claim/"):
        record = view.row(candidate).value
        if not isinstance(record, dict) or record.get("format") != RECORD_FORMAT:
            continue
        if name is not None and record.get("track") != name:
            continue
        try:
            validate_record(record)
            progress = _progress(view.row, record)
        except (ValueError, RequestError):
            continue
        claims.append({**plan(record, progress), "seq": record["seq"],
                       "sealed_to": record["sealed_to"]})
    return sorted(claims, key=lambda entry: entry["round"])


def read_segment(view, value, index):
    record, _ = find(view, value)
    position = number(index, "段号", 0, len(record["segments"]) - 1)
    descriptor = record["segments"][position]
    low, high = descriptor["start"], descriptor["end"]
    name = record["track"]
    rows = [view.row(block_key(name, position)) for position in range(low, high)]
    if any(not present(row) for row in rows):
        raise RequestError(409, "handoff_changed", "封存段已不完整", index=position)
    blocks = [[block, row.seq, row.value] for block, row in zip(range(low, high), rows)]
    if segment_digest(record_identity(record), position, low, high, blocks) != descriptor["sha256"]:
        raise RequestError(409, "handoff_changed", "封存段内容与领取记录不符", index=position)
    body = segment_body(record, position, low, high, blocks)
    if len(canonical(body)) > MAX_SEGMENT_BYTES:
        raise RequestError(409, "segment_too_large", "该段下载体超过 256 KiB", index=position)
    return body


class _Getter:
    """Expose a raw get callable as the read-only view used by find()."""

    def __init__(self, get):
        self.row = get
