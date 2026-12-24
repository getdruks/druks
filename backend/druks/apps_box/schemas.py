from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel


class AnyInput(BaseModel, extra="allow"):
    """The input of a workflow whose own input class is in the apps box."""


class RunReference(BaseModel):
    kind: str
    release: str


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
