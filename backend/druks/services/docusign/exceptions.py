from druks.exceptions import DruksError


class DocusignError(DruksError):
    """Docusign did not accept a request. The message names the request, the HTTP status, and
    Docusign's error: its code and its message."""
