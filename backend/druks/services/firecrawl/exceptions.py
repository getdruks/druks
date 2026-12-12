from druks.exceptions import DruksError


class FirecrawlError(DruksError):
    """Firecrawl did not accept a request. The message names the request, and Firecrawl's
    status and error."""
