from .coordinates import block_key


def present(row):
    return row is not None and row.value is not None


def inspect(get, track, start, end):
    ranges = []
    count = 0
    for index in range(start, end):
        if present(get(block_key(track, index))):
            count += 1
        elif ranges and ranges[-1][1] == index:
            ranges[-1][1] += 1
        else:
            ranges.append([index, index + 1])
    return {"present": count, "missing": ranges, "continuous_to": ranges[0][0] if ranges else end}
