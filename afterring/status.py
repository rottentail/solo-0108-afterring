def physical(volume, jobs):
    with volume.lock:
        catalog = volume.catalog
        return {
            "volume": catalog.volume, "head": volume.head, "generation": catalog.generation,
            "covered": catalog.covered, "needs_restart": volume.failed,
            "active_job": jobs.active, "observations": len(volume.observations.views),
            "mem_rows": len(volume.mem), "logs": list(catalog.logs),
            "runs": [{"name": run.name, "covered": run.covered, "rows": len(run.rows), "bytes": run.size}
                     for run in volume.runs],
            "recovery": volume.recovery_report,
        }
