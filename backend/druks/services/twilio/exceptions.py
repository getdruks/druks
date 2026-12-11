from druks.exceptions import DruksError


class TwilioError(DruksError):
    """Twilio did not accept a request. The message names the request and Twilio's status."""


class TwilioNotFoundError(TwilioError):
    """The Twilio account has no such resource."""
