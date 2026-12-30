from typing import ClassVar

from druks.exceptions import DruksError


class AgentApiError(DruksError):
    # Base for the agent surface's wire errors: each subclass names its HTTP
    # status and stable code, serialized as the one {code, message, retryable}
    # response shape. Messages are authored for the caller — never tracebacks,
    # paths, or engine internals. retryable=True marks a failure the caller can
    # fix by re-reading state and retrying.
    status_code: ClassVar[int] = 400
    code: ClassVar[str] = ""
    retryable: ClassVar[bool] = False


def agent_error_responses(*errors: AgentApiError) -> dict:
    # One response per status; the first error listed for a status is the example.
    by_status: dict[int, list[AgentApiError]] = {}
    for error in errors:
        by_status.setdefault(error.status_code, []).append(error)
    return {
        status: {
            "description": ", ".join(error.code for error in grouped) + ".",
            "content": {
                "application/json": {
                    "example": {
                        "code": grouped[0].code,
                        "message": str(grouped[0]),
                        "retryable": grouped[0].retryable,
                    }
                }
            },
        }
        for status, grouped in by_status.items()
    }


def get_refusal(response) -> dict:
    """A route's refusal as the agent routes' one shape, {code, message, retryable}. A
    route of an app can answer in a shape of its own, or with no body. Its refusal then
    names the status."""
    try:
        answer = response.json()
    except ValueError:
        answer = None
    match answer:
        case {"code": str(), "message": str()}:
            return answer
        # A route can also mark a field itself, with a status of its own.
        case {"error": str(code), "detail": list(field_errors)}:
            message = "; ".join(
                f"{'.'.join(map(str, field_error['loc'][1:]))}: {field_error['msg']}"
                for field_error in field_errors
            )
            return {"code": code, "message": message, "retryable": False}
        case {"error": str(code), "detail": str(detail)}:
            return {"code": code, "message": detail, "retryable": False}
    return {
        "code": f"HTTP_{response.status_code}",
        "message": f"The route refused the request with status {response.status_code}.",
        "retryable": False,
    }


class RunNotFound(AgentApiError):
    status_code = 404
    code = "RUN_NOT_FOUND"

    def __init__(self, run_id: str) -> None:
        super().__init__(f"No run {run_id}.")


class RunNotActive(AgentApiError):
    status_code = 409
    code = "RUN_NOT_ACTIVE"

    def __init__(self, run_id: str) -> None:
        super().__init__(f"Run {run_id} already ended.")


class RunNotFailed(AgentApiError):
    status_code = 409
    code = "RUN_NOT_FAILED"

    def __init__(self, run_id: str) -> None:
        super().__init__(f"Run {run_id} did not fail.")


class FilesRemoved(AgentApiError):
    status_code = 409
    code = "FILES_REMOVED"

    def __init__(self, run_id: str) -> None:
        super().__init__(
            f"Run {run_id} cannot start again on its own version of the file: Druks does not "
            "have that version, or cannot run it any more. Continue the run on the current file, "
            "or start the workflow again."
        )


class CannotContinue(AgentApiError):
    status_code = 409
    code = "CANNOT_CONTINUE"

    def __init__(self, run_id: str, reason: str) -> None:
        super().__init__(
            f"Run {run_id} cannot continue on the current file: {reason}. Start the workflow again."
        )


class RunHasCurrentFile(AgentApiError):
    status_code = 409
    code = "RUN_HAS_CURRENT_FILE"

    def __init__(self, run_id: str) -> None:
        super().__init__(f"Run {run_id} has the current file already. Answer its question.")


class RunNotStopped(AgentApiError):
    status_code = 409
    code = "RUN_NOT_STOPPED"

    def __init__(self, run_id: str) -> None:
        super().__init__(
            f"Run {run_id} neither failed nor waits for a person. Only such a run can continue "
            "on the current file."
        )


class RunIsCalled(AgentApiError):
    status_code = 409
    code = "RUN_IS_CALLED"

    def __init__(self, run_id: str) -> None:
        super().__init__(
            f"Run {run_id} cannot continue alone, because another run started it for its result. "
            "If the other run failed, continue that one. If it still waits, answer the question "
            f"of run {run_id}, or stop the other run and start it again."
        )


class WorkflowUnavailable(AgentApiError):
    status_code = 503
    code = "APP_UNAVAILABLE"

    def __init__(self) -> None:
        super().__init__(
            "Druks cannot run this Workflow file. The log of Druks says why. Ask an operator."
        )


class ConversationDeleted(AgentApiError):
    status_code = 409
    code = "CONVERSATION_DELETED"

    def __init__(self) -> None:
        super().__init__("The conversation was deleted. Start a task from another chat.")


class RunNotLatest(AgentApiError):
    status_code = 409
    code = "RUN_NOT_LATEST"

    def __init__(self, run_id: str, latest_id: str) -> None:
        super().__init__(
            f"Run {run_id} is not the latest run of its workflow on the subject; {latest_id} is."
        )


class SubjectBusy(AgentApiError):
    status_code = 409
    code = "SUBJECT_BUSY"
    retryable = True

    def __init__(self, run_id: str) -> None:
        super().__init__(f"The subject already has active run {run_id}.")


class WorkflowBusy(AgentApiError):
    status_code = 409
    code = "WORKFLOW_BUSY"
    retryable = True

    def __init__(self, run_id: str) -> None:
        super().__init__(
            f"The workflow must not overlap, and it already has active run {run_id}. Wait "
            "for that run, or stop it. Then try again."
        )


class SubjectDeleted(AgentApiError):
    status_code = 409
    code = "SUBJECT_DELETED"

    def __init__(self) -> None:
        super().__init__(
            "What this workflow worked on is deleted. Druks did not start the workflow again."
        )


class ToolNotAvailable(AgentApiError):
    # A route dependency raises it while its tool is off. The MCP server hides the tool
    # while a precondition, a dependency with no parameters, raises it.
    status_code = 404
    code = "TOOL_NOT_AVAILABLE"

    def __init__(self, reason: str) -> None:
        super().__init__(reason)


class InvalidToolArguments(AgentApiError):
    code = "INVALID_TOOL_ARGUMENTS"

    def __init__(self, tool: str, reason: str) -> None:
        super().__init__(f"{tool}: {reason}. Call it with the arguments its input schema declares.")


class WorkerUnavailableError(DruksError):
    """``web`` has a request for the worker, and no live worker took it or finished it.
    ``state`` is where the worker stands: ``starting``, ``stopping`` or ``stopped``."""

    def __init__(self, state: str) -> None:
        self.state = state
        super().__init__(
            f"The Druks worker is {state}. Try again in a moment. If this goes on, read the log "
            "of the worker service."
        )


class VersionMismatchError(DruksError):
    """The worker runs another build of Druks than ``web``, so the two can have other routes."""

    def __init__(self) -> None:
        super().__init__(
            "The worker service runs another version of Druks than the web service. Start both "
            "from the same image."
        )
