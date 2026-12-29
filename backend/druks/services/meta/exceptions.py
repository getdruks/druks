from druks.exceptions import DruksError


class MetaError(DruksError):
    """Meta did not accept a request of the Graph API, or a client refused an input before it
    sent one. The message of Meta's refusal names the request, and Meta's status, message and
    details."""


class MetaInvalidParameterError(MetaError):
    """Meta refused a parameter of the request (Graph API code 100)."""
