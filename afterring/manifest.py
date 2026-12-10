import re
from dataclasses import asdict, dataclass
from uuid import uuid4

from . import durable, encoding
from .errors import StorageError
from .layout import MANIFEST, artifact


@dataclass(frozen=True)
class Manifest:
    volume: str
    generation: int
    covered: int
    runs: tuple
    logs: tuple

    @property
    def live(self):
        return set(self.runs + self.logs)


def load(root):
    try:
        envelope = encoding.decode((root / MANIFEST).read_bytes())
        data = envelope["manifest"]
        if data["format"] != 1 or encoding.digest(data) != envelope["sha256"]:
            raise ValueError("清单校验失败")
        if not re.fullmatch(r"[0-9a-f]{32}", data["volume"]):
            raise ValueError("卷标无效")
        for key in ("generation", "covered"):
            if type(data[key]) is not int or data[key] < 0:
                raise ValueError("清单序号无效")
        for key, pattern in (("runs", r"bed-[0-9a-f]{32}\.ars"),
                             ("logs", r"tail-[0-9a-f]{32}\.arw")):
            names = data[key]
            if not isinstance(names, list) or len(set(names)) != len(names):
                raise ValueError("清单文件列表无效")
            if any(not re.fullmatch(pattern, name) for name in names):
                raise ValueError("文件名无效")
        if not data["logs"]:
            raise ValueError("缺少活动日志")
        return Manifest(data["volume"], data["generation"], data["covered"],
                        tuple(data["runs"]), tuple(data["logs"]))
    except (OSError, TypeError, ValueError, KeyError, RecursionError) as error:
        raise StorageError(f"无法读取卷清单：{error}") from error


def save(root, manifest):
    data = {"format": 1, **asdict(manifest)}
    durable.replace(root / MANIFEST, encoding.canonical({"manifest": data, "sha256": encoding.digest(data)}))


def initialize(root):
    log_name = artifact("tail")
    durable.create(root / log_name)
    initial = Manifest(uuid4().hex, 0, 0, (), (log_name,))
    save(root, initial)
    return initial
