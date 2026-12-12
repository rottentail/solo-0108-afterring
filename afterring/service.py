from . import evidence, ingestion, receipts, seals, status, streaming, tracks, verify, windows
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
        }
        if action in handlers:
            return handlers[action](self.volume, body)
        if action == "jobs":
            return self.jobs.submit(body.get("kind"))
        if action == "verify":
            return verify.verify(body)
        if action == "verify_stream":
            try:
                return streaming.verify(body)
            except streaming.StreamError as error:
                raise RequestError(422, "evidence_invalid", f"流式证据校验失败：{error}") from error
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
        if action not in {"tracks", "receipts", "window", "coverage", "evidence",
                          "evidence_stream"}:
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
        if action == "evidence_stream":
            if "expected_seq" in params and view.seq != params["expected_seq"]:
                raise RequestError(409, "view_changed", "窗口已变化，请刷新或固定观察票后导出")
            blob, _window = streaming.export(*args)
            return blob
        return windows.read(*args, include_samples=action == "window")

    def close(self):
        self.jobs.close()
        self.volume.close()
