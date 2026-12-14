from druks.exceptions import DruksError


class ElevenlabsError(DruksError):
    """ElevenLabs did not accept a request. The message names the request, and ElevenLabs'
    status, error code and message. ``status_code`` holds the status, such as 402. ``code``
    holds the error code, such as ``insufficient_credits``, and ``request_id`` the ID that
    ElevenLabs gave the request. Each of the two is empty when ElevenLabs' answer holds
    none."""

    def __init__(self, message: str, *, status_code: int, code: str, request_id: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.request_id = request_id
