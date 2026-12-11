from druks.exceptions import DruksError


class GoogleError(DruksError):
    """Google did not accept a request. The message names the request, and Google's status
    and message."""
