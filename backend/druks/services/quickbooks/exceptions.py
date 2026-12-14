from druks.exceptions import DruksError


class QuickbooksError(DruksError):
    """QuickBooks Online did not accept a request. The message names the request, and the
    message, the code and the detail of each error of Intuit's fault."""
