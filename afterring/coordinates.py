import re

from .errors import RequestError


MAX_BLOCK = 2**31


def number(value, name, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise RequestError(400, "invalid_number", f"{name}需为 {lower} 至 {upper} 的整数")
    return value


def track_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,23}", value):
        raise RequestError(400, "invalid_track", "道名须以小写字母开头，可含数字和连字符")
    return value


def window(start, end, limit=512):
    start = number(start, "起点", 0, MAX_BLOCK - 1)
    end = number(end, "终点", start + 1, MAX_BLOCK)
    if end - start > limit:
        raise RequestError(400, "window_limit", f"单窗最多读取 {limit} 块")
    return start, end


def track_key(name):
    return f"track/{name}"


def seal_key(name):
    return f"seal/{name}"


def block_key(name, index):
    return f"block/{name}/{index:010d}"
