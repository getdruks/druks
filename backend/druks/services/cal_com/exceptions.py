from druks.exceptions import DruksError


class CalComError(DruksError):
    """Cal.com did not accept a request. The message names the request, and Cal.com's status,
    error code and message."""
