from dataclasses import dataclass
from hashlib import sha256
from types import MappingProxyType

from . import durable, encoding
from .errors import StorageError
from .records import pack_rows, unpack_rows


@dataclass(frozen=True)
class Run:
    name: str
    covered: int
    rows: object
    size: int


def write(root, name, covered, rows):
    payload = encoding.canonical({"covered": covered, "rows": pack_rows(rows)})
    blob = b"ARS1 " + sha256(payload).hexdigest().encode("ascii") + b"\n" + payload
    durable.create(root / name, blob)
    return Run(name, covered, MappingProxyType(dict(rows)), len(blob))


def read(path, upper):
    try:
        blob = path.read_bytes()
        header, payload = blob.split(b"\n", 1)
        if header != b"ARS1 " + sha256(payload).hexdigest().encode("ascii"):
            raise ValueError("段摘要不符")
        data = encoding.decode(payload)
        covered = data["covered"]
        if type(covered) is not int or not 0 < covered <= upper:
            raise ValueError("段水位超界")
        rows = unpack_rows(data["rows"], covered)
        return Run(path.name, covered, MappingProxyType(rows), len(blob))
    except (OSError, TypeError, ValueError, KeyError, RecursionError) as error:
        raise StorageError(f"段 {path.name} 无法打开：{error}") from error
