from druks.exceptions import DruksError


class FalError(DruksError):
    """fal refused a call. The message omits the model input."""
