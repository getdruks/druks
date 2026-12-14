from druks.exceptions import DruksError


class BrowserbaseError(DruksError):
    """Browserbase did not accept a request, or an app asked for the connect URL of a session
    that ended. The message names the request, and Browserbase's status and the body of its
    answer, or the session and its status."""
