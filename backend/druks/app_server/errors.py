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


def load_error(operation_name: str, saved_error: dict) -> Exception:
    """The error of the operation ``operation_name``, from what ``dump_error`` saved."""
    message = saved_error["message"]
    match saved_error["class"]:
        case "GateTimeout":
            return durable_exceptions.GateTimeout(operation_name)
        case "WaitTimeout":
            return durable_exceptions.WaitTimeout(operation_name)
        case "WaitFailed":
            return durable_exceptions.WaitFailed(operation_name, saved_error["failure"])
        case "PermissionDenied":
            return PermissionDenied(message)
        case "FatalError":
            return exceptions.RunFailedError(message, code=saved_error["code"])
        case "HarnessInvalidOutputError":
            return HarnessInvalidOutputError(message)
        case error_class:
            return exceptions.OperationFailedError(
                message, error_class=error_class, code=saved_error["code"]
            )


def get_failure_reason(error: Exception) -> str:
    """Why the code of an app failed, as core shows it."""
    # ast-grep-ignore: rule-3 -- the message of another error can hold a credential.
    if isinstance(error, exceptions.NotInAppServerError):
        return str(error)
    return f"its own code raised {type(error).__name__}"
