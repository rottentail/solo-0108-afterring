from threading import RLock

from . import journal, recovery
from .errors import RequestError
from .layers import View, resolve
from .observations import Observations
from .ownership import acquire


class Volume:
    def __init__(self, root):
        self.root = root
        self.lock = RLock()
        self.owner = acquire(root)
        try:
            state = recovery.open_volume(root)
        except BaseException:
            self.owner.close()
            raise
        self.catalog = state.manifest
        self.runs = state.runs
        self.mem = state.mem
        self.head = state.head
        self.recovery_report = state.report
        self.observations = Observations()
        self.failed = False

    def healthy(self):
        if self.failed:
            raise RequestError(503, "restart_required", "持久状态需重新确认，请重启采样卷")

    def fail(self):
        self.failed = True

    def row(self, key):
        return resolve(key, self.mem, self.runs)

    def keys(self, prefix):
        keys = {key for key in self.mem if key.startswith(prefix)}
        for run in self.runs:
            keys.update(key for key in run.rows if key.startswith(prefix))
        return sorted(keys)

    def commit(self, prepare):
        with self.lock:
            self.healthy()
            seq = self.head + 1
            rows, result = prepare(seq, self.row)
            if not rows:
                return result
            try:
                journal.append(self.root, self.catalog.logs[-1], seq, rows)
            except OSError as error:
                self.fail()
                raise RequestError(503, "uncertain_commit", "提交结果不确定，请重启后核对回执") from error
            self.mem.update(rows)
            self.head = seq
            return result

    def view(self, ticket=None):
        with self.lock:
            self.healthy()
            if ticket is not None:
                return self.observations.find(ticket)
            return View.capture(self.head, self.catalog.volume, self.mem, self.runs)

    def open_observation(self):
        with self.lock:
            return self.observations.open(self.view())

    def release_observation(self, ticket):
        with self.lock:
            return self.observations.release(ticket)

    def close(self):
        self.owner.close()
