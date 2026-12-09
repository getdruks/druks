from druks.exceptions import DruksError


class ManifestError(DruksError):
    """The check refused one or more manifest files. The message has one line for
    each refusal: the file, the key and the reason. When the lint needs a tool that is
    not installed, the message names that tool."""


class TableChangeError(DruksError):
    """Druks does not change the tables of an App file to fit the file: a field changed
    its type or its link, or the rows do not fit the change. The message names the app,
    the record and the field, and says what to do."""


class TableMismatchError(DruksError):
    """The tables of one or more App files do not match their files, so Druks does not
    start. The message names each app and each difference, and says to run
    ``druks init-db``."""


class NotStarted(DruksError):
    """A workflow of a file did not start. The message says why. ``needs`` holds its empty
    needs when they are the reason."""

    def __init__(self, reason: str, needs: list[str]) -> None:
        super().__init__(reason)
        self.needs = needs


class StepCheckError(DruksError):
    """``druks check manifest --step`` refused its step, its sample or its person, before
    the step ran. The message says why."""
