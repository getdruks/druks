from druks.exceptions import DruksError


class HubspotError(DruksError):
    """HubSpot did not accept a request. The message names the request, and HubSpot's status
    and message."""
