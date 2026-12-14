from druks.exceptions import DruksError


class ConfluenceError(DruksError):
    """Confluence did not accept a request. The message names the request, and Confluence's
    status and the code and title of each error."""
