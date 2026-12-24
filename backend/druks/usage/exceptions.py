from druks.exceptions import DruksError


class UsageDaysError(DruksError):
    """Days of usage that end before they start."""
