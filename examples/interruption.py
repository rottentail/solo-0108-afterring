"""Capture independent exits at durable publication boundaries for local investigation."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

from walkthrough import Link, ROOT, batch, block, seal, track


CHILD = '''
import sys
from pathlib import Path
from time import sleep
from afterring import maintenance, server, sorted_run

phase, directory = sys.argv[1:]
sys.argv = ['afterring', '--port', '0', '--volume', directory]
marker = Path(directory).parent / (Path(directory).name + '.notice')

def hold():
    marker.touch()
    while True:
        sleep(.1)

if phase == 'before':
    original = sorted_run.write
    def capture(*args, **kwargs):
        run = original(*args, **kwargs)
        hold()
        return run
    sorted_run.write = capture
else:
    original = maintenance.prune
    def capture(*args, **kwargs):
        hold()
        return original(*args, **kwargs)
    maintenance.prune = capture

raise SystemExit(server.main())
'''


@contextmanager
def live(volume, phase):
    process = subprocess.Popen([sys.executable, "-c", CHILD, phase, str(volume)], cwd=ROOT,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        address = process.stdout.readline().strip()
        if not address.startswith("http://"):
            raise RuntimeError(process.stderr.read())
        yield Link(address)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


def capture(root, name, phase):
    volume = root / name
    marker = root / (name + ".notice")
    with live(volume, phase) as link:
        track(link)
        ack = batch(link, "anchor", [block(0, [0]*4), block(1, [8]*4)])
        seal(link, 2)
        ticket = link.call("observations", {})["ticket"]
        queued = link.call("jobs", {"kind": "flush"})
        deadline = monotonic() + 5
        while not marker.exists():
            if monotonic() > deadline:
                raise RuntimeError("未到达卷捕获边界")
            sleep(.003)
        late = batch(link, "overlapping", [block(2, [2, 3, 4, 5])])
        rec = link.window(start=0, end=4, ticket=ticket)
        assert rec["missing"] == [[2, 4]]
        job = link.call("jobs", job=queued["job"])
        assert job["state"] == "running"
        status = link.call("status")
    marker.unlink()
    observation = {"confirmed": [ack, late], "before_job_confirmed": ["anchor"],
                   "fixed_window": rec, "maintenance_view": job, "track": "coil-a", "window": [0, 4]}
    (root / (name + ".json")).write_text(json.dumps(observation, ensure_ascii=False, indent=2))
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    args.destination.mkdir(parents=True, exist_ok=False)
    for name, phase in (("basin-a", "before"), ("basin-b", "after")):
        capture(args.destination, name, phase)


if __name__ == "__main__":
    main()
