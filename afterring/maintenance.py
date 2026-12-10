from dataclasses import replace

from . import durable, layout, manifest, sorted_run
from .layers import merge_runs


def publish(volume, new_catalog):
    manifest.save(volume.root, new_catalog)
    volume.catalog = new_catalog


def prune(volume, old_names, keep):
    for name in old_names:
        if name not in keep:
            (volume.root / name).unlink()
    durable.sync_directory(volume.root)


def flush(volume):
    with volume.lock:
        volume.healthy()
        if not volume.mem:
            return {"changed": False, "covered": volume.catalog.covered}
        rows = dict(volume.mem)
        covered = volume.head
        older_logs = volume.catalog.logs
        name = layout.artifact("tail")
        durable.create(volume.root / name)
        publish(volume, replace(volume.catalog, logs=older_logs + (name,)))
    run = sorted_run.write(volume.root, layout.artifact("bed"), covered, rows)
    with volume.lock:
        volume.healthy()
        catalog = volume.catalog
        updated = replace(catalog, generation=catalog.generation + 1, covered=covered,
                          runs=catalog.runs + (run.name,), logs=(name,))
        publish(volume, updated)
        volume.runs += (run,)
        volume.mem = {key: row for key, row in volume.mem.items() if row.seq > covered}
    prune(volume, older_logs, updated.live)
    return {"changed": True, "covered": covered, "rows": len(rows), "bytes": run.size}


def compact(volume):
    with volume.lock:
        volume.healthy()
        runs = volume.runs
        covered = volume.catalog.covered
    if len(runs) < 2:
        return {"changed": False, "inputs": len(runs), "covered": covered}
    merged = merge_runs(runs)
    run = sorted_run.write(volume.root, layout.artifact("bed"), covered, merged)
    with volume.lock:
        volume.healthy()
        catalog = volume.catalog
        updated = replace(catalog, generation=catalog.generation + 1, runs=(run.name,))
        publish(volume, updated)
        volume.runs = (run,)
    prune(volume, catalog.runs, updated.live)
    return {"changed": True, "inputs": len(runs), "covered": covered,
            "rows": len(merged), "bytes": run.size, "input_bytes": sum(item.size for item in runs)}
