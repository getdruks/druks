from druks.exceptions import DruksError


class DataforseoError(DruksError):
    """DataForSEO did not accept a request or its task. The message names the request, the HTTP
    status, DataForSEO's status code and message, and the ID of a refused task."""
