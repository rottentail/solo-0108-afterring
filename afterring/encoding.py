import hashlib
import json


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("重复字段")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("无效数值")


def decode(data):
    return json.loads(data, object_pairs_hook=_pairs, parse_constant=_reject_constant)


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()
