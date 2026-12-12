from druks.exceptions import DruksError


class IntercomError(DruksError):
    """Intercom did not accept a request. The message names the request, and Intercom's
    status, and the code and the message of each of its errors."""
