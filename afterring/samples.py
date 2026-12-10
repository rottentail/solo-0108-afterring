from .coordinates import MAX_BLOCK, number, track_name
from .errors import RequestError


def normalize(data):
    if not isinstance(data, list) or not 1 <= len(data) <= 64:
        raise RequestError(400, "batch_size", "每批须有 1 至 64 个块")
    seen = set()
    blocks = []
    for item in data:
        if not isinstance(item, dict) or set(item) != {"track", "index", "expected", "samples"}:
            raise RequestError(400, "block_shape", "块须提供采集道、块号、前置修订和样点")
        name = track_name(item["track"])
        index = number(item["index"], "块号", 0, MAX_BLOCK - 1)
        expected = number(item["expected"], "前置修订", 0, 2**63 - 1)
        samples = item["samples"]
        if samples is not None:
            if not isinstance(samples, list) or not 1 <= len(samples) <= 64:
                raise RequestError(400, "invalid_samples", "样点应为长度 1 至 64 的数组，撤回使用空值")
            samples = [number(sample, "样点", -32768, 32767) for sample in samples]
        if (name, index) in seen:
            raise RequestError(400, "duplicate_block", "同批不能重复提交同一块", track=name, index=index)
        seen.add((name, index))
        blocks.append({"track": name, "index": index, "expected": expected, "samples": samples})
    return sorted(blocks, key=lambda block: (block["track"], block["index"]))
