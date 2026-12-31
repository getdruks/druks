from collections.abc import Sequence

from druks.durable.exceptions import FatalError
from druks.exceptions import DruksError


class ManifestError(DruksError):
    """One or more manifest files failed the check. The message has one line for each
    problem: the file, the key, and the reason. When the lint needs a tool that is not
    installed, the message names the tool. ``other_refusals`` has the lines of the files
    that were not valid before the change that the check refused."""

    def __init__(self, message: str, other_refusals: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.other_refusals = other_refusals


class TableChangeError(DruksError):
    """Druks cannot change the table of a record to match its App file: a field changed
    its type or its link, or the rows in the table do not fit the change. The message
    names the app, the record, and the field, and says what to do."""


class TableMismatchError(DruksError):
    """The table of a record does not match its App file, so Druks does not start. The
    message names each app and each difference, and says to run ``druks init-db``."""


class StartRefusedError(DruksError):
    """Druks did not start a workflow of a file. The message gives the reason. ``needs``
    holds the empty needs when they are the reason, and is empty otherwise."""

    def __init__(self, reason: str, needs: list[str]) -> None:
        super().__init__(reason)
        self.needs = needs


class StepCheckError(DruksError):
    """``druks check manifest --step`` did not run the step, because the step, the sample,
    or the person to run it as is wrong. The message says why."""


class ServiceFileError(DruksError):
    """A request of the client of a Service file failed. When the API refused it, the
    message names the request, the HTTP status and what the API answered. When Druks did
    not reach the API, the message names the request and the kind of the error. The
    message holds no secret of the card as the client sent it."""


class StepStoppedError(DruksError):
    """A person chose Stop at a step that waited for them, so the run ends at that step.
    ``answered_by`` is the username of that person, or empty."""

    def __init__(self, answered_by: str) -> None:
        super().__init__(f"Stopped by {answered_by or 'a person'}.")
        self.answered_by = answered_by


class WatcherNotConnectedError(FatalError):
    """A poll ended because the service of its watcher is not connected."""

    code = "service_not_connected"
