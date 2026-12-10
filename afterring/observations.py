from uuid import uuid4

from .errors import RequestError


class Observations:
    def __init__(self, limit=12):
        self.views = {}
        self.limit = limit

    def open(self, view):
        if len(self.views) >= self.limit:
            raise RequestError(409, "observation_limit", "观察票已满，请先释放旧票")
        ticket = uuid4().hex
        self.views[ticket] = view
        return {"ticket": ticket, "seq": view.seq}

    def find(self, ticket):
        if not isinstance(ticket, str) or ticket not in self.views:
            raise RequestError(404, "unknown_observation", "观察票不存在或已释放")
        return self.views[ticket]

    def release(self, ticket):
        view = self.find(ticket)
        del self.views[ticket]
        return {"released": ticket, "seq": view.seq}
