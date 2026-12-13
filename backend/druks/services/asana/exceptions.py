from druks.exceptions import DruksError


class AsanaError(DruksError):
    """Asana did not accept a request. The message names the request, and Asana's status and
    error messages."""
