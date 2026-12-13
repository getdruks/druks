from druks.exceptions import DruksError


class PeopleDataLabsError(DruksError):
    """People Data Labs did not accept a request, or found no match. The message names the
    request, and People Data Labs' status, error type and message. ``status_code`` holds the
    status, such as 404 when People Data Labs found no match, and 402 when the account has no
    credits left."""

    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code
