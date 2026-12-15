from druks.exceptions import DruksError


class CloudinaryError(DruksError):
    """Cloudinary did not accept a request. The message names the request, and Cloudinary's
    status and error message."""
