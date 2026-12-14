from druks.exceptions import DruksError


class MicrosoftError(DruksError):
    """Microsoft did not accept a request, or the client did not send one. The message names
    the request and Microsoft's answer."""
