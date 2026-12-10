from . import receipts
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
    signature = digest(blocks)
    receipt_key = receipts.key(batch)

    def prepare(seq, get):
        prior = receipts.existing(get(receipt_key), signature, batch)
        if prior:
            return {}, prior
        rows = {}
        for block in blocks:
            name, index, samples = block["track"], block["index"], block["samples"]
            geometry = require(get, name)
            if index < boundary(get, name):
                raise RequestError(409, "sealed_block", "封存块已固定", track=name, index=index)
            if samples is not None and len(samples) != geometry["width"]:
                raise RequestError(400, "block_width", "样点数与采集道几何不符", track=name, index=index)
            key = block_key(name, index)
            previous = get(key)
            latest = previous.seq if present(previous) else 0
            if latest != block["expected"]:
                raise RequestError(409, "block_changed", "块修订已变化", track=name, index=index, actual=latest)
            if samples is None and latest == 0:
                raise RequestError(409, "block_absent", "缺块无法撤回", track=name, index=index)
            rows[key] = Row(seq, samples)
        receipt = {"batch": batch, "seq": seq, "digest": signature, "blocks": len(blocks)}
        rows[receipt_key] = Row(seq, receipt)
        return rows, {**receipt, "replayed": False}

    return volume.commit(prepare)
