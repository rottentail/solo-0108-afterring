from .encoding import digest
from .windows import read


FORMAT = "afterring-evidence/1"


def export(view, track, start, end):
    payload = read(view, track, start, end)
    return {"format": FORMAT, "window": payload, "sha256": digest(payload)}
