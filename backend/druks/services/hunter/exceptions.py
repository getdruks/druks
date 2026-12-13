from druks.exceptions import DruksError


class HunterError(DruksError):
    """Hunter did not accept a request, or answered it with no result. The message names the
    request, and Hunter's status, error id and details. ``status_code`` and ``id`` hold
    Hunter's status and the id of its first error, such as 429 and ``too_many_requests``.
    ``id`` is empty when Hunter's answer holds none."""

    def __init__(self, message: str, *, status_code: int, id: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.id = id
