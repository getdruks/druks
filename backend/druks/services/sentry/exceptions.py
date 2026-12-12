from druks.exceptions import DruksError


class SentryError(DruksError):
    """Sentry did not accept a request. The message names the request, Sentry's status, and
    Sentry's detail or the field that Sentry refused."""
