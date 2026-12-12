from .coordinates import MAX_BLOCK, number, seal_key, track_name
from .coverage import archived_to, inspect
from .errors import RequestError
from .records import Row
from .tracks import require


def boundary(get, track):
    row = get(seal_key(track))
    return row.value if row else 0


def advance(volume, data):
    name = track_name(data.get("track"))
    target = number(data.get("end"), "封存界线", 0, MAX_BLOCK)
    expected = number(data.get("expected"), "当前封存界线", 0, MAX_BLOCK)

    def prepare(seq, get):
        require(get, name)
        before = boundary(get, name)
        if before != expected or target <= before:
            raise RequestError(409, "seal_changed", "封存界线已改变或目标没有推进", sealed_to=before)
        if target - before > 512:
            raise RequestError(400, "seal_limit", "单次最多封存 512 个新块")
        coverage = inspect(get, name, before, target, archived_to(get, name))
        if coverage["missing"]:
            raise RequestError(409, "seal_gap", "区间仍有缺块", sealed_to=before, **coverage)
        return {seal_key(name): Row(seq, target)}, {"seq": seq, "track": name, "sealed_to": target}

    return volume.commit(prepare)
