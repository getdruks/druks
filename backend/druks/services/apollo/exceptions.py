from druks.exceptions import DruksError


class ApolloError(DruksError):
    """The client refused an input or Apollo refused a request. Only an HTTP response has a
    ``status_code``. The ``code`` comes from Apollo's ``error_details`` when available."""

    def __init__(self, message: str, *, status_code: int | None = None, code: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
