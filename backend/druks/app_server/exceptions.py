from druks.durable.exceptions import FatalError
from druks.exceptions import DruksError


class FilesRefusedError(DruksError):
    """The app server cannot load the manifest files that core sent. ``refusals`` holds one line
    for each problem."""

    def __init__(self, refusals: list[str]) -> None:
        super().__init__("\n".join(refusals))
        self.refusals = refusals


class CallRefusedError(DruksError):
    """The app server refuses a request of core. ``code`` says why to core, and ``detail`` to a
    person."""

    def __init__(self, status: int, code: str, detail: str | list[str]) -> None:
        super().__init__(str(detail))
        self.status = status
        self.code = code
        self.detail = detail


class AppsDatabaseError(DruksError):
    """The app server cannot open the apps database. The message says what a person must do."""


class SecretsRefusedError(DruksError):
    """The app server got no secrets from web at its start, so it cannot serve."""


class AppServerDownError(DruksError):
    """The app server did not answer a call. Another call can get the answer."""


class AppServerNotReachedError(AppServerDownError):
    """The app server took no call, so the call changed nothing."""


class NotInAppServerError(DruksError):
    """The code of an app used a part of Druks that the app server does not have. The message
    names the part."""


class StartUnconfirmedError(DruksError):
    """A route started a workflow that the person of the chat must confirm first. It ends the
    route, so that the route writes nothing."""


class AppRefusedError(DruksError):
    """The app server cannot run an app that Python loads. The message names the part of the
    app and says what to change."""


class StepResultError(DruksError):
    """A step returned a value that the app server cannot save as JSON and read back."""


class StepFailedError(DruksError):
    """A step raised an error that Python cannot save and load again. The message holds the
    class and the message of that error."""


class OperationFailedError(DruksError):
    """Core could not do an operation of the body, for a reason that the app server has no class of
    its own for. ``error_class`` is the name of the class in core."""

    def __init__(self, message: str, *, error_class: str, code: str) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.code = code


class RunFailedError(FatalError):
    """A ``FatalError`` that came from the other side: the end of a workflow of the app server, or
    an operation that core refused. It has the code and the signal of that error."""

    broadcast_facts: dict = {}

    # DBOS saves the error and loads it again with the message alone. Its other values then
    # come from ``__dict__``.
    def __init__(
        self,
        message: str,
        code: str = "",
        broadcast_topic: str = "",
        broadcast_facts: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.broadcast_topic = broadcast_topic
        self.broadcast_facts = broadcast_facts or {}


class InstallError(DruksError):
    """An install that changed nothing. The message says why, and what a person must do."""
