from dataclasses import dataclass
from types import MappingProxyType


def resolve(key, mem, runs):
    if key in mem:
        return mem[key]
    for run in reversed(runs):
        if key in run.rows:
            return run.rows[key]
    return None


def merge_runs(runs):
    latest = {}
    for run in runs:
        latest.update(run.rows)
    return {key: row for key, row in latest.items() if row.value is not None}


@dataclass(frozen=True)
class View:
    seq: int
    volume: str
    mem: object
    runs: tuple

    @classmethod
    def capture(cls, seq, volume, mem, runs):
        return cls(seq, volume, MappingProxyType(dict(mem)), runs)

    def row(self, key):
        return resolve(key, self.mem, self.runs)

    def keys(self, prefix):
        keys = {key for key in self.mem if key.startswith(prefix)}
        for run in self.runs:
            keys.update(key for key in run.rows if key.startswith(prefix))
        return sorted(keys)
