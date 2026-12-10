import fcntl

from .errors import StorageError


def acquire(root):
    root.mkdir(parents=True, exist_ok=True)
    handle = (root / "volume.lock").open("a+b")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        handle.close()
        raise StorageError("采样卷已有持有进程") from error
    return handle
