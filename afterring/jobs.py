from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from uuid import uuid4

from . import maintenance
from .errors import RequestError


class Jobs:
    def __init__(self, volume):
        self.volume = volume
        self.entries = OrderedDict()
        self.active = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="afterring-bed")

    def submit(self, kind):
        operation = {"flush": maintenance.flush, "compact": maintenance.compact}.get(kind) if isinstance(kind, str) else None
        if operation is None:
            raise RequestError(400, "invalid_job", "未知维护动作")
        with self.volume.lock:
            self.volume.healthy()
            if self.active:
                raise RequestError(409, "maintenance_busy", "已有维护作业", job=self.active)
            if len(self.entries) >= 32:
                self.entries.popitem(last=False)
            key = uuid4().hex
            self.active = key
            entry = self.entries[key] = {"job": key, "kind": kind, "state": "queued"}
            self.pool.submit(self._execute, key, operation)
            return dict(entry)

    def _execute(self, key, operation):
        start = monotonic()
        with self.volume.lock:
            self.entries[key]["state"] = "running"
        try:
            result = operation(self.volume)
            outcome = {"state": "done", "result": result}
        except Exception as error:
            with self.volume.lock:
                self.volume.fail()
            outcome = {"state": "failed", "message": str(error)}
        with self.volume.lock:
            self.entries[key].update(outcome, elapsed_ms=round((monotonic() - start) * 1000, 3))
            self.active = None

    def find(self, key):
        with self.volume.lock:
            if key not in self.entries:
                raise RequestError(404, "unknown_job", "维护作业不存在或已过期")
            return dict(self.entries[key])

    def close(self):
        self.pool.shutdown(wait=True)
