from druks.exceptions import DruksError


class NotionError(DruksError):
    """Notion did not accept a request. The message names the request, and Notion's status,
    error code and message."""
