from druks.exceptions import DruksError


class ForgejoError(DruksError):
    """Forgejo refused a request. The message names the request, Forgejo's status, and
    Forgejo's message."""
