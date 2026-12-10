from pathlib import Path
import re
from uuid import uuid4


MANIFEST = "volume.arc"
ARTIFACT = re.compile(r"(?:tail|bed)-[0-9a-f]{32}\.(?:arw|ars)")
TEMP = re.compile(r"scratch-[0-9a-f]{32}\.arp")


def artifact(kind):
    suffix = {"tail": "arw", "bed": "ars"}[kind]
    return f"{kind}-{uuid4().hex}.{suffix}"


def cleanup(root: Path, live):
    removed = []
    for path in root.iterdir():
        if path.name not in live and (ARTIFACT.fullmatch(path.name) or TEMP.fullmatch(path.name)):
            path.unlink()
            removed.append(path.name)
    return sorted(removed)
