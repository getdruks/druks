from druks.exceptions import DruksError


class CanvaError(DruksError):
    """Canva did not accept a request, or did not finish an export. The message names the
    request and its HTTP status, or the export job, and Canva's error: its code and its
    message."""
