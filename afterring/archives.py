from .coordinates import (archive_key, archive_receipt_key, block_key, seal_key,
                          track_name)
from .coverage import archived_to as boundary
from .coverage import present
from .encoding import digest
from .errors import RequestError
from .evidence import FORMAT
from .records import Row
from .tracks import require
from . import verify as verification


# 单次退出区间与单次窗口读取同界；更长的封存前缀由连续多次退出完成。
SPAN_LIMIT = 512


def _visible(get, name, start, end):
    rows = {}
    for index in range(start, end):
        row = get(block_key(name, index))
        if present(row):
            rows[index] = row
    return rows


def _compare(name, start, end, submitted, rows):
    """证据须与当前可见块逐块对齐：缺一块、多一块或样点不符都拒绝。"""
    if len(submitted) != len(rows):
        raise RequestError(409, "archive_mismatch", "证据块数与当前区间不符",
                           track=name, start=start, end=end,
                           submitted=len(submitted), visible=len(rows))
    for item in submitted:
        index = item["index"]
        row = rows.get(index)
        if row is None:
            raise RequestError(409, "archive_mismatch", "证据包含当前缺块", track=name, index=index)
        if item["samples"] != row.value:
            raise RequestError(409, "archive_mismatch", "证据样点与当前块不一致",
                               track=name, index=index)


def _evidence(envelope, name):
    if not isinstance(envelope, dict) or envelope.get("format") != FORMAT:
        raise RequestError(400, "archive_evidence", "须提交本卷导出的窗口证据")
    verified = verification.verify(envelope)
    window = envelope["window"]
    if verified["track"] != name:
        raise RequestError(409, "archive_mismatch", "证据来源道与目标道不符",
                           track=name, source=verified["track"])
    if not isinstance(window.get("blocks"), list):
        raise RequestError(422, "archive_evidence", "证据缺少样点清单")
    return verified, window


def _covered(window):
    """证据必须成段覆盖 [start, end)且块号唯一。"""
    start, end = window["start"], window["end"]
    blocks = window["blocks"]
    if len(blocks) != end - start:
        raise RequestError(409, "archive_gap", "证据未完整覆盖目标区间",
                           start=start, end=end, blocks=len(blocks))
    seen = set()
    for item in blocks:
        index = item["index"]
        if type(index) is not int or not start <= index < end or index in seen:
            raise RequestError(409, "archive_mismatch", "证据块号不连续或重复",
                               start=start, end=end)
        seen.add(index)


def retire(volume, data):
    name = track_name(data.get("track"))
    envelope = data.get("evidence")
    verified, window = _evidence(envelope, name)
    start, end = window["start"], window["end"]
    if data.get("start") is not None and data["start"] != start:
        raise RequestError(409, "archive_mismatch", "证据区间与归档请求不符",
                           track=name, requested=data["start"], evidence=start)
    if data.get("end") is not None and data["end"] != end:
        raise RequestError(409, "archive_mismatch", "证据区间与归档请求不符",
                           track=name, requested=data["end"], evidence=end)
    if not 0 < end - start <= SPAN_LIMIT:
        raise RequestError(400, "archive_limit", "单次退出区间最多 512 块", limit=SPAN_LIMIT)
    if window["sealed_to"] < end:
        raise RequestError(409, "archive_unsealed", "证据区间超出其声明的封存前缀",
                           track=name, sealed_to=window["sealed_to"], end=end)
    _covered(window)
    claim = digest(envelope)
    receipt_key = archive_receipt_key(name, claim)

    def prepare(seq, get):
        require(get, name)
        if verified["volume"] != volume.catalog.volume:
            raise RequestError(409, "archive_source", "证据并非来自本卷",
                               expected=volume.catalog.volume, actual=verified["volume"])
        prior = get(receipt_key)
        if prior is not None:
            return {}, {**prior.value, "replayed": True}
        archived_before = boundary(get, name)
        if start != archived_before:
            raise RequestError(409, "archive_boundary", "证据未从当前归档界线起算",
                               track=name, archived_to=archived_before, start=start)
        sealed = get(seal_key(name))
        sealed_to = sealed.value if sealed else 0
        if end > sealed_to:
            raise RequestError(409, "archive_unsealed", "目标区间超出封存前缀",
                               track=name, sealed_to=sealed_to, end=end)
        visible = _visible(get, name, start, end)
        _compare(name, start, end, window["blocks"], visible)
        receipt = {"seq": seq, "track": name, "start": start, "end": end,
                   "archived_to": end, "sealed_to": sealed_to, "digest": claim,
                   "blocks": len(visible), "evidence_seq": window["seq"]}
        rows = {archive_key(name): Row(seq, end), receipt_key: Row(seq, receipt)}
        for index in visible:
            rows[block_key(name, index)] = Row(seq, None)
        return rows, {**receipt, "replayed": False}

    return volume.commit(prepare)
