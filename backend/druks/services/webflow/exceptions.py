from druks.exceptions import DruksError


class WebflowError(DruksError):
    """Webflow did not accept a request. The message names the request, and Webflow's status,
    error code, message and details."""
