"""An error that goes from core to the app server, or back. It is no pickle: the two can run
different versions of Druks."""

from druks.durable import exceptions as durable_exceptions
from druks.exceptions import PermissionDenied
from druks.harnesses.exceptions import HarnessError, HarnessInvalidOutputError

from . import exceptions

# The errors that keep their class on the other side. A body can catch each one, and core
# gives an agent another try after an answer that does not fit.
_KEPT_ERRORS = {
    durable_exceptions.GateTimeout,
    durable_exceptions.WaitTimeout,
    durable_exceptions.WaitFailed,
    durable_exceptions.FatalError,
    PermissionDenied,
    HarnessInvalidOutputError,
}


def dump_error(error: Exception) -> dict:
    """``error`` as the other side reads it."""
    error_class = type(error)
    name = error_class.__name__
    code = ""
    # The other side does not know a subclass, such as AppAccessDenied. It gets the parent.
    for parent in reversed(error_class.__mro__):
        if parent in _KEPT_ERRORS:
            name = parent.__name__
        if parent in (
            durable_exceptions.FatalError,
            HarnessError,
            exceptions.OperationFailedError,
        ):
            code = error.code
    if error_class is exceptions.OperationFailedError:
        # It came from the other side, and goes back.
        name = error.error_class
    saved = {"class": name, "message": str(error), "code": code}
    if error_class is durable_exceptions.WaitFailed:
        saved["failure"] = error.failure
    return saved


def load_error(name: str, saved: dict) -> Exception:
    """The error of the operation ``name``, from what ``dump_error`` saved."""
    message = saved["message"]
    match saved["class"]:
        case "GateTimeout":
            return durable_exceptions.GateTimeout(name)
        case "WaitTimeout":
            return durable_exceptions.WaitTimeout(name)
        case "WaitFailed":
            return durable_exceptions.WaitFailed(name, saved["failure"])
        case "PermissionDenied":
            return PermissionDenied(message)
        case "FatalError":
            return exceptions.RunFailedError(message, code=saved["code"])
        case "HarnessInvalidOutputError":
            return HarnessInvalidOutputError(message)
        case error_class:
            return exceptions.OperationFailedError(
                message, error_class=error_class, code=saved["code"]
            )
