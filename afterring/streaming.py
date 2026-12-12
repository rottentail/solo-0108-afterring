"""分帧流式证据 afterring-evidence/2。

新格式把单窗证据拆成一串自带 CRC32 的长度前缀帧：

    头帧   1 个，描述来源卷、视图修订、几何与窗口/封存界线
    块帧   每块一个，按块号升序，缺块不占位
    尾帧   1 个，给出块帧数、覆盖声明和链式 SHA-256

链路可在任意字节处截断：校验器按块喂入字节，逐帧验 CRC，
只保留一张覆盖位图和哈希上下文，因此额外内存与窗口长度无关。
只有完整收到尾帧、链式摘要和覆盖声明全部复算通过后才给出交接结论。
"""
import hashlib
import re
import struct
import zlib

from .windows import read


FORMAT = "afterring-evidence/2"
MAGIC = b"ARE2"
MAX_BLOCK = 2**31
MAX_STREAM_BLOCKS = 4096
MAX_BODY = 4 * 1024 * 1024
MAX_FRAME_PAYLOAD = 1024 * 1024
_TRACK_RE = re.compile(r"[a-z][a-z0-9-]{0,23}")

# 帧类型
T_HEADER = 1
T_BLOCK = 2
T_TRAILER = 3

FRAME_HEAD = struct.Struct(">BII")  # 类型、载荷长度、CRC32
HEADER = struct.Struct(">4s32sQQQIII32sQ")
BLOCK = struct.Struct(">QIQ")
TRAILER = struct.Struct(">QIIq32s")


class StreamError(ValueError):
    """流式证据结构或内容不符。"""


def _require(condition, message):
    if not condition:
        raise StreamError(message)


def _bounded(value, name, lower, upper):
    """独立于 HTTP 层的整数校验，失败统一抛 StreamError。"""
    _require(type(value) is int and lower <= value <= upper,
             f"{name}需为 {lower} 至 {upper} 的整数")
    return value


def _frame(kind, payload):
    return FRAME_HEAD.pack(kind, len(payload), zlib.crc32(payload)) + payload


def build_header_frame(window):
    geometry = window["geometry"]
    track_raw = geometry["track"].encode("ascii")
    payload = HEADER.pack(
        MAGIC,
        window["volume"].encode("ascii"),
        window["seq"],
        window["start"],
        window["end"] - window["start"],
        geometry["width"],
        geometry["origin_us"],
        geometry["period_us"],
        track_raw,
        window["sealed_to"],
    )
    return _frame(T_HEADER, payload)


def build_block_frame(item, width):
    samples = item["samples"]
    if len(samples) != width:
        raise StreamError("块宽与头帧几何不符")
    payload = BLOCK.pack(item["index"], item["seq"], len(samples))
    payload += struct.pack(f">{width}h", *samples)
    return _frame(T_BLOCK, payload)


def build_trailer_frame(window, block_frames, chain):
    missing = window["missing"]
    payload = TRAILER.pack(
        len(block_frames),
        window["present"],
        len(missing),
        window["continuous_to"],
        chain,
    )
    for left, right in missing:
        payload += struct.pack(">QQ", left, right)
    return _frame(T_TRAILER, payload)


def export(view, track, start, end):
    """与 v1 共用同一份冻结窗口，返回分帧二进制证据。"""
    payload = read(view, track, start, end, limit=MAX_STREAM_BLOCKS)
    width = payload["geometry"]["width"]
    frames = [build_header_frame(payload)]
    chain = hashlib.sha256()
    for item in payload["blocks"]:
        frame = build_block_frame(item, width)
        frames.append(frame)
        chain.update(frame)
    frames.append(build_trailer_frame(payload, payload["blocks"], chain.digest()))
    return b"".join(frames), payload


class StreamVerifier:
    """增量校验器：按任意字节分片喂入，随时可读取已校验进度。

    状态只包含挂起的帧字节、一张覆盖位图和哈希上下文，
    块数增长不会带来线性内存增长。
    """

    def __init__(self):
        self._buffer = bytearray()
        self._state = "header"
        self._chain = None
        self.verified_blocks = 0
        self.checked_frames = 0
        self.volume = None
        self.track = None
        self.seq = None
        self.start = None
        self.end = None
        self.width = None
        self.sealed_to = None
        self._seen = 0
        self._bitmap = 0
        self._previous = -1
        self.result = None

    @property
    def span(self):
        if self.start is None:
            return 0
        return self.end - self.start

    def progress(self):
        """已通过 CRC 和结构校验的块占整窗的比例。"""
        if not self.span:
            return 0.0
        return self.verified_blocks / self.span

    def feed(self, chunk):
        if self.result is not None:
            raise StreamError("校验已结束，不能继续喂入")
        if chunk:
            self._buffer.extend(chunk)
        try:
            self._drain()
        except struct.error as error:
            raise StreamError("帧结构无法解析") from error
        return self.snapshot()

    def snapshot(self):
        data = {
            "format": FORMAT,
            "state": self._state,
            "span": self.span,
            "verified_blocks": self.verified_blocks,
            "checked_frames": self.checked_frames,
            "progress": round(self.progress(), 6),
        }
        if self.volume is not None:
            data.update(volume=self.volume, track=self.track, seq=self.seq,
                        start=self.start, end=self.end, sealed_to=self.sealed_to)
        if self.result is not None:
            data["complete"] = True
            data.update(self.result)
        else:
            data["complete"] = False
        return data

    def _take_frame(self):
        if len(self._buffer) < FRAME_HEAD.size:
            return None
        kind, length, checksum = FRAME_HEAD.unpack(self._buffer[:FRAME_HEAD.size])
        if length > MAX_FRAME_PAYLOAD:
            raise StreamError("帧载荷超出长度上限")
        total = FRAME_HEAD.size + length
        if len(self._buffer) < total:
            return None
        raw = bytes(self._buffer[:total])
        payload = raw[FRAME_HEAD.size:]
        del self._buffer[:total]
        if kind not in (T_HEADER, T_BLOCK, T_TRAILER):
            raise StreamError("未知帧类型")
        if zlib.crc32(payload) != checksum:
            raise StreamError(f"帧 CRC32 不符（类型 {kind}）")
        return kind, payload, raw

    def _drain(self):
        while True:
            frame = self._take_frame()
            if frame is None:
                return
            kind, payload, raw = frame
            if self._state == "header":
                if kind != T_HEADER:
                    raise StreamError("证据必须以头帧开始")
                self._handle_header(payload)
                self._state = "blocks"
            elif self._state == "blocks":
                if kind == T_BLOCK:
                    self._handle_block(payload, raw)
                elif kind == T_TRAILER:
                    self._handle_trailer(payload)
                    self._state = "done"
                    return
                else:
                    raise StreamError("头帧之后只允许块帧或尾帧")
            else:
                raise StreamError("尾帧之后存在多余数据")
            self.checked_frames += 1

    def _handle_header(self, payload):
        if len(payload) != HEADER.size:
            raise StreamError("头帧长度无效")
        (magic, volume_raw, seq, start, span, width, origin, period,
         track_raw, sealed_to) = HEADER.unpack(payload)
        if magic != MAGIC:
            raise StreamError("流式证据魔数不符")
        try:
            volume = volume_raw.rstrip(b"\x00").decode("ascii")
            track = track_raw.rstrip(b"\x00").decode("ascii")
        except UnicodeDecodeError as error:
            raise StreamError("卷标或道名编码无效") from error
        _require(_TRACK_RE.fullmatch(track) is not None, "道名不符合登记规则")
        _bounded(seq, "视图修订", 1, 2**63 - 1)
        _bounded(start, "起点", 0, MAX_BLOCK - 1)
        _bounded(span, "窗口长度", 1, MAX_STREAM_BLOCKS)
        _bounded(width, "块宽", 1, 64)
        _bounded(origin, "原点", 0, 10**12)
        _bounded(period, "样点间隔", 1, 10**6)
        _bounded(sealed_to, "封存界线", 0, MAX_BLOCK)
        _require(len(volume) == 32 and start + span <= MAX_BLOCK, "来源卷标或窗口超界")
        self._chain = hashlib.sha256()
        self.volume, self.track, self.seq = volume, track, seq
        self.start, self.end = start, start + span
        self.width, self.sealed_to = width, sealed_to

    def _handle_block(self, payload, raw):
        if len(payload) < BLOCK.size:
            raise StreamError("块帧长度无效")
        index, block_seq, count = BLOCK.unpack(payload[:BLOCK.size])
        if count != self.width or len(payload) != BLOCK.size + self.width * 2:
            raise StreamError("块帧样点数与头帧几何不符")
        if not self.start <= index < self.end:
            raise StreamError("块号超出窗口范围")
        if index <= self._previous:
            raise StreamError("块帧未按块号升序或存在重复块")
        _bounded(block_seq, "块修订", 1, self.seq)
        struct.unpack(f">{self.width}h", payload[BLOCK.size:])  # 范围由格式天然限定
        bit = 1 << (index - self.start)
        if self._bitmap & bit:
            raise StreamError("块号重复")
        self._bitmap |= bit
        self._seen += 1
        self._previous = index
        self.verified_blocks += 1
        # 链式摘要覆盖每个已通过 CRC 的块帧原文（含帧头），
        # 重复、乱序、替换或删除块帧都会改变尾帧摘要。
        self._chain.update(raw)

    def _handle_trailer(self, payload):
        if len(payload) < TRAILER.size:
            raise StreamError("尾帧长度无效")
        count, present, missing_count, continuous_to, digest = TRAILER.unpack(
            payload[:TRAILER.size])
        if len(payload) != TRAILER.size + missing_count * 16:
            raise StreamError("尾帧缺块声明长度不符")
        if count != self._seen or present != self._seen:
            raise StreamError("尾帧块数与实际块帧不符")
        missing = [struct.unpack(">QQ", payload[TRAILER.size + i * 16:
                                                TRAILER.size + (i + 1) * 16])
                   for i in range(missing_count)]
        rebuilt = self._rebuild_missing()
        if missing != rebuilt:
            raise StreamError("覆盖声明与实际块帧不符")
        expected_continuous = rebuilt[0][0] if rebuilt else self.end
        if continuous_to != expected_continuous:
            raise StreamError("连续前缀声明不符")
        for left, right in rebuilt:
            if right > self.sealed_to:
                break
            raise StreamError("封存范围内存在缺块")
        if self._chain.digest() != digest:
            raise StreamError("链式摘要不符，块内容或顺序被改动")
        if self._buffer:
            raise StreamError("尾帧之后存在多余数据")
        self.result = {
            "format": FORMAT,
            "sha256": digest.hex(),
            "volume": self.volume,
            "seq": self.seq,
            "track": self.track,
            "present": self._seen,
            "missing": [list(item) for item in rebuilt],
        }

    def _rebuild_missing(self):
        """直接从位图顺序推导缺块半开区间，不构造逐块临时列表。"""
        missing = []
        for offset in range(self.span):
            if (self._bitmap >> offset) & 1:
                continue
            index = self.start + offset
            if missing and missing[-1][1] == index:
                missing[-1] = (missing[-1][0], index + 1)
            else:
                missing.append((index, index + 1))
        return missing

    def finish(self):
        """声明喂入结束：未到尾帧即视为链路中途截断。"""
        if self.result is None:
            raise StreamError("证据在完整窗口前截断，未收到合法尾帧")
        return self.result


def verify(data):
    """一次性校验整段二进制证据，返回与 v1 同构的交接结论。"""
    verifier = StreamVerifier()
    verifier.feed(bytes(data))
    return verifier.finish()
