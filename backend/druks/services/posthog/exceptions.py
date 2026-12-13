from druks.exceptions import DruksError


class PosthogError(DruksError):
    """PostHog did not accept a request. The message names the request, PostHog's status, and
    PostHog's error code and detail, or the error message of a failed asynchronous query."""
