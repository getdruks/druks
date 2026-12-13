from druks.exceptions import DruksError


class PostmarkError(DruksError):
    """Postmark did not accept a request. The message names the request, and Postmark's
    status, ErrorCode and message. ``status_code`` and ``error_code`` hold Postmark's status
    and ErrorCode, such as 422 and 406 for an inactive recipient. ``error_code`` is None when
    Postmark's answer holds no JSON."""

    def __init__(self, message: str, *, status_code: int, error_code: int | None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
