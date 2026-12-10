import os
from uuid import uuid4


def sync_directory(root):
    handle = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def create(path, data=b""):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(path.parent)


def replace(path, data):
    temporary = path.parent / f"scratch-{uuid4().hex}.arp"
    create(temporary, data)
    os.replace(temporary, path)
    sync_directory(path.parent)


def append(path, data):
    with path.open("ab") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def truncate(path, size):
    with path.open("r+b") as stream:
        stream.truncate(size)
        stream.flush()
        os.fsync(stream.fileno())
