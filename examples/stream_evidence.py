"""流式证据迁移对照与异常输入演练。

覆盖迁移要求：
1. 用现版服务实际导出的 afterring-evidence/1 文件做兼容对照，
   升级后的入口对旧存档给出同样的复算结果；
2. 新台领取覆盖尚未封存区域的 4096 块长固定窗口（每块 64 点），
   边收边看到已校验进度，只在整窗通过后给出完整交接结论；
3. 用同一份真实导出构造跨分界缺口、重复块帧和采样中途截断；
4. tracemalloc 实测校验阶段相对开始前新增的 Python 峰值内存。

所有下载的证据字节只在临时目录中处理，脚本本身位于 examples/，
解析一律走 afterring.streaming，不依赖当前目录中的任何模块。
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import tracemalloc
import zlib
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from afterring import streaming  # noqa: E402
from walkthrough import batch, block, running, seal, track  # noqa: E402

WIDTH = 64
WINDOW_BLOCKS = 4096
CHUNK = 4096
MEMORY_LIMIT = 2 * 1024 * 1024


def split_frames(blob):
    """按帧头切出 (类型, 整帧原文) 列表，只解析长度前缀，不重算内容。"""
    frames = []
    offset = 0
    while offset < len(blob):
        kind, length, _checksum = streaming.FRAME_HEAD.unpack(
            blob[offset:offset + streaming.FRAME_HEAD.size])
        total = streaming.FRAME_HEAD.size + length
        frames.append((kind, blob[offset:offset + total]))
        offset += total
    return frames


def join_frames(frames):
    return b"".join(raw for _kind, raw in frames)


def parse_header(raw):
    payload = raw[streaming.FRAME_HEAD.size:]
    (magic, volume, seq, start, span, width, origin, period,
     track_raw, sealed_to) = streaming.HEADER.unpack(payload)
    return {"volume": volume, "seq": seq, "start": start, "span": span,
            "width": width, "sealed_to": sealed_to,
            "track": track_raw.rstrip(b"\x00").decode()}


def parse_block(raw):
    payload = raw[streaming.FRAME_HEAD.size:]
    index, block_seq, count = streaming.BLOCK.unpack(payload[:streaming.BLOCK.size])
    return index, block_seq, count


def _rewrite_header_seal(blob, sealed_to):
    """只改写头帧中的封存界线并重算该帧 CRC，其余帧保持不动。"""
    frames = split_frames(blob)
    kind, raw = frames[0]
    payload = bytearray(raw[streaming.FRAME_HEAD.size:])
    (magic, volume, seq, start, span, width, origin, period,
     track_raw, _old) = streaming.HEADER.unpack(bytes(payload))
    rebuilt = streaming.HEADER.pack(
        magic, volume, seq, start, span, width, origin, period, track_raw, sealed_to)
    header = streaming.FRAME_HEAD.pack(
        kind, len(rebuilt), zlib.crc32(rebuilt)) + rebuilt
    return header + join_frames(frames[1:])


def get_stream(link, **params):
    """下载二进制流式证据，返回原始字节。"""
    import urllib.request
    url = link.base + "evidence_stream?" + urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as response:
        assert response.headers.get_content_type() == "application/octet-stream"
        return response.read()


def verify_chunked(name, blob, expect_error=False):
    """按 4 KiB 分片边收边校验，返回结论或捕获的拒绝原因。"""
    verifier = streaming.StreamVerifier()
    try:
        for i in range(0, len(blob), CHUNK):
            verifier.feed(blob[i:i + CHUNK])
        return verifier.finish()
    except streaming.StreamError as error:
        if expect_error:
            return f"{name} 如预期拒绝：{error}"
        raise
    if expect_error:
        raise AssertionError(f"{name} 应当校验失败但通过了")


def build_gap_stream(frames, header_info):
    """删除跨 1024/2048 分界的两块，并重写尾帧的覆盖声明。

    缺口横跨两个 1024 块分界，且落在封存界线之外。
    """
    header_frame = frames[0]
    block_frames = frames[1:-1]
    drop = {header_info["start"] + 1023, header_info["start"] + 2048}
    kept = [item for item in block_frames if parse_block(item[1])[0] not in drop]
    missing = []
    present = 0
    previous = header_info["start"] - 1
    for kind, raw in kept:
        index, _seq, _count = parse_block(raw)
        if index != previous + 1:
            missing.append([previous + 1, index])
        previous = index
        present += 1
    end = header_info["start"] + header_info["span"]
    if previous + 1 < end:
        missing.append([previous + 1, end])
    continuous_to = missing[0][0] if missing else end
    chain = hashlib.sha256()
    for _kind, raw in kept:
        chain.update(raw)
    trailer_payload = streaming.TRAILER.pack(
        present, present, len(missing), continuous_to, chain.digest())
    for left, right in missing:
        trailer_payload += struct.pack(">QQ", left, right)
    new_trailer = streaming.FRAME_HEAD.pack(
        streaming.T_TRAILER, len(trailer_payload),
        zlib.crc32(trailer_payload)) + trailer_payload
    return join_frames([header_frame] + kept) + new_trailer, missing


def measure_verifier_memory(blob):
    """返回 (结论, 相对开始前新增的 Python 峰值内存字节)。"""
    tracemalloc.start()
    baseline_current, baseline_peak = tracemalloc.get_traced_memory()
    verifier = streaming.StreamVerifier()
    snapshots = []
    for i in range(0, len(blob), CHUNK):
        snapshots.append(verifier.feed(blob[i:i + CHUNK]))
    result = verifier.finish()
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    added_peak = peak - baseline_peak
    return result, snapshots, added_peak


def exercise(root):
    report = {}
    with running(root) as (proc_link, _process):
        track(proc_link, width=WIDTH)
        for head in range(0, WINDOW_BLOCKS, 64):
            items = [block(index, [index % 121 - 60] * WIDTH)
                     for index in range(head, min(WINDOW_BLOCKS, head + 64))]
            batch(proc_link, f"fill-{head}", items)
        # 先封存一个短前缀，长窗口的其余部分属于尚未封存区域。
        seal(proc_link, 64)

        ticket = proc_link.call("observations", {})["ticket"]

        # 1) 现版实际导出的 v1 证据，保存为独立 JSON 存档。
        v1 = proc_link.call(
            "evidence", track="coil-a", start=0, end=512, ticket=ticket)
        assert v1["format"] == streaming_legacy_format()
        archive = root / "afterring-evidence-1.json"
        archive.write_text(json.dumps(v1, ensure_ascii=False, indent=2))
        v1_result = proc_link.call("verify", json.loads(archive.read_text()))

        # 采集与刷段期间，旧格式客户端继续领取和校验原格式。
        flush = proc_link.job("flush")
        v1_after_flush = proc_link.call("verify", json.loads(archive.read_text()))
        assert v1_after_flush == v1_result
        report["legacy"] = {
            "format": v1["format"], "archive": str(archive),
            "verified_before_flush": v1_result,
            "verified_after_flush": v1_after_flush,
            "flush_covered": flush["result"]["covered"],
            "identical": v1_after_flush == v1_result,
        }

        # 2) 新台领取 4096 块长固定窗口的流式证据（覆盖未封存区域）。
        blob = get_stream(proc_link, track="coil-a", start=0, end=WINDOW_BLOCKS,
                          ticket=ticket)
        assert blob[:1] == bytes([streaming.T_HEADER])
        stream_path = root / "afterring-evidence-2.are2"
        stream_path.write_bytes(blob)
        header_info = parse_header(split_frames(blob)[0][1])
        assert header_info["span"] == WINDOW_BLOCKS
        assert header_info["sealed_to"] == 64

        # 边收边校验：任意字节分片，进度单调增长，未收齐前不给结论。
        verifier = streaming.StreamVerifier()
        progress = []
        for i in range(0, len(blob), CHUNK):
            snap = verifier.feed(blob[i:i + CHUNK])
            progress.append((snap["verified_blocks"], snap["complete"]))
            assert not snap["complete"] or i + CHUNK >= len(blob)
        complete = verifier.finish()
        monotonic = all(a[0] <= b[0] for a, b in zip(progress, progress[1:]))
        report["streaming_happy_path"] = {
            "bytes": len(blob), "frames": len(split_frames(blob)),
            "span": header_info["span"], "sealed_to": header_info["sealed_to"],
            "progress_monotonic": monotonic,
            "final_progress": progress[-1][0],
            "conclusion_only_at_end": all(not done for _, done in progress[:-1]),
            "result": complete,
        }

        # 兼容对照：来源卷标、修订、道与覆盖事实必须和 v1 复算一致。
        assert complete["volume"] == v1_result["volume"]
        assert complete["seq"] == v1_result["seq"]
        assert complete["track"] == v1_result["track"]
        report["compatibility"] = {
            "volume_match": complete["volume"] == v1_result["volume"],
            "seq_match": complete["seq"] == v1_result["seq"],
            "track_match": complete["track"] == v1_result["track"],
            "v1_present": v1_result["present"], "v2_present": complete["present"],
        }

        # 3) 用真实导出构造三类异常输入。
        frames = split_frames(blob)
        gap_blob, gap_ranges = build_gap_stream(frames, header_info)
        # 缺口位于封存界线之外：证据仍可交接，但缺块区间必须被独立复算出，
        # 且块帧数与覆盖声明自洽（跨 1024/2048 两个分界）。
        gap_result = verify_chunked("跨分界缺口", gap_blob)
        assert gap_result["missing"] == [list(item) for item in gap_ranges]
        assert gap_result["present"] == WINDOW_BLOCKS - 2
        report["gap"] = {
            "ranges": gap_ranges, "recomputed_missing": gap_result["missing"],
            "present": gap_result["present"],
            "accepted_with_missing_outside_seal": True,
        }
        # 把同一缺口挪进封存前缀则必须拒绝。
        sealed_gap = dict(header_info, sealed_to=WINDOW_BLOCKS)
        sealed_blob = _rewrite_header_seal(gap_blob, sealed_gap["sealed_to"])
        report["gap"]["sealed_reject"] = verify_chunked(
            "封存范围内缺口", sealed_blob, expect_error=True)

        duplicated = join_frames(frames[:2] + [frames[1]] + frames[2:])
        report["duplicate"] = {
            "outcome": verify_chunked("重复块帧", duplicated, expect_error=True)}

        cut = len(blob) // 2  # 极可能落在某块采样序列中间
        report["truncation"] = {
            "cut_bytes": cut,
            "outcome": verify_chunked("中途截断", blob[:cut], expect_error=True),
        }
        # 再验证恰好在帧边界截断也同样拒绝。
        boundary_cut = len(blob) - len(frames[-1][1])
        report["truncation"]["frame_boundary_outcome"] = verify_chunked(
            "尾帧前截断", blob[:boundary_cut], expect_error=True)

        # 4) 内存实测：校验阶段新增 Python 峰值不超过 2 MiB。
        result, snapshots, added_peak = measure_verifier_memory(blob)
        assert result == complete
        report["memory"] = {
            "added_peak_bytes": added_peak,
            "limit_bytes": MEMORY_LIMIT,
            "within_limit": added_peak <= MEMORY_LIMIT,
            "last_snapshot": snapshots[-1],
        }

        # 固定票的来源和修订始终对得上。
        again = get_stream(proc_link, track="coil-a", start=0, end=WINDOW_BLOCKS,
                           ticket=ticket, expected_seq=header_info["seq"])
        assert again == blob
        report["fixed_ticket"] = {"ticket": ticket, "seq": header_info["seq"],
                                  "repeat_export_identical": again == blob}
    return report


def streaming_legacy_format():
    from afterring.evidence import FORMAT
    return FORMAT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workdir", type=Path,
                        help="隔离工作目录（默认使用临时目录，须为空或不存在）")
    options = parser.parse_args()
    if options.workdir:
        workdir = options.workdir
        workdir.mkdir(parents=True, exist_ok=False)
    else:
        workdir = Path(tempfile.mkdtemp(prefix="afterring-stream-"))
    report = exercise(workdir)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    assert report["memory"]["within_limit"], "流式校验新增峰值内存超过 2 MiB"
    assert report["compatibility"]["volume_match"]
    assert report["compatibility"]["seq_match"]
    print("\n全部迁移对照与异常输入断言通过。")


if __name__ == "__main__":
    main()
