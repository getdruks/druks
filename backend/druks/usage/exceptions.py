from druks.exceptions import DruksError


class UsageWindowError(DruksError):
    """A window of usage that ends before it starts."""
