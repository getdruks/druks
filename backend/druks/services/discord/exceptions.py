from druks.exceptions import DruksError


class DiscordError(DruksError):
    """Discord did not accept a request. The message names the request, Discord's status, and
    Discord's error JSON as it is: its code and message, the fields of a form that it refuses,
    and the wait of a rate limit."""
