import re

from .errors import RequestError


def batch_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", value):
        raise RequestError(400, "invalid_batch", "批号须为 1 至 48 位字母、数字、下划线或连字符")
    return value


def key(batch):
    return f"receipt/{batch}"


def get(view, batch):
    receipt = view.row(key(batch_id(batch)))
    if receipt is None:
        raise RequestError(404, "unknown_batch", "该视图没有此批回执", batch=batch)
    return receipt.value


def existing(row, signature, batch):
    if row is not None:
        if row.value["digest"] != signature:
            raise RequestError(409, "batch_reused", "该批号已用于其他内容", batch=batch)
        return {**row.value, "replayed": True}
    return None
