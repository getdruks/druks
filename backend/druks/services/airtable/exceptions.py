from druks.exceptions import DruksError


class AirtableError(DruksError):
    """Airtable did not accept a request. The message names the request, and Airtable's status,
    error type and message."""
