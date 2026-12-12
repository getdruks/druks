from druks.exceptions import DruksError


class ExaError(DruksError):
    """Exa did not accept a request. The message names the request, and Exa's status, error
    tag and message."""
