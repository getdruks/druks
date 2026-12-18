from druks.exceptions import DruksError


class StaleAgentError(DruksError):
    """The agent changed after the form of the save was opened."""
