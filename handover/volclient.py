"""Small local HTTP client shared by the handover builder and investigator."""
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

REPO = Path(__file__).resolve().parents[1]
PREFIX = "/afterring/v1/"


def call(base, action, data=None, **params):
    url = base + PREFIX + action + "?" + urlencode(params)
    request = Request(url, data=json.dumps(data).encode() if data is not None else None,
                      headers={"Content-Type": "application/json"})
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        return response.code, json.load(response)


def wait_job(base, key, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        status, job = call(base, "jobs", job=key)
        if status == 200 and job.get("state") in ("done", "failed"):
            return job
        time.sleep(.003)
    raise RuntimeError("维护作业超时")


def open_copy(root, script=None, script_args=()):
    """Open a volume copy and return (process, base_url)."""
    if script:
        command = [sys.executable, "-c", script, *map(str, script_args)]
    else:
        command = [sys.executable, "-m", "afterring.server",
                   "--port", "0", "--volume", str(root)]
    process = subprocess.Popen(command, cwd=REPO, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    line = process.stdout.readline().strip()
    if not line.startswith("http://"):
        process.kill()
        raise RuntimeError(process.stderr.read())
    return process, line


def stop(process):
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    for stream in (process.stdout, process.stderr):
        try:
            stream.close()
        except Exception:
            pass
