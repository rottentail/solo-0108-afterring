from dataclasses import dataclass
from time import monotonic

from . import durable, journal, layout, manifest, sorted_run
from .errors import StorageError


@dataclass(frozen=True)
class Recovered:
    manifest: manifest.Manifest
    runs: tuple
    mem: dict
    head: int
    report: dict


def open_volume(root):
    started = monotonic()
    if (root / layout.MANIFEST).exists():
        catalog = manifest.load(root)
    else:
        candidates = list(root.glob("tail-*.arw"))
        if any(path.stat().st_size for path in candidates) or any(root.glob("bed-*.ars")):
            raise StorageError("发现既有采样数据，但卷清单缺失")
        catalog = manifest.initialize(root)
    runs = tuple(sorted_run.read(root / name, catalog.covered) for name in catalog.runs)
    marks = [run.covered for run in runs]
    if marks != sorted(set(marks)) or (marks and marks[-1] != catalog.covered):
        raise StorageError("段水位与清单不符")
    if not marks and catalog.covered:
        raise StorageError("清单水位缺少对应段")
    mem = {}
    count = 0
    tail_bytes = 0
    tail_offset = None
    for index, name in enumerate(catalog.logs):
        last = index == len(catalog.logs) - 1
        amount, torn, offset = journal.replay(root / name, catalog.covered + count + 1, last, mem)
        count += amount
        if torn:
            durable.truncate(root / name, offset)
            tail_bytes, tail_offset = torn, offset
    orphans = layout.cleanup(root, catalog.live)
    if orphans:
        durable.sync_directory(root)
    head = catalog.covered + count
    return Recovered(catalog, runs, mem, head, {
        "head": head, "covered": catalog.covered, "replayed": count,
        "discarded_tail_bytes": tail_bytes, "tail_offset": tail_offset,
        "removed_orphans": orphans, "open_ms": round((monotonic() - started) * 1000, 2),
    })
