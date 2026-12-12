from . import evidence, handoffs, ingestion, receipts, seals, status, tracks, verify, windows
from .errors import RequestError
from .jobs import Jobs
from .volume import Volume


class Service:
    def __init__(self, directory):
        self.volume = Volume(directory)
        self.jobs = Jobs(self.volume)

    def command(self, action, body):
        handlers = {
            "tracks": tracks.register, "batches": ingestion.submit, "seals": seals.advance,
            "handoffs": handoffs.claim, "acknowledgements": handoffs.acknowledge,
        }
        if action in handlers:
            return handlers[action](self.volume, body)
        if action == "jobs":
            return self.jobs.submit(body.get("kind"))
        if action == "verify":
            return verify.verify(body)
        if action == "observations":
            if "release" in body:
                return self.volume.release_observation(body["release"])
            return self.volume.open_observation()
        return None

    def query(self, action, params):
        if action == "status":
            return status.physical(self.volume, self.jobs)
        if action == "jobs":
            return self.jobs.find(params.get("job"))
        if action == "handoffs":
            view = self.volume.view(params.get("ticket"))
            return {"seq": view.seq, "handoffs": handoffs.summaries(view, params.get("track"))}
        if action == "handoff":
            view = self.volume.view(params.get("ticket"))
            record, progress = handoffs.find(view, params.get("claim"))
            return {**handoffs.plan(record, progress), "seq": view.seq,
                    "sealed_to": record["sealed_to"], "record": record,
                    "progress": progress}
        if action == "handoff-segment":
            view = self.volume.view(params.get("ticket"))
            return handoffs.read_segment(view, params.get("claim"), params.get("index"))
        if action not in {"tracks", "receipts", "window", "coverage", "evidence"}:
            return None
        view = self.volume.view(params.get("ticket"))
        if action == "tracks":
            return {"seq": view.seq, "tracks": tracks.list_tracks(view)}
        if action == "receipts":
            return receipts.get(view, params.get("batch"))
        args = (view, params.get("track"), params.get("start"), params.get("end"))
        if action == "evidence":
            if "expected_seq" in params and view.seq != params["expected_seq"]:
                raise RequestError(409, "view_changed", "窗口已变化，请刷新或固定观察票后导出")
            return evidence.export(*args)
        return windows.read(*args, include_samples=action == "window")

    def close(self):
        self.jobs.close()
        self.volume.close()
