from druks.exceptions import DruksError


class MicrosoftError(DruksError):
    """Microsoft Graph did not accept a request, or the client did not send one. The message
    names the request, and Graph's status, error code and message."""
