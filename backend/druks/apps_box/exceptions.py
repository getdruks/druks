from druks.exceptions import DruksError


class FilesRefusedError(DruksError):
    """The box cannot load the manifest files that core sent. ``refusals`` holds one line
    for each problem."""

    def __init__(self, refusals: list[str]) -> None:
        super().__init__("\n".join(refusals))
        self.refusals = refusals


class AppRefusedError(DruksError):
    """The apps box cannot run an app that Python loads. The message names the part of the
    app and says what to change."""


class StepResultError(DruksError):
    """A step returned a value that the box cannot save as JSON and read back."""


class StepFailedError(DruksError):
    """A step raised an error that Python cannot save and load again. The message holds the
    class and the message of that error."""
