from druks.exceptions import DruksError


class InvalidWebhookError(DruksError):
    """Raised when a request path doesn't match any registered webhook."""


class EventNameTakenError(DruksError):
    """Raised when a second ``WebhookEvent`` class takes the name of an event that has
    a class."""
