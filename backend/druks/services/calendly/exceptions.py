from druks.exceptions import DruksError


class CalendlyError(DruksError):
    """Calendly did not accept a request. The message names the request, and Calendly's
    status, error title and message, the reason of each refused parameter, and the scopes that
    the token lacks."""
