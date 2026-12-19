from druks.exceptions import DruksError


class ZendeskError(DruksError):
    """Zendesk did not accept a request, or the client refused an input before it sent one.
    The message of Zendesk's refusal names the request, the HTTP status, and Zendesk's error:
    its name, its description, and the problem of each field. ``status_code`` holds the HTTP
    status of Zendesk's answer, such as 404. It is None when the client refused an input."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
