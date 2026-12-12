from druks.exceptions import DruksError


class TallyError(DruksError):
    """Tally did not accept a request. The message names the request, and Tally's status and
    the body of its answer."""
