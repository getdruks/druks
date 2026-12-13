from druks.exceptions import DruksError


class ReplicateError(DruksError):
    """Replicate did not accept a request. The message names the request, and Replicate's
    status and the detail of its error."""
