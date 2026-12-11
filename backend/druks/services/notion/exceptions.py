from druks.exceptions import DruksError


class NotionError(DruksError):
    """Notion did not accept a request. The message names the request, and Notion's status,
    error code and message. ``status`` is the HTTP status. ``code`` and ``request_id`` are
    Notion's, and they are empty when the answer is not Notion's error JSON, such as the page
    of a proxy in front of Notion."""

    def __init__(self, message: str, *, status: int, code: str, request_id: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.request_id = request_id


class NotionNotFoundError(NotionError):
    """Notion has no such page, block or data source for the connection. It does not exist,
    or nobody shared it with the connection."""


class NotionValidationError(NotionError):
    """Notion refused the body of a request, such as a property that the data source does not
    have. The message holds Notion's message."""


class NotionRateLimitError(NotionError):
    """Notion answered 429 to each attempt of a request. ``retry_after`` is the wait in seconds
    that the last answer asked for."""

    def __init__(
        self, message: str, *, status: int, code: str, request_id: str, retry_after: int
    ) -> None:
        super().__init__(message, status=status, code=code, request_id=request_id)
        self.retry_after = retry_after
