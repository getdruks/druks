from druks.exceptions import DruksError


class PostizError(DruksError):
    """Postiz did not accept a request. The message names the request, Postiz's status, and
    Postiz's error message."""
