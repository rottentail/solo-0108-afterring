from .coordinates import block_key, track_name, window
from .coverage import archived_to as archived_boundary
from .coverage import inspect, present
from .seals import boundary
from .tracks import require


def read(view, name, start, end, include_samples=True):
    name = track_name(name)
    start, end = window(start, end)
    geometry = require(view.row, name)
    archived_to = archived_boundary(view.row, name)
    coverage = inspect(view.row, name, start, end, archived_to)
    result = {
        "volume": view.volume, "seq": view.seq, "geometry": geometry,
        "start": start, "end": end, "sealed_to": boundary(view.row, name),
        "archived_to": archived_to,
        "archived": sum(right - left for left, right in coverage["archived_ranges"]),
        **coverage,
    }
    if include_samples:
        blocks = []
        for index in range(start, end):
            row = view.row(block_key(name, index))
            if present(row):
                blocks.append({"index": index, "seq": row.seq, "samples": row.value})
        result["blocks"] = blocks
    return result
