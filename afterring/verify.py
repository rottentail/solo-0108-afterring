from .coordinates import MAX_BLOCK, number, track_name, window
from .encoding import digest
from .errors import RequestError
from .evidence import FORMAT


def verify(envelope):
    try:
        data = envelope["window"]
        if envelope["format"] != FORMAT or envelope["sha256"] != digest(data):
            raise ValueError("证据格式或摘要不符")
        start, end = window(data["start"], data["end"])
        geometry = data["geometry"]
        track_name(geometry["track"])
        width = number(geometry["width"], "块宽", 1, 64)
        number(geometry["origin_us"], "原点", 0, 10**12)
        number(geometry["period_us"], "样点间隔", 1, 10**6)
        seq = number(data["seq"], "视图修订", 1, 2**63 - 1)
        sealed = number(data["sealed_to"], "封存界线", 0, MAX_BLOCK)
        archived = number(data.get("archived_to", 0), "归档界线", 0, MAX_BLOCK)
        retired = number(data.get("archived", 0), "归档块数", 0, end - start)
        if archived > sealed:
            raise ValueError("归档界线超出封存前缀")
        if not isinstance(data["volume"], str) or len(data["volume"]) != 32:
            raise ValueError("来源卷标无效")
        positions = set()
        for item in data["blocks"]:
            index = number(item["index"], "块号", start, end - 1)
            number(item["seq"], "块修订", 1, seq)
            if not isinstance(item["samples"], list) or len(item["samples"]) != width or index in positions:
                raise ValueError("块宽或块号不符")
            for value in item["samples"]:
                number(value, "样点", -32768, 32767)
            positions.add(index)
        archived_positions = [index for index in range(start, min(archived, end))
                              if index not in positions]
        if len(archived_positions) != retired:
            raise ValueError("归档声明和块内容不符")
        missing = []
        for index in range(start, end):
            if index not in positions:
                if index < archived:
                    continue
                if index < sealed:
                    raise ValueError("封存范围内缺块")
                if missing and missing[-1][1] == index:
                    missing[-1][1] += 1
                else:
                    missing.append([index, index + 1])
        if (data["present"] != len(positions) or data["missing"] != missing
                or data["continuous_to"] != (missing[0][0] if missing else end)):
            raise ValueError("覆盖声明和块内容不符")
    except (RequestError, KeyError, TypeError, ValueError, RecursionError) as error:
        raise RequestError(422, "evidence_invalid", f"证据校验失败：{error}") from error
    return {"sha256": envelope["sha256"], "volume": data["volume"], "seq": seq,
            "track": geometry["track"], "present": len(positions), "missing": missing}
