from druks.exceptions import DruksError


class DropboxError(DruksError):
    """Dropbox did not accept a request. The message names the request, and Dropbox's status
    and error summary."""
