from druks.exceptions import DruksError


class PipedriveError(DruksError):
    """Pipedrive did not accept a request. The message names the request, and Pipedrive's
    status and error."""
