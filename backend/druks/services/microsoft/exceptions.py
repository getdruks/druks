from druks.exceptions import DruksError


class MicrosoftError(DruksError):
    """Microsoft did not accept a request, or the client did not send one. The message names
    the request and Microsoft's answer. ``status_code`` holds the HTTP status of Microsoft's
    refusal of a request that a client sent, such as 410. It is None for each other error,
    such as a next link that a client refused before it sent a request. ``code`` holds the
    most specific error code of the refusal, such as ``ErrorItemNotFound``: the code in its
    ``innerError`` when that has one. It is empty when the refusal has none."""

    def __init__(self, message: str, *, status_code: int | None = None, code: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
