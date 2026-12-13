from druks.exceptions import DruksError


class ZendeskError(DruksError):
    """Zendesk did not accept a request. The message names the request, the HTTP status, and
    Zendesk's error: its name, its description, and the problem of each field."""
