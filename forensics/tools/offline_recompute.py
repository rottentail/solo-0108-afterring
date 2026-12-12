#!/usr/bin/env python3
"""外审离线复算入口（接手人可直接运行，无需启动采集服务、无第三方依赖）。

用法：
    python3 -I forensics/tools/offline_recompute.py [取证包目录] [--json 输出文件]
    python3 -I forensics/tools/offline_recompute.py forensics --json forensics/recompute/result.json

做四件事：
  1. 逐原件独立复算 afterring-evidence/1 的 sha256 与覆盖声明（与服务端 verify 同规则）。
  2. 按审计单（package-manifest.json 的 audit_order）裁决每个块区间能否被外审引用：
       可引用 = 来自指定卷、几何与审计单一致、自身复算通过、且不与指定修订事实冲突。
  3. 对引用不到的区间区分两类原因：
       missing_content  指定修订明确缺块（撤回/封存线后的真实缺口，有原件明示）
       missing_source   指定修订缺证（无同一观察的可信出处，现有原件不可采信）
  4. 包内文件被交换/删除/篡改时，按发生的事实缩小可引用范围并点名对应原件；
     本工具只读取证据，绝不把取证包当作新的采集卷写入或登记。

退出码：0 复算流程完成（无论是否存在缺口）；2 取证包清单本身不可用。
"""
import argparse
import copy
import hashlib
import json
import sys
from pathlib import Path

FORMAT = "afterring-evidence/1"


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False).encode("ascii")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def recompute_envelope(envelope):
    """复刻服务端 afterring.verify 的独立复算，返回 (ok, detail)。"""
    try:
        data = envelope["window"]
        if envelope["format"] != FORMAT or envelope["sha256"] != digest(data):
            return False, "证据格式或摘要不符"
        start, end = data["start"], data["end"]
        geometry = data["geometry"]
        width = geometry["width"]
        seq = data["seq"]
        sealed = data["sealed_to"]
        if not (isinstance(data["volume"], str) and len(data["volume"]) == 32):
            return False, "来源卷标无效"
        positions = set()
        for item in data["blocks"]:
            index = item["index"]
            if not (start <= index <= end - 1):
                return False, "块号越窗"
            if len(item["samples"]) != width or index in positions:
                return False, "块宽或块号不符"
            positions.add(index)
        missing = []
        for index in range(start, end):
            if index not in positions:
                if index < sealed:
                    return False, "封存范围内缺块"
                if missing and missing[-1][1] == index:
                    missing[-1][1] += 1
                else:
                    missing.append([index, index + 1])
        if (data["present"] != len(positions) or data["missing"] != missing
                or data["continuous_to"] != (missing[0][0] if missing else end)):
            return False, "覆盖声明和块内容不符"
        return True, {"present": len(positions), "missing": missing,
                      "volume": data["volume"], "seq": seq,
                      "geometry": geometry, "sealed_to": sealed}
    except (KeyError, TypeError, ValueError) as error:
        return False, f"证据结构无效：{error}"


def merge_ranges(ranges):
    merged = []
    for start, end in sorted(ranges):
        if merged and merged[-1][1] == start:
            merged[-1][1] = end
        elif not merged or start > merged[-1][1]:
            merged.append([start, end])
    return merged


def intersect_ranges(a, b):
    lo = max(a[0], b[0])
    hi = min(a[1], b[1])
    return [lo, hi] if lo < hi else None


def subtract_ranges(window, removals):
    """从半开区间 window 中减去若干半开区间。"""
    result = []
    cursor = window[0]
    for start, end in sorted(removals):
        if start > cursor:
            result.append([cursor, min(start, window[1])])
        cursor = max(cursor, end)
        if cursor >= window[1]:
            break
    if cursor < window[1]:
        result.append([cursor, window[1]])
    return result


def time_ranges(ranges, geometry):
    """块区间换算为样点时间区间（微秒），半开。"""
    origin, period, width = geometry["origin_us"], geometry["period_us"], geometry["width"]
    return [[origin + start * width * period, origin + end * width * period]
            for start, end in ranges]


def load_manifest(pkg):
    manifest_path = pkg / "package-manifest.json"
    if not manifest_path.is_file():
        return None, f"缺少取证清单：{manifest_path}"
    try:
        return json.loads(manifest_path.read_text()), None
    except (OSError, json.JSONDecodeError) as error:
        return None, f"取证清单无法读取：{error}"


def audit(pkg):
    manifest, error = load_manifest(pkg)
    if error:
        return {"status": "manifest_unavailable", "error": error}, 2

    order = manifest["audit_order"]
    geometry = order["geometry"]
    handoff_seq = order["handoff_seq"]
    target_volume = order["volume"]
    segments = order["segments"]

    report = {
        "status": "ok",
        "audit_order": {"volume": target_volume, "track": order["track"],
                        "geometry": geometry, "window": order["window"],
                        "handoff_seq": handoff_seq},
        "evidence_files": [],
        "integrity_events": [],
        "citable": [],
        "gaps": [],
        "segment_findings": [],
    }

    # ---- 第一步：包完整性 + 逐原件复算 ----
    candidates = []          # 通过复算且同卷同几何的候选原件
    handoff_missing = []     # 指定修订明确缺块（来自指定卷、指定修订的原件）
    for entry in manifest["files"]:
        rel = entry["file"]
        path = pkg / rel
        registered_file_hash = entry.get("file_sha256", entry["sha256"])
        item = {"file": rel, "role": entry["role"], "sha256_registered": entry["sha256"],
                "file_sha256_registered": registered_file_hash}
        if not path.is_file():
            item.update({"present": False, "recompute": None,
                         "admissible": False,
                         "reason": "文件缺失：该原件已从包内删除"})
            report["integrity_events"].append(
                {"kind": "file_missing", "file": rel,
                 "effect": "该原件承载的区间不得引用，按事实缩小范围"})
            report["evidence_files"].append(item)
            continue
        raw = path.read_bytes()
        actual_sha = hashlib.sha256(raw).hexdigest()
        if actual_sha != registered_file_hash:
            item.update({"present": True, "recompute": None, "admissible": False,
                         "reason": "登记摘要不符：文件被交换或篡改",
                         "sha256_actual": actual_sha})
            report["integrity_events"].append(
                {"kind": "digest_mismatch", "file": rel,
                 "registered": registered_file_hash, "actual": actual_sha,
                 "effect": "该原件不得引用，按事实缩小范围并点名此原件"})
            report["evidence_files"].append(item)
            continue
        try:
            envelope = json.loads(raw)
        except json.JSONDecodeError as decode_error:
            item.update({"present": True, "recompute": None, "admissible": False,
                         "reason": f"JSON 无法解析：{decode_error}"})
            report["integrity_events"].append(
                {"kind": "undecodable", "file": rel, "effect": "该原件不得引用"})
            report["evidence_files"].append(item)
            continue

        ok, detail = recompute_envelope(copy.deepcopy(envelope))
        item["recompute"] = {"ok": ok, "detail": detail}
        if not ok:
            item.update({"admissible": False, "reason": f"自身复算未通过：{detail}"})
            report["integrity_events"].append(
                {"kind": "recompute_failed", "file": rel, "detail": detail,
                 "effect": "该原件不得引用"})
            report["evidence_files"].append(item)
            continue

        data = envelope["window"]
        same_volume = data["volume"] == target_volume
        same_geometry = data["geometry"] == {**geometry, "track": order["track"]}
        reasons = []
        if not same_volume:
            reasons.append(f"来源卷 {data['volume']} 不是审计单指定卷 {target_volume}")
        if not same_geometry:
            reasons.append(f"采样几何 {data['geometry']} 与审计单 { {**geometry, 'track': order['track']} } 不符")
        admissible_now = same_volume and same_geometry
        item["admissible"] = admissible_now
        item["reason"] = "；".join(reasons) if reasons else "复算通过且来源可信"
        item["seq"] = data["seq"]
        report["evidence_files"].append(item)

        if not admissible_now:
            report["integrity_events"].append(
                {"kind": "source_not_trusted", "file": rel,
                 "detail": item["reason"],
                 "effect": "原件自身有效，但不是同一观察的可信出处，其覆盖区间记为缺证"})
            continue

        candidates.append({"file": rel, "seq": data["seq"],
                           "window": [data["start"], data["end"]],
                           "missing": detail["missing"], "sealed_to": detail["sealed_to"],
                           "present_blocks": [b["index"] for b in data["blocks"]]})
        # 指定卷、指定修订原件声明的缺块即该修订的明确事实
        if data["seq"] == handoff_seq:
            handoff_missing.extend(detail["missing"])

    # ---- 第一步半：剔除与指定修订事实冲突的旧修订原件（撤回后仍宣称在场） ----
    handoff_gap_set = {index for start, end in handoff_missing for index in range(start, end)}
    admissible = []
    for item in candidates:
        stale = [index for index in item["present_blocks"]
                 if index in handoff_gap_set and item["seq"] < handoff_seq]
        if stale:
            entry = next(e for e in report["evidence_files"] if e["file"] == item["file"])
            entry["admissible"] = False
            entry["reason"] = (f"旧修订 seq={item['seq']} 早于指定修订 seq={handoff_seq}，"
                               f"仍把已撤回缺块 {merge_ranges([[i, i + 1] for i in stale])} 宣称为在场；"
                               "属被取代的冲突观察，不得引用")
            report["integrity_events"].append(
                {"kind": "superseded_revision", "file": item["file"],
                 "detail": entry["reason"],
                 "effect": "该原件的冲突区间不得引用，按指定修订事实缩小范围"})
            continue
        admissible.append(item)

    # ---- 第二步：逐段裁决 ----
    citable_ranges = []
    for name, seg in segments.items():
        finding = {"segment": name, "block_range": seg,
                   "time_range_us": time_ranges([seg], geometry)[0]}
        if name == "seg2":
            # 指定修订明确缺块：撤回事实由同卷指定修订原件的 missing 声明支撑
            declared = any(intersect_ranges(seg, gap) for gap in handoff_missing)
            supporting = [item["file"] for item in admissible
                          if any(intersect_ranges(seg, gap) for gap in item["missing"])]
            finding.update({
                "status": "missing_content",
                "citable": False,
                "basis": "指定交班观察修订明确缺块（撤回留下删除标记，读取归入缺块）"
                         if declared else "指定修订未提供该段在场证据",
                "evidence": supporting})
            report["gaps"].append({"segment": name, "ranges": [seg],
                                   "kind": "missing_content",
                                   "time_range_us": time_ranges([seg], geometry),
                                   "reason": finding["basis"],
                                   "evidence": supporting})
            continue

        # seg1 / seg3：只接受同卷、同几何、复算通过的原件所覆盖的块
        covered_here = []
        sources = []
        for item in admissible:
            overlap = intersect_ranges(seg, item["window"])
            if not overlap:
                continue
            present_part = subtract_ranges(overlap, item["missing"])
            for part in present_part:
                covered_here.append(part)
            if present_part:
                sources.append(item["file"])
        covered_here = merge_ranges(covered_here)
        uncovered = subtract_ranges(seg, covered_here)
        if not uncovered:
            finding.update({"status": "citable", "citable": True,
                            "citable_range": seg, "evidence": sorted(set(sources))})
            citable_ranges.append(seg)
        else:
            # 区分：段内是否有任何同卷可信原件（有则为缺正文，否则为缺可信出处）
            same_volume_any = any(intersect_ranges(seg, item["window"]) for item in admissible)
            kind = "missing_content" if same_volume_any else "missing_source"
            finding.update({
                "status": kind, "citable": False,
                "citable_range_parts": covered_here,
                "uncovered": uncovered,
                "basis": ("同卷原件存在但该范围无样点正文（缺正文）" if same_volume_any
                          else "无同一观察的可信出处：现有原件来自异卷/异原点或已失效（缺证）"),
                "evidence": sorted(set(sources))})
            report["gaps"].append({"segment": name, "ranges": uncovered, "kind": kind,
                                   "time_range_us": time_ranges(uncovered, geometry),
                                   "reason": finding["basis"],
                                   "evidence": sorted(set(sources))})
        report["segment_findings"].append(finding)

    # ---- 第三步：汇总可引用时间区间 ----
    citable_ranges = merge_ranges(citable_ranges)
    report["citable"] = [
        {"block_range": part, "time_range_us": time_ranges([part], geometry)[0]}
        for part in citable_ranges]
    report["citable_block_count"] = sum(end - start for start, end in citable_ranges)
    report["handoff_missing_declared"] = merge_ranges(handoff_missing)
    report["package_treated_as_volume"] = False
    report["offline_note"] = "本结果完全离线复算，未启动采集服务，未向任何卷写入；取证包不是采集卷"
    return report, 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", nargs="?", default="forensics",
                        help="取证包目录（默认 forensics）")
    parser.add_argument("--json", dest="out", help="把复算报告写入该 JSON 文件")
    args = parser.parse_args()
    pkg = Path(args.package).resolve()
    report, code = audit(pkg)
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n")
    print(text)
    sys.exit(code)


if __name__ == "__main__":
    main()
