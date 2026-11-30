from druks.exceptions import DruksError


class InvalidWebhookError(DruksError):
    """Raised when a request path doesn't match any registered webhook."""


class UndeclaredEventError(DruksError):
    """Raised when a webhook publishes an event, or a field of one, that its
    ``events`` does not declare."""
