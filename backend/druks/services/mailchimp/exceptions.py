from druks.exceptions import DruksError


class MailchimpError(DruksError):
    """Mailchimp did not accept a request. The message names the request, and Mailchimp's
    status, error title and detail."""
