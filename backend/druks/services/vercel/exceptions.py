from druks.exceptions import DruksError


class VercelError(DruksError):
    """Vercel did not accept a request. The message names the request, and Vercel's status,
    error code and message."""
