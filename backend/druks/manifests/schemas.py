from datetime import date, datetime
from typing import Literal

import pydantic

from druks import ui
from druks.apps.schemas import Operation
from druks.durable.enums import RunState
from druks.durable.schemas import SubjectStatus
from druks.schemas import Schema

from .enums import FileState


class Entries(ui.TextValue):
    """The individual values of a many field, before punctuation joins them."""

    entries: list[str]
    layout: Literal["chips", "lines", "numbers"]


class WorkItem(ui.TextValue):
    """A line of an App file's work list. A short question reads its gate afresh."""

    meta: str
    state: ui.StatusValue | None = None
    detail: str = ""
    button: str = ""
    retry: str = ""
    question: str = ""
    asked_at: datetime | None = None
    primary: bool = False
    schedule: str = ""
    zone: str = ""
    next_at: datetime | None = None


class RowTitle(ui.TextValue):
    """The first cell keeps the row's description separate from work on it and below it."""

    is_title: bool = True
    thumbnail: bool = pydantic.Field(False, exclude_if=lambda value: not value)
    work: SubjectStatus | None = pydantic.Field(None, exclude_if=lambda value: not value)
    related: list[ui.StatusValue] = pydantic.Field([], exclude_if=lambda value: not value)
    button: str = pydantic.Field("", exclude_if=lambda value: not value)
    group_note: str = pydantic.Field("", exclude_if=lambda value: not value)
    group_state: ui.StatusValue | None = pydantic.Field(None, exclude_if=lambda value: not value)


class RowItem(ui.TimelineItem):
    """A calendar or timeline entry with the choice and work of its row."""

    choice: str = pydantic.Field("", exclude_if=lambda value: not value)
    meta: str = pydantic.Field("", exclude_if=lambda value: not value)
    related: list[ui.StatusValue] = pydantic.Field([], exclude_if=lambda value: not value)
    stopped: bool = pydantic.Field(False, exclude_if=lambda value: not value)


class InputOptions(Schema):
    """What the form of an operation shows for one input and the field of the page does
    not say: its limits, what a list holds, and who can connect a missing service."""

    type: str = pydantic.Field("", exclude_if=lambda value: not value)
    many: bool = pydantic.Field(False, exclude_if=lambda value: not value)
    max_length: int | None = pydantic.Field(None, exclude_if=lambda value: not value)
    max_items: int | None = pydantic.Field(None, exclude_if=lambda value: not value)
    # ast-grep-ignore: rule-2 -- A limit of zero is a limit.
    minimum: int | float | None = pydantic.Field(None, exclude_if=lambda value: value is None)
    # ast-grep-ignore: rule-2 -- A limit of zero is a limit.
    maximum: int | float | None = pydantic.Field(None, exclude_if=lambda value: value is None)
    from_row: bool = pydantic.Field(False, exclude_if=lambda value: not value)
    gone: bool = pydantic.Field(False, exclude_if=lambda value: not value)
    empty: str = pydantic.Field("", exclude_if=lambda value: not value)
    add: ui.Link | None = pydantic.Field(None, exclude_if=lambda value: not value)
    row_label: str = pydantic.Field("", exclude_if=lambda value: not value)
    columns: dict[str, "InputOptions"] = pydantic.Field({}, exclude_if=lambda value: not value)
    service: str = pydantic.Field("", exclude_if=lambda value: not value)
    install: bool = pydantic.Field(False, exclude_if=lambda value: not value)
    connect: str = pydantic.Field("", exclude_if=lambda value: not value)


class FormOptions(Schema):
    """How the shell draws the form of one operation of a page, wherever the page puts the
    control of the operation: in the header, in a menu or in an empty state. ``page``
    tells a form that needs a page of its own from one that opens over the list."""

    kind: Literal["add", "edit", "start", "remove"]
    title: str = pydantic.Field("", exclude_if=lambda value: not value)
    singular: str = pydantic.Field("", exclude_if=lambda value: not value)
    description: str = pydantic.Field("", exclude_if=lambda value: not value)
    owner: str = pydantic.Field("", exclude_if=lambda value: not value)
    after: str = pydantic.Field("", exclude_if=lambda value: not value)
    page: bool = pydantic.Field(False, exclude_if=lambda value: not value)
    need: str = pydantic.Field("", exclude_if=lambda value: not value)
    edit: ui.Link | None = pydantic.Field(None, exclude_if=lambda value: not value)
    inputs: dict[str, InputOptions] = {}


class MissingValues(Schema):
    """Visible rows omitted from a view or missing one of its numbers: how many they are,
    and the first of them."""

    message: str
    rows: list[ui.TextValue]
    total: int


class ChartOptions(Schema):
    """What the category field and the rows behind a chart tell the reader."""

    axis: Literal["name", "ordered", "time"]
    label: str
    range: str
    noun: str
    empty: str
    links: list[ui.Link | None] = []


class CalendarOptions(Schema):
    nearest: date | None = None
    label: str = ""
    choices: dict[str, int] = {}


class ListPage(ui.Page):
    """The pager names the rows even on a view with a different title.
    Refresh the page with the dock when no stream reports a
    change to Overview, to a calendar, a chart or a timeline, to the numbers of the app,
    or to a number that Druks counts over the rows of another record. On a long list, the
    board stream misses changes to rows beyond its limit. It reports no change of a listed
    row to the list of the rows that list it."""

    forms: dict[str, FormOptions] = pydantic.Field({}, exclude_if=lambda value: not value)
    overview: bool = pydantic.Field(False, exclude_if=lambda value: not value)
    chart_options: ChartOptions | None = pydantic.Field(None, exclude_if=lambda value: not value)
    calendar_options: CalendarOptions | None = pydantic.Field(
        None, exclude_if=lambda value: not value
    )
    missing_values: list[MissingValues] = pydantic.Field([], exclude_if=lambda value: not value)
    list_total: int = pydantic.Field(0, exclude_if=lambda value: not value)
    dated_total: int = pydantic.Field(0, exclude_if=lambda value: not value)
    list_sort: dict[str, str] = pydantic.Field({}, exclude_if=lambda value: not value)
    list_layout: str = pydantic.Field("", exclude_if=lambda value: not value)
    disabled_starts: dict[str, str] = pydantic.Field({}, exclude_if=lambda value: not value)
    question_count: int = pydantic.Field(0, exclude_if=lambda value: not value)
    list_plural: str = pydantic.Field("", exclude_if=lambda value: not value)
    is_refreshed_with_dock: bool = pydantic.Field(False, exclude_if=lambda value: not value)


class RecordPage(ListPage):
    """The page and its tabs share one header. The edit form uses the stored values,
    independently of where the read page places each field."""

    image: ui.FileSummary | None = pydantic.Field(None, exclude_if=lambda value: not value)
    external: ui.Link | None = pydantic.Field(None, exclude_if=lambda value: not value)
    edit_form: ui.Form | None = pydantic.Field(None, exclude_if=lambda value: not value)
    edit_aside: list[ui.Block] = pydantic.Field([], exclude_if=lambda value: not value)
    edit_boxes: list[ui.Block] = pydantic.Field([], exclude_if=lambda value: not value)
    activity_tab: str = ""
    cost: float = 0
    drawings: list[dict] = pydantic.Field([], exclude_if=lambda value: not value)
    edit_title: str = pydantic.Field("", exclude_if=lambda value: not value)
    tab_counts: dict[str, int]
    related_more: ui.Link | None = pydantic.Field(None, exclude_if=lambda value: not value)
    question_links: list[ui.Link] = []


class AddPage(ListPage):
    """The add page of a record. ``previews`` holds one entry for each field of the form
    with ``preview``: ``service``, the service of its accounts, ``field``, its name, and
    ``inputs``, the fields of the form that fill each input of the drawing. The shell draws
    each account that the person picks, from the values of the form."""

    previews: list[dict] = pydantic.Field([], exclude_if=lambda previews: not previews)


class ManifestInput(pydantic.BaseModel):
    """The input of a workflow of a manifest file."""

    model_config = pydantic.ConfigDict(serialize_by_alias=True)


class Edit(pydantic.BaseModel):
    """The body of an edit. It refuses a field that is not editable. If the edit
    dropped that field, the caller would think that the edit wrote it."""

    model_config = pydantic.ConfigDict(serialize_by_alias=True, extra="forbid")


class ListQuery(pydantic.BaseModel):
    """The query of a list. It refuses an argument that it does not name, such as a
    ``key`` for a record with no key field. If the list dropped it, the caller would read
    every row as the rows of that key."""

    model_config = pydantic.ConfigDict(extra="forbid")

    limit: int = pydantic.Field(50, ge=1, le=200, description="At most this many rows.")
    before: int | None = pydantic.Field(
        None,
        ge=1,
        description="Only the rows older than this id. Give the next_cursor of the last "
        "answer to read the next part.",
    )


class WorkflowRun(Schema):
    model_config = pydantic.ConfigDict(from_attributes=True)

    id: str
    state: RunState
    created_at: datetime
    updated_at: datetime
    failure: str | None
    # The words of the question that the run waits on.
    request_label: str | None = pydantic.Field(
        default=None, validation_alias=pydantic.AliasPath("input_request", "label")
    )
    username: str = pydantic.Field(validation_alias=pydantic.AliasPath("account", "username"))
    # The chat whose agent started the run.
    conversation_id: str | None
    # What started the run, or None when a person did.
    started_by: str | None


class WorkflowRow(Schema):
    """A workflow of the Workflows page. ``manifest`` is its Workflow file as the check read
    it, with the keys of the file. ``problems`` says why Druks refuses the file. ``question``
    is the run that waits for the answer of the caller."""

    file: str | None
    state: FileState
    problems: list[str]
    manifest: dict
    schedule: str | None
    is_paused: bool
    agent: str | None
    agent_missing: bool = pydantic.Field(False, exclude_if=lambda value: not value)
    reconnect: dict[str, str] | None
    runs: list[WorkflowRun]
    question: str | None


class WorkflowList(Schema):
    workflows: list[WorkflowRow]


class WorkflowDetail(WorkflowRow):
    """The page of one workflow. ``start`` holds the form that starts it, and is empty when
    it does not run on demand. ``inputs`` holds the value of the first input of each run
    that has one, and ``costs`` the cost of each run. ``step_files`` names the Step files
    that its steps use. ``timezone`` is the installation timezone, in which ``schedule``
    runs. The ``week_`` fields count the runs of the last 7 days."""

    start: ui.Page | None
    operations: list[Operation]
    sign_ins: dict[str, str]
    last_inputs: dict[str, pydantic.JsonValue] | None
    results: dict[str, str]
    current_steps: dict[str, str]
    step_files: list[str]
    changed_at: datetime | None
    next_runs: list[datetime]
    timezone: str
    inputs: dict[str, pydantic.JsonValue]
    costs: dict[str, float]
    # The cursor of the runs older than ``runs``. None when there are none.
    next_cursor: str | None
    week_runs: int
    week_cost: float
    week_people: int
    run_count: int
    questions: list[str]


class WorkflowRunPage(Schema):
    """Runs of a workflow older than its page shows, with what the page shows beside each
    one, as in ``WorkflowDetail``. ``next_cursor`` names the run before which the next page
    starts, and is None at the oldest run."""

    runs: list[WorkflowRun]
    inputs: dict[str, pydantic.JsonValue]
    results: dict[str, str]
    current_steps: dict[str, str]
    costs: dict[str, float]
    next_cursor: str | None


class StartedRun(Schema):
    """A run that a ``uses`` step started, or a start that Druks refused. ``item`` is the
    item of ``forEach`` that the run is for. A refused start has a ``reason`` and no run.
    A run that the caller cannot see has no ``run`` and no ``state``."""

    item: pydantic.JsonValue = None
    run: str | None = None
    state: RunState | None = None
    reason: str | None = None


class RunStep(Schema):
    """A step of a run of a manifest file. ``gave`` holds each value that the step wrote,
    by name, and ``tries`` what each try of a ``repeat`` step gave. ``error`` is the
    failure of the run, on the step that failed. ``agent_calls`` holds the id of each call
    of an agent in the step, oldest first."""

    name: str
    state: Literal[
        "finished", "skipped", "running", "waiting", "failed", "cancelled", "not_reached"
    ]
    error: str | None
    agent_calls: list[str]
    gave: dict[str, pydantic.JsonValue] = {}
    tries: list[dict[str, pydantic.JsonValue]] = []
    runs: list[StartedRun] = []


class WorkflowProblem(Schema):
    """``path`` names the key that is wrong, such as ``steps.0.run``. It is ``None`` when
    the problem is in another file or the text is no YAML."""

    path: str | None
    line: int | None
    message: str


class WorkflowCheck(Schema):
    """``step_files`` names the Step files that the steps of ``manifest`` use. ``timezone``
    is the installation timezone, in which a schedule of the file runs.
    ``replaced_watchers`` names each watcher of a service that the file replaces,
    because the file has its name or its event. A file that is not valid has
    none of them."""

    problems: list[WorkflowProblem]
    manifest: dict | None
    step_files: list[str]
    timezone: str | None = None
    replaced_watchers: list[str] = []


class ManifestText(Schema):
    """The text of an installed file, or of a watcher that comes with a service.
    ``kind`` and ``name`` are ``None`` when the text does not give them."""

    model_config = pydantic.ConfigDict(from_attributes=True)

    text: str
    kind: str | None = pydantic.Field(validation_alias="type_name")
    name: str | None
    changed_at: datetime


class WorkflowValue(Schema):
    """A value that a start or a step gives, with the keys that its entry has in a file."""

    model_config = pydantic.ConfigDict(from_attributes=True)

    name: str
    type: str | None
    many: bool = False
    optional: bool = False
    fields: list["WorkflowValue"] = pydantic.Field(default=[], exclude_if=lambda fields: not fields)
    choices: list[str] = pydantic.Field(default=[], exclude_if=lambda choices: not choices)


class WorkflowSignIn(Schema):
    """The service that a person signs in to, and each access that a step can ask for."""

    slug: str
    access: list[str]


class WorkflowWatcher(Schema):
    """The watcher that emits an event. ``file`` is its installed file, or ``None``
    when the watcher comes with its service. Only an installed file changes."""

    name: str
    file: str | None

    @pydantic.computed_field
    @property
    def is_editable(self) -> bool:
        return bool(self.file)


class WorkflowEventChoice(Schema):
    """An event that can start a workflow. ``service`` is the title of the service that it
    happens in. ``inputs`` are the values that it gives. ``sign_in`` is ``None`` when the
    event is not about one sign-in. ``schedule`` is the cron of its watcher, or ``None``
    when a webhook publishes it, and ``watcher`` is then ``None`` too."""

    service: str
    label: str | None
    inputs: list[WorkflowValue]
    sign_in: WorkflowSignIn | None
    schedule: str | None
    watcher: WorkflowWatcher | None


class SavedFile(Schema):
    """What a change of a file did. ``earlier_runs`` counts the live runs that go on with the
    version of their file that they started on."""

    file: str
    earlier_runs: int


class WatcherTarget(Schema):
    """A Workflow file or an app. The label names the workflow or record in an App file."""

    kind: Literal["App", "Workflow"]
    name: str
    label: str | None


class WatcherPoll(Schema):
    model_config = pydantic.ConfigDict(from_attributes=True)

    is_failed: bool
    failure: str | None
    failure_code: str | None
    updated_at: datetime


class WatcherRow(WorkflowWatcher):
    """A watcher of the Watchers page. ``problems`` says why Druks refuses its file. Druks
    loads a watcher when something takes its event, so a ``new`` one with no targets does
    not run. Druks polls a ``removed`` one until its next start."""

    state: FileState
    problems: list[str]
    label: str
    service: str
    schedule: str
    targets: list[WatcherTarget]
    is_paused: bool = False
    paused_by: str | None = None
    paused_at: datetime | None = None
    next_poll_at: datetime | None = None
    latest_poll: WatcherPoll | None


class MappedWorkflow(Schema):
    """A workflow inside a part of the map. ``steps`` gives the key of the part that each
    ``uses`` step runs, by the name of the step."""

    name: str
    label: str
    timezone: str
    schedule: str | None = None
    is_paused: bool = False
    record: str | None
    record_labels: dict[str, str] = {}
    schedule_label: str = ""
    runs: dict
    steps: dict[str, str]
    uses: list[str]
    live: int


class WorkflowMapPart(Schema):
    """A part of the map. ``uses`` holds the keys of the parts that it uses. ``is_idle`` is
    a watcher whose event nothing takes."""

    name: str
    title: str
    kind: str
    description: str | None
    file: str | None = None
    problems: int = 0
    reasons: list[str] = []
    icon: str | None = None
    chosen_by: str | None = None
    schedule: str | None = None
    timezone: str | None = None
    is_paused: bool = False
    uses: list[str] = []
    live: int = 0
    workflows: list[MappedWorkflow] = []
    records: dict[str, list[str]] = {}
    inputs: list[WorkflowValue] = []
    outputs: list[WorkflowValue] = []
    event: str | None = None
    is_idle: bool = False
    agent_id: str | None = None
    has_sign_in: bool = False
    is_connected: bool = False
