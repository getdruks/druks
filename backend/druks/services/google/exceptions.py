from druks.exceptions import DruksError


class GoogleError(DruksError):
    """Google did not accept a request, or a client refused an input before it sent one. The
    message of Google's refusal names the request, and Google's status and message.
    ``status_code`` holds the HTTP status of Google's answer, such as 404. It is None when a
    client refused an input."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
