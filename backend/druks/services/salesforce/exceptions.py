from druks.exceptions import DruksError


class SalesforceError(DruksError):
    """Salesforce did not accept a request. The message names the request, the HTTP status, and
    the code and the message of each error of Salesforce."""
