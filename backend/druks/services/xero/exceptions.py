from druks.exceptions import DruksError


class XeroError(DruksError):
    """Xero did not accept a request. The message names the request, the HTTP status, and Xero's
    error: its message, and the message of each validation error."""
