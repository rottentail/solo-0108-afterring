from .coordinates import archive_key, block_key


def present(row):
    return row is not None and row.value is not None


def archived_to(get, track):
    row = get(archive_key(track))
    return row.value if row else 0


def inspect(get, track, start, end, archived_to=0):
    ranges = []
    retired = []
    count = 0
    for index in range(start, end):
        if present(get(block_key(track, index))):
            count += 1
        elif index < archived_to:
            # 已归档块不再计入缺块，现行窗口将其显示为归档而不是丢失。
            if retired and retired[-1][1] == index:
                retired[-1][1] += 1
            else:
                retired.append([index, index + 1])
        elif ranges and ranges[-1][1] == index:
            ranges[-1][1] += 1
        else:
            ranges.append([index, index + 1])
    return {"present": count, "missing": ranges, "archived_ranges": retired,
            "continuous_to": ranges[0][0] if ranges else end}
