from datetime import datetime
from typing import Annotated, ClassVar, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Base64Bytes, BaseModel, JsonValue, StringConstraints

from druks.durable.enums import RunState
from druks.durable.schemas import SubjectStatus


class AnyInput(BaseModel, extra="allow"):
    """The input of a workflow whose own input class is in the app server."""


class RunReference(BaseModel):
    kind: str


class PackagesCall(BaseModel):
    """The Python packages of the installation, for a new app server."""

    # The tar of a repository, or nothing.
    source: Base64Bytes
    wheels: dict[Annotated[str, StringConstraints(pattern=r"^[^/\x00]+\.whl$")], Base64Bytes]
    is_resolved: bool


class AppReference(BaseModel):
    app: str
    release: str


class SavedFile(BaseModel, from_attributes=True):
    """A file that core stored."""

    id: str
    name: str
    size: int
    content_type: str


class AccountCopy(BaseModel, from_attributes=True):
    """The columns of an ``Account`` that the app server gets."""

    id: str
    username: str
    kind: str
    role: str | None
    timezone: str


class SignInCopy(BaseModel, from_attributes=True):
    """The columns of a ``VaultSecret`` that the app server gets. None of them is secret."""

    id: str
    kind: str
    audience: str
    account_id: str | None
    identity: dict
    scopes: list[str] | None
    apps: list[str]
    created_at: AwareDatetime
    updated_at: AwareDatetime
    revoked_at: AwareDatetime | None


class FileCopy(BaseModel, from_attributes=True):
    """The columns of a ``FileRecord`` that the app server gets."""

    id: str
    name: str
    size: int
    content_type: str
    app: str
    created_at: AwareDatetime
    deleted_at: AwareDatetime | None


class AgentCopy(BaseModel, from_attributes=True):
    """What the app server gets of a public ``Agent``."""

    name: str
    slug: str


class Copies(BaseModel):
    """The rows of core that a request names. The app server saves them before it does the
    request."""

    accounts: list[AccountCopy] = []
    sign_ins: list[SignInCopy] = []
    files: list[FileCopy] = []
    # For a page: when someone deleted each deleted file of the app, by the id of the file.
    deleted_files: dict[str, AwareDatetime] = {}
    # The public agents, for an app with a field of the type ``agent``. The app server does not save
    # them, because an agent can turn private before the next request.
    agents: list[AgentCopy] = []


class Question(BaseModel):
    """What core asks the app server while it runs an instruction or a script for the body: the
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
    copies: Copies
    input: dict = {}
    # When the run first started, also after a retry, and when the last run of the workflow
    # on the subject that finished did. A workflow of a file reads them. The timezone is
    # that of the account.
    started_at: AwareDatetime
    since: AwareDatetime | None = None
    timezone: ZoneInfo
    # The settings of the workflow that an operator changed, by name.
    settings: dict = {}
    # The settings of the app that an operator changed, by name. A step reads those that core
    # has now. The body outside a step reads those from the start of the run: it runs again
    # for each operation, and a new value could send it another way than its history.
    overrides: dict = {}
    first_overrides: dict = {}
    # The answers of the app server so far, in order. A failed step has its last ``error``.
    history: list[dict] = []
    # The body then answers it at the operation after the history, and does nothing new.
    question: Question | None = None


class Timer(BaseModel):
    """The timer of a row that went off."""

    row_id: int
    time: AwareDatetime
    # The account that wrote the time. None for a timer that core set at its start.
    account_id: str | None


class StartsRequest(RunReference):
    """What core sends when the ``timer`` of a row goes off, or with no timer at each tick
    of the cron of the workflow."""

    timer: Timer | None


class ApprovalRequest(RunReference):
    """What core sends when a person approves: the row, the approval field ``approves``, and
    the values of it that the question showed."""

    row_id: int
    approves: str
    shown: dict[str, JsonValue]


class SettingsRequest(BaseModel):
    """One question of core about the settings of an app or of a workflow: whether they take
    ``value`` for ``field``, or for an app the ``problems`` that ``clean()`` finds or the live
    ``choices``."""

    release: str
    # One of the two.
    app: str | None = None
    kind: str | None = None
    # The values that core has now, by name.
    overrides: dict
    asks: Literal["value", "problems", "choices"]
    field: str = ""
    value: JsonValue = None
    # Whether core saves the value. A live ``Choices`` must then list it.
    is_saving: bool = True
    # What a ``RouteRequest`` says of the caller. The answer reads and starts nothing.
    id: ClassVar[str] = ""
    account_id: ClassVar[None] = None
    copies: ClassVar[Copies] = Copies()
    refuses_starts: ClassVar[bool] = True
    needs: ClassVar[None] = None


class PollRequest(BaseModel):
    """What core sends for the next call of the ``poll`` of a Watcher file. ``answers`` holds
    the ``result`` or the ``error`` of each call before it, with the ``name`` of its method."""

    release: str
    position: JsonValue
    answers: list[dict]


class RowRun(BaseModel):
    """The run that gives a row its status, when it asks the caller or stopped."""

    run_id: str
    kind: str
    subject_type: str
    subject_id: str
    needs_answer: bool
    input_requested_at: datetime | None
    updated_at: datetime


class RowStatus(BaseModel):
    """Where the work on a row stands, when it did not finish."""

    subject_type: str
    subject_id: str
    status: SubjectStatus


class OpenQuestion(BaseModel):
    """A question of a run for the caller."""

    run_id: str
    kind: str
    subject_type: str | None
    subject_key: str | None
    since: datetime


class RecentRun(BaseModel):
    """A run that Overview lists under "Recent"."""

    id: str
    label: str
    state: RunState
    created_at: datetime


class PageNeeds(BaseModel):
    """What the page of an App file reads in the tables of core, for the caller."""

    row_runs: list[RowRun]
    row_statuses: list[RowStatus]
    questions: list[OpenQuestion]
    recent_runs: list[RecentRun]
    # The users, and the logins by service, that a form of the app offers.
    usernames: list[str]
    logins: dict[str, list[str]]


class RouteRequest(BaseModel):
    """What core sends for one route of an app, after its own gates let the caller through."""

    id: str
    release: str
    # None for the start of a Workflow file.
    app: str | None
    method: str
    # The path and the query as the caller sent them, with their percent-encoding.
    path: str
    query: str
    headers: list[tuple[str, str]]
    body: Base64Bytes
    # None for a webhook.
    account_id: str | None
    copies: Copies = Copies()
    # The settings of the app that an operator changed, by name.
    overrides: dict = {}
    # The first start then ends the route, because the person must confirm it first.
    refuses_starts: bool
    # The chat and the schedule that call the route. The app server gives them back with a start.
    caller: dict
    # For a page of an App file.
    needs: PageNeeds | None = None


class WebhookDelivery(BaseModel):
    """The fields of ``accounts.context.Delivery``."""

    provider: str
    key: str | None
    actor_id: str | None


class WebhookRequest(RouteRequest):
    """What core sends for one question about a request to the webhook ``webhook``: whose
    ``delivery`` it is and whether it is authentic, the answer of the handler, the answer to a
    ``duplicate``, or the answer to the ``address_check`` of a provider."""

    asks: Literal["delivery", "handler", "duplicate", "address_check"]
    webhook: str
    path_values: dict[str, str]
    # Core then checked the signature of the manager, and the app server checks nothing.
    is_managed: bool
    delivery: WebhookDelivery | None


class EventRequest(BaseModel):
    """What core sends to one app or one Workflow file when an event that it takes is
    published. ``id`` is the same for each try."""

    id: str
    release: str
    # One of the two.
    app: str | None
    workflow: str | None
    topic: str
    facts: dict
    account_id: str | None
    copies: Copies
    # The settings of the app that an operator changed, by name.
    overrides: dict = {}
    delivery: WebhookDelivery | None
    published_at: AwareDatetime
    # The run that published it, as ``workflows.Cause``.
    cause: dict | None
    # Its place in a row of events with no run between them.
    number: int
    # For the event of a watcher on a sign-in, as ``manifests.datastructures.EventSignIn``.
    sign_in: dict | None
    # What a ``RouteRequest`` says of the caller. An event has no caller and no chat.
    refuses_starts: ClassVar[bool] = False
    needs: ClassVar[None] = None
    caller: ClassVar[dict] = {
        "conversation_id": None,
        "schedule_id": None,
        "schedule_item": None,
    }


class SummariesRequest(RouteRequest):
    """What core sends for the board of ``subject_type``, or for one of its subjects."""

    subject_type: str
    subject_id: str | None


class RowsRequest(AppReference):
    """What core sends for the rows that items of the Inbox are about: the type and the id of
    each one."""

    account_id: str
    copies: Copies
    rows: list[tuple[str, str]]


class CountsRequest(AppReference):
    """What core sends for the numbers beside the pages of an App file."""

    account_id: str
    copies: Copies
    # The ``subject_type`` and the ``subject_id`` of each question for the account.
    waiting: list[dict[str, str | None]]
