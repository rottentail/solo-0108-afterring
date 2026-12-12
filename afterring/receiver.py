"""Receiver-side inspection of a segmented sealed-interval handoff.

The verifier reads only local documents: segment files downloaded from one or
more review browsers and optionally a saved claim record.  It never contacts
the source volume.  It answers three questions:

* do all segments belong to one claim record, by identity and record digest?
* are the segments complete and in order, and which indices are missing?
* did a segment from the same track and interval but another claim round slip
  into the folder?

Run as ``python3 -m afterring.receiver DIR``.  Exit status 0 means the handoff
is complete and consistent; 2 means it is not and the report says why.
"""
import argparse
import json
from pathlib import Path
import sys
from time import monotonic

from .encoding import decode
from .handoffs import (RECORD_FORMAT, SEGMENT_FORMAT, SEGMENT_KEYS, record_identity,
                       segment_digest, validate_blocks, validate_record)


MAX_BYTES = 512 * 1024
PLAN_KEYS = {"claim", "round", "track", "start", "end", "segments_total", "missing"}

def _load(path):
    blob = path.read_bytes()
    if len(blob) > MAX_BYTES:
        raise ValueError("文件超过 512 KiB")
    return decode(blob)


def _classify(value):
    if not isinstance(value, dict):
        return "ignore", None
    if value.get("format") == SEGMENT_FORMAT:
        return "segment", value
    if value.get("format") == RECORD_FORMAT:
        return "record", value
    if isinstance(value.get("record"), dict) and value["record"].get("format") == RECORD_FORMAT:
        return "record", value["record"]
    if PLAN_KEYS & set(value) and "segments_total" in value:
        return "plan", value
    return "ignore", None


def _check_segment(body):
    if set(body) != SEGMENT_KEYS:
        raise ValueError("段文件字段不符")
    record = body["record"]
    validate_record(record)
    index = body["index"]
    if type(index) is not int or not 0 <= index < len(record["segments"]):
        raise ValueError("段号超界")
    descriptor = record["segments"][index]
    start = record["start"] + index * record["segment_blocks"]
    end = min(start + record["segment_blocks"], record["end"])
    if body["start"] != start or body["end"] != end:
        raise ValueError("段起止与领取记录不符")
    blocks = body["blocks"]
    try:
        validate_blocks(blocks, start, end, record["geometry"]["width"], record["seq"])
    except ValueError as error:
        raise ValueError(f"块内容不符：{error}") from error
    if segment_digest(record_identity(record), index, start, end, blocks) != body["sha256"]:
        raise ValueError("段摘要不符")
    if descriptor["sha256"] != body["sha256"] or descriptor["blocks"] != len(blocks):
        raise ValueError("段摘要或块数与领取记录描述不符")
    return body


def _pick_primary(groups, expected_claim, expected_round):
    if expected_claim is not None:
        matches = [hash for hash, bodies in groups.items()
                   if bodies[0]["record"]["claim"] == expected_claim]
        if not matches:
            raise ValueError("预期领取记录没有段文件")
        if expected_round is not None:
            matches = [hash for hash in matches if groups[hash][0]["record"]["round"] == expected_round]
            if not matches:
                raise ValueError("预期领取记录的轮次不符")
        return matches[0]
    if expected_round is not None:
        candidates = [hash for hash, bodies in groups.items()
                      if bodies[0]["record"]["round"] == expected_round]
        if not candidates:
            raise ValueError("没有该轮次的领取记录")
    else:
        candidates = list(groups)
    return max(candidates, key=lambda hash: (len(groups[hash]), -groups[hash][0]["record"]["round"]))


def inspect_documents(documents, expected_claim=None, expected_round=None):
    """Inspect (name, decoded value) documents.  Returns a report dictionary."""
    started = monotonic()
    problems = []
    unreadable = []
    ignored = []
    records = {}
    groups = {}

    for name, value in documents:
        kind, body = _classify(value)
        if kind == "ignore":
            ignored.append(name)
            continue
        if kind == "plan":
            continue
        try:
            if kind == "record":
                records.setdefault(validate_record(body)["claim"], body)
            else:
                checked = _check_segment(body)
                hash = checked["record"]["sha256"]
                groups.setdefault(hash, []).append(checked)
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            unreadable.append(f"{name}：{error}")

    if not groups:
        raise ValueError("没有可核对的段文件")

    chosen_hash = _pick_primary(groups, expected_claim, expected_round)
    chosen = records.get(groups[chosen_hash][0]["record"]["claim"]) or groups[chosen_hash][0]["record"]
    if chosen["sha256"] != chosen_hash:
        raise ValueError("提供的领取记录与段文件不是同一轮领取")
    if expected_round is not None and chosen["round"] != expected_round:
        raise ValueError("预期领取记录的轮次不符")

    primary = groups[chosen_hash]
    replacements = []
    foreign = []
    for hash, bodies in groups.items():
        if hash == chosen_hash:
            continue
        record = bodies[0]["record"]
        entry = {"claim": record["claim"], "round": record["round"], "track": record["track"],
                 "start": record["start"], "end": record["end"],
                 "record_sha256": record["sha256"],
                 "indices": sorted(body["index"] for body in bodies)}
        if (record["track"], record["start"], record["end"]) == (
                chosen["track"], chosen["start"], chosen["end"]):
            replacements.append(entry)
        else:
            foreign.append(entry)

    total = len(chosen["segments"])
    positions = {}
    duplicates = []
    for body in primary:
        index = body["index"]
        if index in positions:
            if positions[index]["sha256"] != body["sha256"]:
                duplicates.append(index)
            continue
        positions[index] = body
    missing = [index for index in range(total) if index not in positions]

    if duplicates:
        problems.append(f"段号重复且内容不同：{sorted(set(duplicates))}")
    if missing:
        problems.append(f"缺少段：{missing}")
    if replacements:
        problems.append("发现同一道同区间但另一轮领取的替换段")
    if unreadable:
        problems.append("存在无法核对的段文件")
    complete = not missing and not duplicates and total > 0

    return {
        "ok": complete and not problems,
        "claim": chosen["claim"], "round": chosen["round"], "track": chosen["track"],
        "geometry": chosen["geometry"], "start": chosen["start"], "end": chosen["end"],
        "segment_blocks": chosen["segment_blocks"], "segments_total": total,
        "received": sorted(positions), "missing": missing, "complete": complete,
        "record_sha256": chosen["sha256"], "replacements": replacements, "foreign": foreign,
        "problems": problems, "unreadable": unreadable, "ignored": ignored,
        "blocks": sum(len(body["blocks"]) for body in primary),
        "elapsed_ms": round((monotonic() - started) * 1000, 1),
    }


def read_directory(directory, record_path=None):
    documents = []
    for path in sorted(Path(directory).iterdir()):
        if not path.is_file() or path.suffix != ".json":
            continue
        if record_path is not None and path.resolve() == Path(record_path).resolve():
            continue
        try:
            documents.append((path.name, _load(path)))
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
            documents.append((path.name, ValueError(str(error))))
    if record_path is not None:
        documents.append((Path(record_path).name, _load(record_path)))
    return documents


def verify(directory, expected_claim=None, expected_round=None, record_path=None):
    documents = read_directory(directory, record_path)
    try:
        return inspect_documents(documents, expected_claim, expected_round)
    except ValueError as error:
        return {"ok": False, "claim": expected_claim, "round": expected_round,
                "complete": False, "missing": [], "replacements": [], "foreign": [],
                "received": [], "segments_total": 0, "problems": [f"无法核对：{error}"],
                "unreadable": [], "ignored": []}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", type=Path, help="接收方存放段文件的目录")
    parser.add_argument("--claim", help="预期领取记录号")
    parser.add_argument("--round", type=int, help="预期领取轮次")
    parser.add_argument("--record", type=Path, help="单独保存的领取记录文件")
    parser.add_argument("--output", type=Path, help="把核对结果写入指定 JSON 文件")
    args = parser.parse_args(argv)
    try:
        report = verify(args.directory, args.claim, args.round, args.record)
    except (OSError, ValueError) as error:
        print(f"交接核对失败：{error}", file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
