from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, JsonValue


class AnyInput(BaseModel, extra="allow"):
    """The input of a workflow whose own input class is in the apps box."""


class RunReference(BaseModel):
    kind: str
    release: str


class SavedFile(BaseModel, from_attributes=True):
    """A file that core stored."""

    id: str
    name: str
    size: int
    content_type: str


class Question(BaseModel):
    """What core asks the box while it runs an instruction or a script for the body: the
    text of the ``prompt``, or what the ``output`` of the agent or of the script means."""

    op: Literal["instruction", "run"]
    name: str
    asks: Literal["prompt", "output"]
    # For the prompt: the user of the sandbox, the path there of each file of the arguments,
    # by its id, and the text of a prompt that a repository gives in place of the template.
    ssh_username: str = ""
    paths: dict[str, str] = {}
    override: str | None = None
    # For the output: what the agent gave, or the ``stdout`` and the ``stderr_end`` of the
    # script. ``files`` holds the files that core stored for an agent, by the path that the
    # agent gave. None before core stored them.
    output: JsonValue = None
    files: dict[str, SavedFile] | None = None


class StepCall(BaseModel):
    """What core sends for the next operation of a run."""

    run: RunReference
    # The type and the id of the subject. None for a run about nothing.
    subject: dict | None = None
    account_id: str
    input: dict = {}
    # When the run first started, also after a retry, and when the last run of the workflow
    # on the subject that finished did. A workflow of a file reads them. The timezone is
    # that of the account.
    started_at: AwareDatetime
    since: AwareDatetime | None = None
    timezone: ZoneInfo
    # The settings of the workflow that an operator changed, by name.
    settings: dict = {}
    # The answers of the box so far, in order. A failed step has its last ``error``.
    history: list[dict] = []
    # The body then answers it at the operation after the history, and does nothing new.
    question: Question | None = None
