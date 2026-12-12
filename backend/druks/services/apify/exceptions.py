from druks.exceptions import DruksError


class ApifyError(DruksError):
    """Apify did not accept a request. The message names the request, and Apify's status,
    error type and message."""
