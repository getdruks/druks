from druks.exceptions import DruksError


class BraveSearchError(DruksError):
    """Brave Search did not accept a request. The message names the request, and Brave's
    status, error code and detail."""
