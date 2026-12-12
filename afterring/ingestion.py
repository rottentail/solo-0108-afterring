from . import receipts, reviews
from .coordinates import block_key
from .coverage import present
from .encoding import digest
from .errors import RequestError
from .records import Row
from .samples import normalize
from .seals import boundary
from .tracks import require


def submit(volume, data):
    batch = receipts.batch_id(data.get("batch"))
    blocks = normalize(data.get("blocks"))
    review = data.get("review")
    if review is not None:
        review = reviews.label(review)
    signature = digest(blocks) if review is None else digest({"review": review, "blocks": blocks})
    receipt_key = receipts.key(batch)

    def prepare(seq, get):
        prior = receipts.existing(get(receipt_key), signature, batch)
        if prior:
            return {}, prior
        record = None
        if review is not None:
            record = reviews.lookup(get, review)
            if record is None:
                raise RequestError(409, "unknown_review", "该复核不存在", review=review)
        entries = {} if record is None else {(item["track"], item["index"]): item
                                             for item in record["blocks"]}
        rows = {}
        carried = []
        written = []
        for block in blocks:
            name, index, samples = block["track"], block["index"], block["samples"]
            geometry = require(get, name)
            entry = entries.get((name, index))
            if (entry is not None and samples is not None and len(samples) == geometry["width"]
                    and entry["samples_sha256"] == digest(samples)):
                if not reviews.still_current(get, name, index, entry["revision"]):
                    row = get(block_key(name, index))
                    raise RequestError(409, "review_stale", "复核块已被改写或撤回，须重新复核", review=review,
                                       track=name, index=index, reviewed_revision=entry["revision"],
                                       actual=row.seq if present(row) else 0)
                if block["expected"] != entry["revision"]:
                    raise RequestError(409, "review_stale", "提交须携带复核时的块修订", review=review,
                                       track=name, index=index, reviewed_revision=entry["revision"],
                                       actual=block["expected"])
                carried.append({"track": name, "index": index, "revision": entry["revision"]})
                continue
            if index < boundary(get, name):
                raise RequestError(409, "sealed_block", "封存块已固定", track=name, index=index)
            if samples is not None and len(samples) != geometry["width"]:
                raise RequestError(400, "block_width", "样点数与采集道几何不符", track=name, index=index)
            previous = get(block_key(name, index))
            latest = previous.seq if present(previous) else 0
            if latest != block["expected"]:
                raise RequestError(409, "block_changed", "块修订已变化", track=name, index=index, actual=latest)
            if samples is None and latest == 0:
                raise RequestError(409, "block_absent", "缺块无法撤回", track=name, index=index)
            rows[block_key(name, index)] = Row(seq, samples)
            written.append({"track": name, "index": index, "revision": seq})
        receipt = {"batch": batch, "seq": seq, "digest": signature, "blocks": len(blocks)}
        if record is not None:
            receipt.update({"review": review, "review_seq": record["seq"],
                            "carried": carried, "written": written})
        rows[receipt_key] = Row(seq, receipt)
        return rows, {**receipt, "replayed": False}

    return volume.commit(prepare)
