from druks.exceptions import DruksError


class ClickupError(DruksError):
    """ClickUp did not accept a request. The message names the request, and ClickUp's status,
    error code and error."""
