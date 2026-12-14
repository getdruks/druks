from druks.exceptions import DruksError


class WordpressError(DruksError):
    """WordPress did not accept a request. The message names the request, and WordPress's
    status, error code and message."""
