from druks.exceptions import DruksError


class ResendError(DruksError):
    """Resend did not accept a request. The message names the request, and Resend's status,
    error name and message. ``status_code`` and ``name`` hold Resend's status and error name,
    such as 409 and ``invalid_idempotent_request``. ``name`` is empty when Resend's answer
    holds no JSON."""

    def __init__(self, message: str, *, status_code: int, name: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.name = name
