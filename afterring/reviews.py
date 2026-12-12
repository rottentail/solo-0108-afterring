import re
from uuid import uuid4

from .coordinates import MAX_BLOCK, block_key, number, track_name
from .coverage import present
from .encoding import digest
from .errors import RequestError
from .records import Row
from .tracks import require

LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}")


def label(value):
    if not isinstance(value, str) or not LABEL.fullmatch(value):
        raise RequestError(400, "invalid_review", "复核号须为 1 至 48 位字母、数字、下划线或连字符")
    return value


def key(value):
    return f"review/{label(value)}"


def normalize(data):
    if not isinstance(data, list) or not 1 <= len(data) <= 64:
        raise RequestError(400, "review_size", "每次复核须有 1 至 64 个块")
    seen = set()
    blocks = []
    for item in data:
        if not isinstance(item, dict) or set(item) != {"track", "index", "expected"}:
            raise RequestError(400, "review_block_shape", "复核块须提供采集道、块号和所见修订")
        name = track_name(item["track"])
        index = number(item["index"], "块号", 0, MAX_BLOCK - 1)
        expected = number(item["expected"], "所见修订", 1, 2**63 - 1)
        if (name, index) in seen:
            raise RequestError(400, "duplicate_block", "同次复核不能重复登记同一块", track=name, index=index)
        seen.add((name, index))
        blocks.append({"track": name, "index": index, "expected": expected})
    return sorted(blocks, key=lambda block: (block["track"], block["index"]))


def create(volume, data):
    supplied = data.get("review")
    name = uuid4().hex if supplied is None else label(supplied)
    blocks = normalize(data.get("blocks"))
    signature = digest(blocks)
    review_key = key(name)

    def prepare(seq, get):
        prior = get(review_key)
        if prior is not None:
            if prior.value["digest"] != signature:
                raise RequestError(409, "review_reused", "该复核号已用于其他块", review=name)
            return {}, {**prior.value, "replayed": True}
        entries = []
        for block in blocks:
            track, index, expected = block["track"], block["index"], block["expected"]
            require(get, track)
            previous = get(block_key(track, index))
            if not present(previous):
                raise RequestError(409, "block_absent", "缺块无法复核", track=track, index=index)
            if previous.seq != expected:
                raise RequestError(409, "block_changed", "块修订已变化", track=track, index=index,
                                   actual=previous.seq)
            entries.append({"track": track, "index": index, "revision": previous.seq,
                            "samples_sha256": digest(previous.value)})
        record = {"review": name, "seq": seq, "count": len(entries),
                  "digest": signature, "blocks": entries}
        return {review_key: Row(seq, record)}, {**record, "replayed": False}

    return volume.commit(prepare)


def lookup(get, name):
    """Return the review record in this view, or None when the review does not exist."""
    row = get(key(name))
    return None if row is None else row.value


def fetch(view, name):
    record = lookup(view.row, name)
    if record is None:
        raise RequestError(404, "unknown_review", "该视图没有此复核", review=name)
    return record


def still_current(get, track, index, revision):
    """A reviewed block stays eligible only while it keeps the revision that was reviewed.

    A withdrawal removes the block and any refill starts a new revision, so an unchanged
    revision proves the block was never touched. A block withdrawn after the review and
    then refilled with identical bytes therefore always needs a fresh review.
    """
    row = get(block_key(track, index))
    return present(row) and row.seq == revision


def list_reviews(view):
    return [view.row(item).value for item in view.keys("review/")]
