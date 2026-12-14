from druks.exceptions import DruksError


class DeepgramError(DruksError):
    """Deepgram did not accept a request. The message names the request, and Deepgram's status,
    error code, message and request ID."""
