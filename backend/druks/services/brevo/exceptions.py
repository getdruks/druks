from druks.exceptions import DruksError


class BrevoError(DruksError):
    """Brevo did not accept a request. The message names the request, and Brevo's status,
    error code and message. ``status_code`` and ``code`` hold Brevo's status and error code,
    such as 400 and ``duplicate_parameter``. ``code`` is empty when Brevo's answer holds
    none."""

    def __init__(self, message: str, *, status_code: int, code: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
