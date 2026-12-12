from druks.exceptions import DruksError


class TavilyError(DruksError):
    """Tavily did not accept a request. The message names the request, and Tavily's status and
    error."""
