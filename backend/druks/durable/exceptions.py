from typing import Any, ClassVar

from druks.exceptions import DruksError


class FatalError(DruksError):
    """End the run as failed on purpose: the message becomes the run's recorded
    failure reason and the raise reaches DBOS as the terminal outcome. Raise
    this for a deliberate domain stop, so a reader can tell it from a crash."""

    # Stamped onto the failed run beside the free-text reason, so read-sides can
    # recognize the domain stop without parsing its message. Empty for a crash.
    code: ClassVar[str] = ""

    # A subclass names a signal to announce itself on when the run fails, so a
    # subscriber can settle state the rolled-back body couldn't. Empty is silent.
    broadcast_topic: ClassVar[str] = ""

    @property
    def broadcast_facts(self) -> dict[str, Any]:
        # What rides that signal for the subscriber to react to.
        return {}


class WorkflowError(DruksError):
    pass


class WorkerOnlyError(DruksError):
    """A process that runs no workflow asked for what only the worker can do. A value that
    DBOS pickled needs the classes that the worker holds, and the schedules of the
    installation are the ones that the worker declares."""

    def __init__(
        self, action: str, *, instead: str = "Read a column of Druks that holds the fact."
    ) -> None:
        super().__init__(f"Only the worker {action}. This process is not the worker. {instead}")


class ContinueRefusedError(DruksError):
    """The current file of a workflow does not have what a run of it did, so no run can go on
    with that work. The text says what is missing."""


class DefinitionError(FatalError):
    """Druks cannot run a run on the version of its file that it started on: Druks does not keep
    that version any more, or this build of Druks cannot read it. The message says what to do."""

    code = "file_version_gone"


class AgentCallNotFound(DruksError):
    def __init__(self, agent_call_id: str) -> None:
        super().__init__(f"No agent call {agent_call_id}.")
        self.agent_call_id = agent_call_id


class ArtifactContentMissing(DruksError):
    """The directory of the artifact's call holds no file for it."""

    def __init__(self, artifact_id: str) -> None:
        super().__init__(f"Artifact {artifact_id} has no content in its call's directory.")
        self.artifact_id = artifact_id


class ResultNotJson(FatalError):
    """The body of a workflow returned a value that JSON cannot hold."""

    code = "result_not_json"

    def __init__(self, kind: str, reason: str) -> None:
        super().__init__(
            f"The workflow '{kind}' did its work, and it returned a value that is not JSON: "
            f"{reason}. Return None, a model, or a JSON value."
        )


class GateTimeout(FatalError):
    code = "gate_timeout"

    def __init__(self, gate: str) -> None:
        super().__init__("Nobody answered the question in time.")
        self.gate = gate


class WaitTimeout(FatalError):
    code = "wait_timeout"

    def __init__(self, topic: str) -> None:
        super().__init__(f"wait on {topic!r} timed out")
        self.topic = topic


class WaitFailed(FatalError):
    code = "wait_failed"

    def __init__(self, topic: str, failure: str) -> None:
        super().__init__(f"wait on {topic!r} failed: {failure}")
        self.topic = topic
        self.failure = failure


class SubjectlessGate(FatalError):
    def __init__(self, gate: str) -> None:
        super().__init__(
            f"gate {gate!r} would park a subjectless run that nobody watches — "
            "start the run with a subject, or override the gate's on_wait "
            "to notify someone directly"
        )
        self.gate = gate


class RunOverlapError(FatalError):
    """A start that must not overlap met the earlier run ``run_id`` of its workflow, which
    is queued or running, so it started nothing. ``link`` is the page of that run."""

    def __init__(self, run_id: str, link: str | None) -> None:
        super().__init__(
            f"An earlier run of the workflow has not finished: {link or run_id}. Wait for "
            "that run, or stop it. Then start the workflow again."
        )
        self.run_id = run_id


class ScheduleUnavailable(DruksError):
    """DBOS holds no schedule with this name, so there is nothing to trigger."""
