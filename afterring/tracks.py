from .coordinates import number, track_key, track_name
from .errors import RequestError
from .records import Row


def register(volume, data):
    name = track_name(data.get("track"))
    geometry = {
        "track": name,
        "origin_us": number(data.get("origin_us"), "原点", 0, 10**12),
        "period_us": number(data.get("period_us"), "样点间隔", 1, 10**6),
        "width": number(data.get("width"), "每块样点数", 1, 64),
    }

    def prepare(seq, get):
        key = track_key(name)
        if get(key) is not None:
            raise RequestError(409, "track_exists", "采集道已登记", track=name)
        return {key: Row(seq, geometry)}, {**geometry, "seq": seq}

    return volume.commit(prepare)


def require(get, name):
    item = get(track_key(name))
    if item is None:
        raise RequestError(404, "unknown_track", "采集道尚未登记", track=name)
    return item.value


def list_tracks(view):
    return [view.row(key).value for key in view.keys("track/")]
