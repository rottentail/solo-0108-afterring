class RequestError(Exception):
    def __init__(self, status, code, message, **facts):
        super().__init__(message)
        self.status = status
        self.body = {"error": code, "message": message, **facts}


class StorageError(Exception):
    """The committed volume state could not be established."""
