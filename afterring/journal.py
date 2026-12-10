import struct
import zlib

from . import durable, encoding
from .errors import StorageError
from .records import pack_rows, unpack_rows


HEADER = struct.Struct(">4sII")
MAGIC = b"ARW1"
MAX_FRAME = 512 * 1024


def frame(seq, rows):
    payload = encoding.canonical({"seq": seq, "rows": pack_rows(rows)})
    if len(payload) > MAX_FRAME:
        raise ValueError("日志帧超界")
    return HEADER.pack(MAGIC, len(payload), zlib.crc32(payload)) + payload


def append(root, name, seq, rows):
    durable.append(root / name, frame(seq, rows))


def decode_frame(payload, checksum, expected):
    if zlib.crc32(payload) != checksum:
        raise ValueError("完整帧校验失败")
    data = encoding.decode(payload)
    if type(data["seq"]) is not int or data["seq"] != expected:
        raise ValueError(f"日志序号不连续，预期 {expected}")
    rows = unpack_rows(data["rows"], expected)
    if not rows or any(row.seq != expected for row in rows.values()):
        raise ValueError("日志帧记录序号无效")
    return rows


def replay(path, expected, last, mem):
    count = 0
    try:
        with path.open("rb") as stream:
            while True:
                offset = stream.tell()
                header = stream.read(HEADER.size)
                if not header:
                    return count, 0, offset
                if len(header) < HEADER.size:
                    if last:
                        return count, len(header), offset
                    raise ValueError("旧日志头不完整")
                magic, length, checksum = HEADER.unpack(header)
                if magic != MAGIC or not 0 < length <= MAX_FRAME:
                    raise ValueError("日志帧头无效")
                payload = stream.read(length)
                if len(payload) != length:
                    if last:
                        return count, HEADER.size + len(payload), offset
                    raise ValueError("旧日志帧不完整")
                mem.update(decode_frame(payload, checksum, expected + count))
                count += 1
    except (OSError, TypeError, ValueError, KeyError, RecursionError) as error:
        raise StorageError(f"日志 {path.name} 无法重放：{error}") from error
