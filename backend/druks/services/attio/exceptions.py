from druks.exceptions import DruksError


class AttioError(DruksError):
    """Attio did not accept a request. The message names the request, and Attio's status,
    error code and message."""
