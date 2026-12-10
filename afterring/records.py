from dataclasses import dataclass


@dataclass(frozen=True)
class Row:
    seq: int
    value: object


def pack_rows(rows):
    return [[key, row.seq, row.value] for key, row in sorted(rows.items())]


def unpack_rows(items, max_seq):
    if not isinstance(items, list):
        raise ValueError("记录批次格式无效")
    rows = {}
    previous = ""
    for key, seq, value in items:
        if not isinstance(key, str) or key <= previous:
            raise ValueError("键重复或失序")
        if type(seq) is not int or not 0 < seq <= max_seq:
            raise ValueError("记录序号超界")
        rows[key] = Row(seq, value)
        previous = key
    return rows
