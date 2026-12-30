import asyncio
import contextlib
import hashlib
import inspect
import json
import logging
import random
import subprocess
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial, wraps
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Literal,
    NamedTuple,
    Self,
    TypeVar,
    get_args,
    get_type_hints,
    overload,
)
from zoneinfo import ZoneInfo

import pydantic
from croniter import croniter
from dbos import (
    DBOS,
    EnqueueOptions,
    SetEnqueueOptions,
    SetWorkflowAttributes,
    SetWorkflowID,
    StepOptions,
)
from dbos import error as dbos_error
from dbos._dbos import _get_or_create_dbos_registry
from drukbox_sdk import Secret
from opentelemetry import trace
from pydantic import BaseModel, Field, create_model
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils import uuid7

from druks import ui
from druks.accounts.context import (
    current_account_id,
    current_conversation_id,
    current_delivery,
    current_schedule_id,
    current_schedule_item,
)
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.app_server.calls import current_route_call
from druks.app_server.errors import dump_error
from druks.app_server.replay import Replay, current_replay, get_app_server_call
from druks.app_server.schemas import Question, SavedFile
from druks.apps.installed import resolve_app
from druks.apps.settings import (
    coerce_setting_value,
    field_live_choices,
    validate_setting_override,
    validate_settings_declaration,
)
from druks.browser.agent_browsers import AgentBrowser
from druks.browser.enums import BrowserClient
from druks.browser.exceptions import BrowserProfileNeededError
from druks.browser.models import BrowserProfile
from druks.chat.bots.service import ask_for_answer, request_approval
from druks.chat.constants import REFUSED_FIELDS
from druks.chat.models import Conversation
from druks.chat.service import (
    check_start_confirmation,
    deliver,
    report_failure,
    report_quota_resume,
    report_quota_wait,
    report_result,
)
from druks.db import db_session
from druks.durable.activity import set_run_phase
from druks.durable.constants import (
    CALLED_INPUT_KEY,
    NOTIFICATIONS_QUEUE,
    REPLACED_FAILURE,
    RUN_QUEUE,
    STEP_CHANGED_FAILURE,
    STEP_CHANGED_WORKFLOW,
    SUBJECT_RUN_QUEUE,
    TASK_QUEUE,
    TICK_SUFFIX,
)
from druks.durable.datastructures import Subject
from druks.durable.dbos_state import workflow_status
from druks.durable.engine import (
    _step_engine,
    autocommit_session,
    bound_session,
    enqueue_in_transaction,
    get_dbos_client,
    has_schedule,
    is_dbos_initialized,
    register_schedule,
    register_task_schedule,
    register_tick,
    step_session,
)
from druks.durable.enums import AgentCallStatus, RunState, WorkflowEvent
from druks.durable.exceptions import (
    FatalError,
    GateTimeout,
    SubjectlessGate,
    WaitFailed,
    WaitTimeout,
    WorkflowError,
)
from druks.durable.models import AgentCall, Artifact, Run
from druks.durable.schemas import (
    AgentCallResponse,
    RunResponse,
    SubjectStatus,
    SubjectSummary,
    get_display_label,
)
from druks.events.models import Event
from druks.exceptions import ObjectNotFound, PermissionDenied, SessionNotBoundError
from druks.files.datastructures import File
from druks.files.exceptions import FileUnavailableError
from druks.files.models import FileRecord
from druks.harnesses.artifacts import normalize_token_usage, read_cost
from druks.harnesses.config import AgentConfig, check_billing, get_config
from druks.harnesses.constants import (
    INVALID_OUTPUT_RETRY_PROMPT,
    RETRY_PROMPT,
    USAGE_LIMIT_FILES_BACK_RETRY_PROMPT,
    USAGE_LIMIT_RETRY_PROMPT,
)
from druks.harnesses.exceptions import (
    HarnessError,
    HarnessInvalidOutputError,
    HarnessRateLimitError,
    HarnessSandboxProvisioningError,
    HarnessUsageLimitError,
    Retry,
)
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import get_provider
from druks.lessons.models import Lesson
from druks.mcp.server import current_tool_call, get_command_name, list_argument_rows
from druks.models import StoredSubject, snake_name
from druks.notifications.constants import RUN_FAILED_MESSAGE, RUN_QUOTA_WAIT_MESSAGE, STATUS_REASON
from druks.notifications.models import Notification
from druks.notifications.outbox import queue_status_send, send_notification
from druks.notifications.services import create_park_notification, get_run_card
from druks.prompts.resolver import (
    get_template,
    get_template_from_text,
    load_template,
    render_prompt,
)
from druks.registry import (
    Registry,
    get_app,
    get_app_by_module,
    get_app_name,
    get_instruction,
    get_workflow,
    iter_workflows,
    service_registry,
    workflow_registry,
)
from druks.sandbox import gate as sandbox_gate
from druks.sandbox.client import provisioning_key, sandbox_client
from druks.sandbox.constants import (
    EXEC_TIMEOUT_SECONDS,
    RIG_LEASE_MARGIN_SECONDS,
    WORKFLOW_HOST_LEASE_SECONDS,
)
from druks.sandbox.datastructures import Sandbox, SandboxSecret
from druks.sandbox.exceptions import HostGone
from druks.sandbox.models import SandboxIdentity, SecretRef
from druks.sandbox.rigs import AgentRig
from druks.sandbox.templates import get_template_id
from druks.schemas import InstructionOutput
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.services.base import Connection
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.sign_ins import list_connections, list_sign_ins
from druks.settings import get_settings
from druks.signals import is_following_event, publish
from druks.skills.models import Skill
from druks.teams.exceptions import AppAccessDenied
from druks.teams.models import Team
from druks.tracing import record_gate_wait
from druks.ui.blocks import Action, Block, Stack, iter_parts
from druks.ui.fields import PageField
from druks.usage.models import UsageScrape
from druks.user_settings.models import SettingsOverride
from druks.workspaces import RepoWorkspace, Workspace

# Authors import Workflow, Gate, step, task and the read contracts for authors from
# druks.workflows. The engine, druks.durable, stays internal.
__all__ = [
    "AgentCall",
    "AgentCallResponse",
    "AgentCallStatus",
    "FatalError",
    "Gate",
    "GateTimeout",
    "Instruction",
    "Journal",
    "OperatorReply",
    "RunResponse",
    "Subject",
    "SubjectStatus",
    "SubjectSummary",
    "WaitFailed",
    "WaitTimeout",
    "Workflow",
    "WorkflowError",
    "WorkflowEvent",
    "YesNo",
    "step",
    "task",
]

if TYPE_CHECKING:
    from jinja2 import Template

    from druks.browser.sessions import BrowserSession
    from druks.harnesses.base import Harness
    from druks.manifests.spec import Watcher, WorkflowPart, WorkflowStep
    from druks.sandbox.host import Host
    from druks.services.base import ServiceField

logger = logging.getLogger(__name__)

# A human gate can park for days. A long recv TTL still caps a park that nobody answers.
GATE_TTL_SECONDS = 14 * 24 * 60 * 60

T = TypeVar("T")
GateReply = TypeVar("GateReply", bound="Gate | dict")

# The running workflow instance. A Gate's on_wait() finds its app through it when
# the gate parks. It has no default, because Gate.wait() runs only inside a workflow,
# which sets it.
current_workflow: ContextVar["Workflow"] = ContextVar("current_workflow")


class Cause(NamedTuple):
    """The run that starts another run or publishes an event."""

    # How many runs started one another before it.
    depth: int
    # "watcher" or "workflow".
    started_by: str
    is_unattended: bool


# The run that published the event that core gives to the app server now. It has no
# ``current_workflow``, because the run itself does not go on there. Without it, each start
# counts as the first of its chain, and a chain of runs through the app server never stops.
current_cause: ContextVar[Cause | None] = ContextVar("current_cause", default=None)
# True while a @step body runs. That step already memoizes an agent run inside it. Such
# a run does not wrap itself again. Outside a step, an agent run wraps itself in a step.
_in_step: ContextVar[bool] = ContextVar("_in_step", default=False)

# A usage scrape can show an exhausted window some time after the provider refuses a call.
_QUOTA_LOOK_AGAIN_SECONDS = 5 * 60
# The end of a usage limit can move during a wait.
_QUOTA_READ_AGAIN_SECONDS = 60 * 60
# The run's account gets a notification of a wait that is longer than this.
_QUOTA_LONG_WAIT_SECONDS = 6 * 60 * 60
# Runs that one usage limit refuses at the same time must not hammer the provider.
_USAGE_FRESH_SECONDS = 60
_REAP_BEFORE_WAIT_SECONDS = 120
# The failures whose retry continues the session of the failed call, each with the prompt
# of that retry.
_CONTINUED_RETRY_PROMPTS = {
    HarnessRateLimitError.code: USAGE_LIMIT_RETRY_PROMPT,
    HarnessUsageLimitError.code: USAGE_LIMIT_RETRY_PROMPT,
    HarnessInvalidOutputError.code: INVALID_OUTPUT_RETRY_PROMPT,
}
# The archive, in the artifacts of a call that a usage limit stopped, of the files that its
# agent wrote outside the checkouts of Druks.
_WORK_ARCHIVE_FILENAME = "work.tar"
# The length of a value of an answer that does not fit, in the failure that names it.
_ANSWER_LENGTH = 80
# The topic that a run listens on while it waits for the end of a quota window. A changed
# provider or account arrives on it.
_QUOTA_TOPIC = "agents.quota"

# The workspace of the hooked agent, while its after-agent hooks run.
_hooked_workspace: ContextVar[Workspace | None] = ContextVar("_hooked_workspace", default=None)

# Identity travels with the durable arguments, separate from the body's parameters.
# A body parameter must not use these reserved names.
_ACCOUNT_INPUT_KEY = "__account_id__"
_CONVERSATION_INPUT_KEY = "__conversation_id__"
_UNATTENDED_INPUT_KEY = "__unattended__"

# The DBOS event that names what a run waits on: a topic, or the reset of its quota.
_WAITING_ON_EVENT = "waiting_on"

# Lifecycle steps do real IO: the database, Redis and the event subscribers. A transient
# failure must not become a failed run. Unlike a webhook, a lost reaction has no redelivery.
_IO_RETRIES: StepOptions = {"retries_allowed": True, "max_attempts": 5}

# A park sets the gate pair together. A resume and a failure clear it together. A run
# that ended or resumed then never keeps a stale ask.
_GATE_CLEARED = {"input_gate": None, "input_request": None}


def _get_replay(operation: str) -> Replay | None:
    """The call that the app server answers, for an ``operation`` that only core can do. None
    in web, which does the operation itself."""
    replay = current_replay.get()
    if replay and _in_step.get():
        raise WorkflowError(
            f"{operation} cannot run in a @step or in run() of an app in the app server, because "
            "Druks does it between two steps. Call it in run_multistep(), outside every @step."
        )
    return replay


async def _tell_core(operation: str, name: str, **fields) -> bool:
    """In the app server, let core do the ``operation``: at once for a body, and after the
    call for a @step and for a route. False in web, which does the operation itself."""
    replay = current_replay.get()
    if replay and not _in_step.get():
        await replay.ask_core(operation, name, **fields)
        return True
    if call := get_app_server_call():
        await call.save_action(db_session(), operation, name, **fields)
    return bool(call)


def _resolve_body_method(cls: type["Workflow"]) -> str:
    # This makes run() a @step before _wrap_steps runs. _wrap_steps then wraps it too.
    has_run = "run" in cls.__dict__
    has_multistep = "run_multistep" in cls.__dict__
    if has_run and has_multistep:
        raise WorkflowError(
            f"{cls.__name__} defines both run() and run_multistep(). A workflow defines "
            "exactly one of the two. Define run() for a single durable operation, or "
            "run_multistep() to orchestrate steps and gates."
        )
    if has_run:
        method = cls.__dict__["run"]
        if getattr(method, "_durable_step", False):
            raise WorkflowError(
                f"{cls.__name__}.run() does not take @step. The whole call is "
                "already the durable step. Remove the decorator."
            )
        step(method)
        return "run"
    if has_multistep:
        method = cls.__dict__["run_multistep"]
        if getattr(method, "_durable_step", False):
            raise WorkflowError(
                f"{cls.__name__}.run_multistep() must not be @step. Put @step on "
                "the operations that it calls. If the whole workflow is one operation, "
                "use run()."
            )
        return "run_multistep"
    raise WorkflowError(
        f"{cls.__name__} defines neither run() nor run_multistep(). Define run() for a "
        "single durable operation, or run_multistep() to orchestrate steps and gates."
    )


class _DeclaredSubject:
    """``subject = WorkItem`` on a workflow. Read from the workflow, it is the kind of thing
    that its runs are about. Read from a run, it is the one thing that the run is about."""

    def __init__(self, subject_class: "type[Subject] | type[StoredSubject] | None") -> None:
        self.subject_class = subject_class

    def __get__(self, run: "Workflow | None", owner: type):
        if run:
            # The read is live. It is not a snapshot taken at dispatch. A run that parked
            # for long then reads the current subject when it resumes. A deleted
            # subject resolves to nothing. Both branches return an awaitable, so that
            # ``await self.subject`` is the one shape.
            async def resolve():
                if "subject" in run.__dict__:
                    return run.__dict__["subject"]
                if run._subject:
                    if current_replay.get() and not _in_step.get():
                        # The app server runs the body again at each call. A row that changed
                        # would send it another way than its history.
                        raise SessionNotBoundError
                    async with bound_session():
                        return await self.subject_class.get_or_none(id=run._subject["id"])

            return resolve()
        return self.subject_class

    def __set__(self, run: "Workflow", value) -> None:
        # A test gives the run its subject directly. ``await self.subject`` then
        # resolves to it without a read.
        run.__dict__["subject"] = value


def _input_model_from_signature(
    function: Callable, *, owner: str, model_name: str
) -> type[BaseModel] | None:
    # A body's input IS its signature: plain annotated parameters, Python's native way
    # to declare inputs. The synthesized model is the wire contract. The caller
    # validates the kwargs against it and dumps them to JSON.
    #
    # The entry validates them again. The input crosses a JSONB row and a DBOS
    # checkpoint, never as a live or pickled object. A parameter without a default is
    # required. A body on a cron must give every parameter a default.
    parameters = [
        parameter
        for name, parameter in inspect.signature(function).parameters.items()
        if name != "self"
    ]
    if parameters:
        hints = get_type_hints(function)
        fields = {}
        for parameter in parameters:
            if parameter.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                raise WorkflowError(
                    f"{owner} cannot take *args or **kwargs. Declare each parameter by name."
                )
            if parameter.name not in hints:
                raise WorkflowError(
                    f"{owner} parameter {parameter.name!r} needs a type. Annotate it."
                )
            default = ... if parameter.default is inspect.Parameter.empty else parameter.default
            fields[parameter.name] = (hints[parameter.name], default)
        return create_model(model_name, **fields)


class Journal:
    """The run's working memory. Druks adds each body-level agent output and each gate
    reply. A body adds its own derived values. Subclass it for named projections.
    Declare the subclass with ``journal_class``."""

    def __init__(self) -> None:
        self._entries = []

    def add(self, entry) -> None:
        self._entries.append(entry)

    def filter(self, contract: type[T], *, after=None, **filters) -> list[T]:
        # ``after`` anchors by identity: only entries recorded after that exact entry.
        entries = self._entries
        if after:
            if positions := [i for i, entry in enumerate(entries) if entry is after]:
                entries = entries[positions[0] + 1 :]
            else:
                raise WorkflowError(
                    "after= is not an entry of this journal. Pass an entry that it holds."
                )
        return [
            entry
            for entry in entries
            if isinstance(entry, contract)
            and all(getattr(entry, name) == expected for name, expected in filters.items())
        ]

    def latest(self, contract: type[T], **filters) -> T | None:
        with contextlib.suppress(IndexError):
            return self.filter(contract, **filters)[-1]
        return


class Gate(BaseModel):
    """A typed human-in-the-loop gate. Subclass it for each park point. ``name`` pins the
    durable identity of the gate. It names the recv channel and the ``gate`` of the parked
    run on the read side. The fields are the schema of the reply.

    `wait()` parks the running workflow until `answer()` resolves it or the TTL ends.
    It then returns the validated reply. Both ends of the channel are methods of the
    class.

    Every reply carries ``answered_by``, the username of the account that answered in
    Druks. It is empty when no account answered."""

    name: ClassVar[str] = ""
    answered_by: str = ""

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if not cls.__dict__.get("name"):
            raise WorkflowError(
                f"{cls.__name__} must pin ``name``. The name is the durable identity of "
                "the gate. It names the recv channel and the gate of a parked run. Druks "
                f"never takes it from the class name. Set ``name`` on {cls.__name__}."
            )

    @classmethod
    async def on_wait(cls, workflow: "Workflow") -> None:
        """Run when the gate parks, before the run suspends. Override it to tell a person
        that the run waits for an answer. By default it does nothing."""

    @classmethod
    def _tells_on_wait(cls) -> bool:
        return cls.on_wait.__func__ is not Gate.on_wait.__func__

    @classmethod
    async def answer(
        cls,
        subject: Subject | StoredSubject,
        *,
        workflow: type["Workflow"],
        **reply,
    ) -> None:
        if "answered_by" in reply:
            raise WorkflowError(
                f"{cls.__name__}.answer() takes no answered_by. Only Druks names who "
                "answered. Leave it out."
            )
        workflow._validate_subject(subject)
        if await _tell_core(
            "answer_gate", cls.name, kind=workflow.kind, subject=subject.identity, reply=reply
        ):
            return
        await workflow._answer_gate(db_session(), subject.identity, cls.name, reply)

    @classmethod
    async def wait(
        cls, *, input_request: dict | None = None, ttl_seconds: float = GATE_TTL_SECONDS
    ) -> Self:
        """Park the running workflow until an answer to its gate comes. Return the
        answer. ``input_request`` is the ask: a dict with at least a ``label`` and a
        ``presentation``. The run keeps it beside ``input_gate`` until it resumes. An app
        declares the ask here, beside ``on_wait``, not when the dashboard reads it."""
        workflow = current_workflow.get()
        if not (workflow._subject or input_request or cls._tells_on_wait()):
            # With no subject, the park shows on no feed. With no ask to tell a person of,
            # nobody ever sees it. Fail loudly. Do not park unseen for the whole TTL.
            raise SubjectlessGate(cls.name)

        replay = _get_replay(f"{cls.__name__}.wait()")

        async def _on_wait() -> None:
            # on_wait is real IO. It tells a person. It gets its own checkpointed step
            # with a DB session. In the app server it can ask core for nothing.
            token = _in_step.set(bool(replay))
            try:
                async with step_session():
                    await cls.on_wait(workflow)
            finally:
                _in_step.reset(token)

        name = f"{cls.name}._on_wait"
        if replay:
            # An app can leave out the return type of its own on_wait.
            await replay.step(name, method=Gate.on_wait, run=_on_wait, retries=0)
        else:
            await DBOS.run_step_async(StepOptions(name=name), _on_wait)
        return await cls._ask(workflow, input_request, ttl_seconds=ttl_seconds)

    @classmethod
    async def _ask(
        cls, workflow: "Workflow", input_request: dict | None, *, ttl_seconds: float
    ) -> Self:
        """Park ``workflow`` on the gate and return the reply, which its journal keeps."""
        input_request = cls._prepare_ask(workflow, input_request)
        if replay := _get_replay(f"The gate {cls.name}"):
            payload = await replay.ask_core(
                "gate",
                cls.name,
                input_request=input_request,
                ttl_seconds=ttl_seconds,
                tells_on_wait=cls._tells_on_wait(),
            )
            reply = replay.read_saved(replay.position - 1, lambda: cls.model_validate(payload))
        else:
            reply = await _park(
                workflow,
                cls.name,
                input_request=input_request,
                ttl_seconds=ttl_seconds,
                tells_on_wait=cls._tells_on_wait(),
                read_reply=cls.model_validate,
            )
        workflow.journal.add(reply)
        return reply

    @classmethod
    def _prepare_ask(cls, workflow: "Workflow", input_request: dict | None) -> dict | None:
        """The ask as the run keeps it. This is the part of a park that needs the code of
        the app."""
        if not input_request or input_request.get("presentation") != "in_app":
            return input_request
        # The dashboard shows a note box only for a gate whose reply fields
        # include note. Druks fills the fields of Gate itself. No answer sends them.
        reply_fields = [name for name in cls.model_fields if name not in Gate.model_fields]
        input_request = {"questions": [], **input_request, "reply_fields": reply_fields}
        context = input_request.get("context", "")
        if stack := Stack.from_context(context):
            # A Workflow file has no app, so no action of its ask names an operation.
            operations = get_app(workflow.app).operations() if workflow.app else {}
            for app_action in iter_parts(stack.blocks, Action):
                app_action.check_operation(workflow.app, operations)
            for page_field in iter_parts(stack.blocks, PageField):
                if type(page_field).__name__ in REFUSED_FIELDS:
                    raise ValueError(
                        f"review takes no {type(page_field).__name__} in its context. Field "
                        f"{page_field.name!r} is one. A chat message that shows the review holds "
                        "no secret input and no file input. Remove the field from the review. Ask "
                        "for it on a page of the app."
                    )
            # Each action of the context gets the page where a person runs it.
            run_page = f"/runs/{workflow.workflow_id}"
            input_request["context"] = [
                block.model_dump(mode="json", by_alias=True, context={"action_url": run_page})
                for block in stack.blocks
            ]
            # An approval writes the blocks as text. A part with no text form fails here,
            # before the run parks.
            Stack.from_context(input_request["context"]).to_markdown()
        if action := cls.model_fields.get("action"):
            # A request for changes needs a note to guide the next pass, unless the ask
            # carries its own context. The context of an ``ask`` step is what the person
            # decides on, so it guides nothing. Every place that takes an answer reads this.
            is_guided = cls.name != AskReply.name and bool(stack or context and context.strip())
            input_request["controls"] = [
                {
                    "id": control,
                    "label": Run.get_control_label(input_request, control),
                    "note_required": control == "request_changes" and not is_guided,
                }
                for control in input_request.get("controls", get_args(action.annotation))
            ]
        return input_request


class OperatorReply(Gate):
    """The operator's in-app review decision. Answers and note are content for
    the next agent prompt, never control flow."""

    # One gate serves every in-app review. A run parks on one review at a time.
    name = "review"
    # The decision verbs of an in-app review. Druks owns them. A resume can then carry only
    # an action that Druks defined. An app's agent writes the plan and the questions.
    action: Literal["approve", "request_changes"]
    answers: dict[str, str] = Field(default_factory=dict)
    note: str = ""


class AskReply(Gate):
    """The reply to the questions of an ``ask`` step of a manifest file. ``answers``
    holds each answer that the person wrote, by the id of its question. ``edits`` holds
    each text of the question that the person changed before Approve, by the name of
    its field. ``changed_fields`` holds the label of each value of the approval that
    changed in the row while the question was open, by the name of its field. A text
    that the person changed is none of them. An approval with such a value is not
    valid. ``stop`` ends the run."""

    name = "ask"
    action: Literal["continue", "stop"]
    answers: dict[str, str] = Field(default_factory=dict)
    edits: dict[str, str] = Field(default_factory=dict)
    changed_fields: dict[str, str] = Field(default_factory=dict)


class AskReplyWithNote(AskReply):
    """An answer to an ``ask`` step that has ``requestChanges``. ``request_changes`` holds
    ``note``, what the person wants changed, and the run goes back to an earlier step."""

    # The gate of each ``ask`` step. Each place that reads the gate of a run sees one name.
    name = AskReply.name
    action: Literal["continue", "request_changes", "stop"]
    note: str = ""


class YesNo(Gate):
    """A built-in yes or no decision, with an optional note."""

    name = "yes_no"
    action: Literal["yes", "no"]
    note: str = ""


async def _park(
    workflow: "Workflow",
    gate: str,
    *,
    input_request: dict | None,
    ttl_seconds: float,
    tells_on_wait: bool,
    read_reply: Callable[[dict], GateReply],
) -> GateReply:
    # The shared core of a park. A park lasts days. The park reaps the warm VM. It then
    # suspends on the gate's channel until Run.resume answers it. It takes the gate by name,
    # because the class of a gate of the app server is not in web.
    await workflow._reap_run()
    is_in_app = input_request and input_request.get("presentation") == "in_app"
    if is_in_app and (approver := input_request.get("approver")):
        # The ask keeps the username as the account spells it. Each answer then
        # compares it exactly.
        input_request["approver"] = await DBOS.run_step_async(
            StepOptions(name=f"{gate}.approver"), workflow._get_approver, approver
        )
    requested_at = datetime.now(UTC)
    await _emit_run_event(
        workflow.workflow_id,
        RunState.PARKED,
        subject=workflow._subject,
        facts={
            "input_gate": gate,
            "input_request": input_request,
            "input_requested_at": requested_at,
            "input_expires_at": requested_at + timedelta(seconds=ttl_seconds),
        },
    )
    # Druks tells the person of a park with no author opt-in, unless on_wait tells them of
    # a park with no subject.
    is_told_by_druks = workflow._subject or not tells_on_wait
    if is_told_by_druks:
        await _notify_account(workflow.workflow_id, workflow._subject)
    if workflow.conversation_id:
        if is_told_by_druks and await _notify_conversation(workflow.workflow_id, workflow._subject):
            await _post_to_chat(
                workflow.workflow_id, name="chat.request_approval", post=request_approval
            )
        else:
            # The step keeps its recorded name. A parked run then replays it.
            await _post_to_chat(workflow.workflow_id, name="chat.ask_admin", post=ask_for_answer)
    payload = await DBOS.recv_async(gate, timeout_seconds=ttl_seconds)
    # ast-grep-ignore: rule-2 -- An empty reply is valid; None means the wait expired.
    if payload is None:
        raise GateTimeout(gate)
    reply = read_reply(payload)
    await _emit_run_event(
        workflow.workflow_id,
        RunState.RUNNING,
        subject=workflow._subject,
        facts={**_GATE_CLEARED, "answer_parked_at": Run.input_requested_at},
        result=reply,
    )
    return reply


async def _notify_account(workflow_id: str, subject: dict | None) -> None:
    # A run with a chat asks in that chat when the chat is active and its account can
    # answer. The person then does not get the same buttons twice. Otherwise the
    # approver gets the question, or else the run's account. So does the person of a
    # web chat that Druks made for the run: nothing else calls them to that chat. The
    # step runs also when it tells nobody, so a parked run replays its recorded steps
    # in their order.
    async def _create() -> str | None:
        async with step_session() as session:
            run = await session.get(Run, workflow_id)
            ask = run.input_request
            if not ask:
                return
            if run.conversation_id:
                conversation = await session.get(Conversation, run.conversation_id)
                if conversation.has_reader and run.is_answerable_by(conversation.account):
                    return
            if approver := ask.get("approver"):
                account_id = (await Account.get_for_username(session, approver)).id
            else:
                account_id = run.account_id
            return await create_park_notification(
                session, run, subject=subject, account_id=account_id, deep_link=run.get_link()
            )

    notification_id = await DBOS.run_step_async(
        StepOptions(name="notifications.gate_park", **_IO_RETRIES), _create
    )
    if notification_id:
        # The step memoized the row, one for each parked round. This enqueue at body level
        # is the deterministic child-start of DBOS. A replayed park then never sends twice.
        await DBOS.enqueue_workflow_async(NOTIFICATIONS_QUEUE, send_notification, notification_id)


async def _notify_conversation(workflow_id: str, subject: dict | None) -> bool:
    # A chat whose channel shows buttons gets an in-app ask's buttons in its thread.
    async def _create() -> str | None:
        async with step_session() as session:
            run = await session.get(Run, workflow_id)
            if run.conversation_id:
                conversation = await session.get(Conversation, run.conversation_id)
                channel = conversation.channel
                ask = run.input_request or {}
                # The buttons answer as the chat's account. The chat gets none when only
                # another account can answer.
                if (
                    conversation.is_active
                    and channel
                    and channel.has_buttons
                    and ask.get("presentation") == "in_app"
                    and run.is_answerable_by(conversation.account)
                ):
                    return await create_park_notification(
                        session,
                        run,
                        subject=subject,
                        conversation_id=conversation.id,
                        deep_link=run.get_link(),
                    )

    notification_id = await DBOS.run_step_async(
        StepOptions(name="notifications.chat_park", **_IO_RETRIES), _create
    )
    if notification_id:
        await DBOS.enqueue_workflow_async(NOTIFICATIONS_QUEUE, send_notification, notification_id)
    return bool(notification_id)


async def _notify_failure(workflow_id: str, subject: dict | None, failure: str) -> None:
    notification_id = await DBOS.run_step_async(
        StepOptions(name="notifications.run_failed", **_IO_RETRIES),
        _create_failure_notification,
        workflow_id,
        subject,
        failure,
    )
    if notification_id:
        await DBOS.enqueue_workflow_async(NOTIFICATIONS_QUEUE, send_notification, notification_id)


async def _create_failure_notification(
    workflow_id: str, subject: dict | None, failure: str
) -> str | None:
    async with step_session() as session:
        run = await session.get(Run, workflow_id)
        # The step reads the conversation when it runs. A run whose chat is still active
        # reported the failure there. Nobody reads the chat when a schedule starts the run,
        # and nothing calls a person to a web chat that Druks made for the run. So such a
        # failure also goes where the account's notifications go.
        if run.conversation_id and not run.schedule_id:
            conversation = await session.get(Conversation, run.conversation_id)
            if conversation.has_reader:
                return
        if subject and run.workflow._tells_a_failure_once:
            newest = await Run.list_for_subject(
                session, subject["type"], str(subject["id"]), run.kind, limit=2
            )
            if newest[0].id == run.id and newest[1:] and newest[1].state == RunState.FAILED:
                return
        blocks = [await get_run_card(run), ui.Markdown(RUN_FAILED_MESSAGE.format(failure=failure))]
        notification = await Notification.create(
            session,
            account_id=run.account_id,
            reason="run.failed",
            body=ui.Stack(blocks).to_markdown(),
            blocks=[block.model_dump(mode="json", by_alias=True) for block in blocks],
            subject=subject,
            run_id=run.id,
            deep_link=run.get_link(),
        )
        return notification.id


async def _notify_quota_wait(workflow_id: str, subject: dict | None, resumes_at: datetime) -> None:
    notification_id = await DBOS.run_step_async(
        StepOptions(name="notifications.quota_wait", **_IO_RETRIES),
        _create_quota_wait_notification,
        workflow_id,
        subject,
        resumes_at,
    )
    if notification_id:
        await DBOS.enqueue_workflow_async(NOTIFICATIONS_QUEUE, send_notification, notification_id)


async def _create_quota_wait_notification(
    workflow_id: str, subject: dict | None, resumes_at: datetime
) -> str | None:
    async with step_session() as session:
        run = await session.get(Run, workflow_id)
        # A run whose chat is still active reported the wait there. Nobody reads the chat
        # when a schedule starts the run, or a web chat that Druks made for the run.
        if run.conversation_id and not run.schedule_id:
            conversation = await session.get(Conversation, run.conversation_id)
            if conversation.has_reader:
                return
        local_time = resumes_at.astimezone(ZoneInfo(run.account.local_timezone))
        blocks = [
            await get_run_card(run),
            ui.Markdown(RUN_QUOTA_WAIT_MESSAGE.format(resumes_at=local_time)),
        ]
        notification = await Notification.create(
            session,
            account_id=run.account_id,
            reason="run.quota_wait",
            body=ui.Stack(blocks).to_markdown(),
            blocks=[block.model_dump(mode="json", by_alias=True) for block in blocks],
            subject=subject,
            run_id=run.id,
            deep_link=run.get_link(),
        )
        return notification.id


async def _replace_status(workflow_id: str, subject: dict | None, stack: Stack) -> None:
    async with step_session() as session:
        run = await session.get(Run, workflow_id)
        if status := await Notification.get_status(session, run.id):
            await status.replace(stack, run=run)
        else:
            account_id = None
            # A run with no chat reports where its account's notifications go.
            if not run.conversation_id:
                account_id = run.account_id
            status = await Notification.create(
                session,
                conversation_id=run.conversation_id,
                account_id=account_id,
                reason=STATUS_REASON,
                body=stack.to_markdown(),
                blocks=[block.model_dump(mode="json", by_alias=True) for block in stack.blocks],
                subject=subject,
                run_id=run.id,
                deep_link=run.get_link(),
            )
        await queue_status_send(status)


async def _post_to_chat(workflow_id: str, name: str, post: Callable) -> None:
    # A run with a chat answers through chat. When post() returns the conversation, the
    # conversation's agent takes its message from there.
    async def _post() -> str | None:
        async with step_session() as session:
            run = await session.get(Run, workflow_id)
            if run.conversation_id:
                return await post(session, run)

    conversation_id = await DBOS.run_step_async(StepOptions(name=name, **_IO_RETRIES), _post)
    if conversation_id:
        # The start is at body level. A replay then never starts it twice.
        await DBOS.start_workflow_async(deliver, conversation_id)


def step(method: Callable | None = None, *, name: str | None = None, retries: int = 0) -> Callable:
    """Mark a helper method of ``run_multistep()`` as a durable step. Druks memoizes its
    return, which a replay reuses. An interrupted step can run again. `name=` pins the
    durable name of the step, independent of the name of the method. `retries=` sets the
    retries after the first attempt. A ``FatalError`` gets none: it ends the step at once.
    A leading `_` is only Python privacy."""

    def stamp(function: Callable) -> Callable:
        function._durable_step = True  # type: ignore[attr-defined]
        function._step_name = name  # type: ignore[attr-defined]
        function._step_retries = retries  # type: ignore[attr-defined]
        return function

    return stamp(method) if method else stamp


class _Task:
    def __init__(
        self,
        function: Callable[..., Awaitable],
        *,
        every: str | None,
        retries: int,
    ) -> None:
        self._function = function
        self.module = function.__module__
        try:
            app = get_app_name(function.__module__)
        except LookupError:
            raise WorkflowError(
                f"{function.__module__} declares task {function.__name__} outside every "
                "app package. Declare it in a module of the app's package. Import that "
                "module after the App class."
            ) from None
        self.name = f"{app}.{function.__name__}"
        self._retries = retries
        self._input_model = _input_model_from_signature(
            function, owner=f"task {self.name}", model_name=f"{function.__name__}_input"
        )
        self._scheduled_entry: Callable | None = None

        # DBOS only warns on a duplicate durable name. It keeps the last registration. An
        # enqueue then runs the other body, with no error. DBOS knows no workflow class
        # before launch(), so the registry of Druks answers for those.
        if get_workflow(self.name) or self.name in _get_or_create_dbos_registry().workflow_info_map:
            raise WorkflowError(
                f"task {self.name} shares its durable name with a registered workflow "
                "or task. Two capabilities cannot share a durable identity. Rename one."
            )
        if every and self._input_model:
            required_fields = [
                name
                for name, field in self._input_model.model_fields.items()
                if field.is_required()
            ]
            if required_fields:
                raise WorkflowError(
                    f"task {self.name} requires {required_fields}. A scheduled task fires "
                    "with no arguments. Give each parameter a default."
                )

        @DBOS.workflow(name=self.name)
        async def _entry(input_: dict) -> None:
            await self._run(input_)

        self._entry = _entry

        if every:

            @DBOS.workflow(name=f"{self.name}{TICK_SUFFIX}")
            async def _scheduled_entry(
                _scheduled_at: datetime, _context: dict | None = None
            ) -> None:
                await self._run({})

            self._scheduled_entry = _scheduled_entry
            register_task_schedule(f"{self.name}{TICK_SUFFIX}", cron=every, entry=_scheduled_entry)

    async def enqueue(self, **input_) -> None:
        if _in_step.get():
            raise WorkflowError(
                "enqueue() cannot run inside a @step, because a retried step enqueues the "
                "task again. Call it in the workflow body."
            )
        arguments = {}
        if self._input_model:
            arguments = self._input_model.model_validate(input_).model_dump(mode="json")
        elif input_:
            raise WorkflowError(
                f"task {self.name} takes no input. Call enqueue() with no arguments."
            )
        if DBOS.workflow_id:
            # Inside a workflow, DBOS records the enqueue as a child of the workflow. A
            # replay then does not enqueue the task again.
            await DBOS.enqueue_workflow_async(TASK_QUEUE, self._entry, arguments)
        else:
            # Elsewhere the task enters the queue in the caller's transaction. A rollback
            # then enqueues nothing.
            options: EnqueueOptions = {
                "workflow_name": self.name,
                "queue_name": TASK_QUEUE,
                "workflow_id": str(uuid7()),
            }
            async with bound_session() as session:
                await enqueue_in_transaction(session, options, arguments)

    async def _run(self, input_: dict) -> None:
        kwargs = {}
        if self._input_model:
            kwargs = dict(self._input_model.model_validate(input_))

        async def _do() -> None:
            async with step_session():
                await self._function(**kwargs)

        await DBOS.run_step_async(
            StepOptions(
                name=self.name,
                retries_allowed=self._retries > 0,
                max_attempts=self._retries + 1,
            ),
            _do,
        )


@overload
def task(
    function: Callable[..., Awaitable],
    *,
    every: str | None = None,
    retries: int = 0,
) -> _Task: ...


@overload
def task(
    function: None = None,
    *,
    every: str | None = None,
    retries: int = 0,
) -> Callable[[Callable[..., Awaitable]], _Task]: ...


def task(
    function: Callable[..., Awaitable] | None = None,
    *,
    every: str | None = None,
    retries: int = 0,
) -> _Task | Callable[[Callable[..., Awaitable]], _Task]:
    """Make an async function a durable background task. ``every=`` adds a UTC cron.
    ``retries=`` sets the retries after the first attempt."""

    def decorate(declared: Callable[..., Awaitable]) -> _Task:
        return _Task(declared, every=every, retries=retries)

    return decorate(function) if function else decorate


async def _emit_run_event(
    workflow_id: str,
    state: RunState,
    *,
    subject: dict | None,
    facts: dict | None = None,
    result=None,
) -> None:
    # The facts and the event commit in one memoized step. The facts are the gate, the ask
    # and the failure. DBOS owns the state. The signal publishes in a second step, so that
    # a subscriber that raises cannot roll back the record.
    #
    # A publish is at-least-once. It can occur before DBOS commits the terminal status.
    # Subscribers stay idempotent. They read the payload, never the derived Run.state.
    # ``subject`` comes from the arguments of the workflow. A replay then stamps the
    # same routing every time.
    left_gate: tuple[str, datetime] | None = None

    async def _transition() -> dict | None:
        nonlocal left_gate
        async with step_session() as session:
            run = await session.get(Run, workflow_id)
            # Read the key before the flush. A flush of the update unloads the computed
            # columns of the row. A read of one of them is then implicit IO.
            key = run.subject_key
            gate = run.input_gate if state == RunState.RUNNING and result else None
            answered = run.input_request if gate else None
            # A run that leaves its question closes the question's messages. A park whose
            # step runs again already finds its own gate. A park then never closes one.
            if run.input_gate and state != RunState.PARKED:
                await run.close_park_notifications()
                left_gate = (run.input_gate, run.input_requested_at)
            if facts:
                for fact, value in facts.items():
                    setattr(run, fact, value)
                await session.flush()
            # The status changes inside this step. A replay then does not change it again.
            if status := await Notification.get_status(session, workflow_id):
                await status.follow(run, state=state)
                await queue_status_send(status)
            # A framework cron with no subject is plumbing. It gets no feed entry. A routine
            # start records none either. Its signal still publishes. The Inbox lists each
            # answer, so a question and its answer are events also without a subject.
            question = run.input_request if state == RunState.PARKED else answered
            payload = {"run": run.id, "kind": run.kind}
            if question or (subject and (result or state != RunState.RUNNING)):
                payload = await _log_run_event(
                    session,
                    run,
                    state=state,
                    subject=subject,
                    key=key,
                    result=result,
                    gate=gate,
                    approves=answered.get("approves") if answered else None,
                    questions=answered.get("questions") if answered else None,
                )
            if subject:
                return {"kind": run.kind, "subject": subject, "payload": payload}

    transition = await DBOS.run_step_async(
        StepOptions(name=f"run.{state.value}", **_IO_RETRIES), _transition
    )
    # Only the execution that records the step traces the wait. A replay adds no trace.
    if left_gate:
        gate, parked_at = left_gate
        record_gate_wait(
            workflow_id, gate=gate, parked_at=parked_at, is_answered=state == RunState.RUNNING
        )

    async def _propagate() -> None:
        async with step_session():
            await publish(
                WorkflowEvent.for_state(state),
                subject=transition["subject"],
                kind=transition["kind"],
                **{name: value for name, value in transition["payload"].items() if name != "kind"},
            )

    if transition:
        await DBOS.run_step_async(
            StepOptions(name=f"run.{state.value}:propagate", **_IO_RETRIES), _propagate
        )


async def _log_run_event(
    session: AsyncSession,
    run: Run,
    state: RunState,
    subject: dict | None,
    key: str | None,
    result=None,
    gate: str | None = None,
    approves: str | None = None,
    questions: list[dict] | None = None,
) -> dict:
    # One event for each recorded transition: the run-level granularity of the feed. It
    # reads the row that the step wrote, so that the gate and the failure are in the event
    # of the transition that set them. The finished event holds the result, so that reactions
    # read the outcome from the payload, not from artifacts.
    facts = {}
    if gate or run.input_gate:
        facts["gate"] = gate or run.input_gate
    if gate or state == RunState.PARKED:
        facts["input_requested_at"] = run.input_requested_at.isoformat()
    if state == RunState.PARKED:
        # ``get_ask`` names the document of the review. A later round can replace it.
        facts["input_request"] = await run.get_ask() if run.input_request else None
    if run.failure:
        facts["failure"] = run.failure
    if run.failure_code:
        facts["failure_code"] = run.failure_code
    # ast-grep-ignore: rule-3 -- A body can return a model, a dict, or any other value.
    if isinstance(result, BaseModel):
        facts["result"] = result.model_dump(mode="json")
    elif isinstance(result, dict):  # ast-grep-ignore: rule-3
        facts["result"] = result
    payload = {"run": run.id, "kind": run.kind, **facts}
    # The question is another event, so the answer keeps the approval that it asked for and
    # the questions that it answers. Only the feed reads them, so the payload of a subscriber
    # does not hold them.
    if approves:
        facts["approves"] = approves
    if questions:
        facts["questions"] = questions
    await Event.emit(
        session,
        type=WorkflowEvent.for_state(state),
        subject=subject,
        key=key,
        run=run.id,
        kind=run.kind,
        facts=facts,
        # A question without a row has no entry in the app's Activity.
        app=run.app if subject else None,
    )
    return payload


async def _broadcast_fatal(error: FatalError) -> None:
    # A fatal error that names a topic announces itself after Druks records the run as
    # failed. A subscriber can then repair the state that the rolled-back body left.

    async def _fan_out() -> None:
        async with step_session():
            await publish(error.broadcast_topic, **error.broadcast_facts)

    await DBOS.run_step_async(StepOptions(name=error.broadcast_topic, **_IO_RETRIES), _fan_out)


async def _record_failure(
    workflow_id: str,
    *,
    subject: dict | None,
    conversation_id: str | None,
    failure: str,
    code: str,
) -> None:
    facts = {**_GATE_CLEARED, "failure": failure, "failure_code": code}
    await _emit_run_event(workflow_id, RunState.FAILED, subject=subject, facts=facts)
    if conversation_id:
        post = partial(report_failure, failure=failure)
        await _post_to_chat(workflow_id, name="chat.report_failure", post=post)
    await _notify_failure(workflow_id, subject=subject, failure=failure)


@DBOS.workflow(name=STEP_CHANGED_WORKFLOW)
async def record_step_change(run_id: str) -> None:
    """Record the failure of a run whose replay met a step that the code of its workflow
    no longer has at that place. ``Run.record_step_change`` queues it by name."""
    step_change = await DBOS.run_step_async(
        StepOptions(name="run.step_changed", **_IO_RETRIES), _read_step_change, run_id
    )
    await _record_failure(
        run_id,
        subject=step_change["subject"],
        conversation_id=step_change["conversation_id"],
        failure=step_change["failure"],
        code="",
    )


async def _read_step_change(run_id: str) -> dict:
    async with step_session() as session:
        run = await session.get(Run, run_id)
        _, _, expected, recorded = (await run.get_step_change()).inputs
        return {
            "subject": await run.get_subject(),
            "conversation_id": run.conversation_id,
            "failure": STEP_CHANGED_FAILURE.format(recorded=recorded, expected=expected),
        }


async def _execute_run(
    workflow_id: str,
    kind: str,
    subject: dict | None,
    account_id: str,
    body: Callable,
):
    # This creates the row. It then runs the body between its running event and its
    # finished or failed event. The create is idempotent. A scheduled run with no start()
    # makes its row here.
    #
    # Every failure raises again, so that DBOS records the terminal ERROR that the
    # derived state reads. An operator cancel already carries its own reason and
    # terminal status. Druks raises it again as it is.
    #
    # The body of a run that no chat started can make its conversation, so each read of
    # the conversation is from the instance.
    workflow = current_workflow.get()
    async with step_session() as session:
        await Run.create_row(
            session,
            workflow_id=workflow_id,
            kind=kind,
            account_id=account_id,
            conversation_id=workflow.conversation_id,
        )

    async def record_failed(error: BaseException, code: str) -> None:
        # DBOS records no exception on the workflow's span.
        span = trace.get_current_span()
        span.record_exception(error)
        if code:
            span.set_attribute("druks.failure_code", code)
        await _record_failure(
            workflow_id,
            subject=subject,
            conversation_id=workflow.conversation_id,
            failure=str(error),
            code=code,
        )

    await _emit_run_event(workflow_id, RunState.RUNNING, subject=subject)
    try:
        result = await body()
    except (
        dbos_error.DBOSAwaitedWorkflowCancelledError,
        dbos_error.DBOSWorkflowCancelledError,
    ):
        raise
    # A replay that meets a step it did not record there records nothing: a step that it
    # runs can meet the same mismatch. record_step_change records it from outside. A
    # parent gets the mismatch of a run that it waited for, and its own steps still fit.
    except dbos_error.DBOSUnexpectedStepError as error:
        if error.inputs[0] != workflow_id:
            await record_failed(error, code="")
        raise
    except FatalError as error:
        await record_failed(error, code=error.code)
        if error.broadcast_topic:
            await _broadcast_fatal(error)
        raise
    except HarnessError as error:
        await record_failed(error, code=error.code)
        raise
    except Exception as error:
        await record_failed(error, code="")
        raise
    await _emit_run_event(workflow_id, RunState.FINISHED, subject=subject, result=result)
    if workflow.conversation_id:
        post = partial(report_result, result=result)
        await _post_to_chat(workflow_id, name="chat.report_result", post=post)
    return result


def _check_secrets(secrets: "tuple[ServiceField | SandboxSecret, ...]") -> None:
    """Refuse a secret in ``secrets=`` that no sandbox holds."""
    for secret in secrets:
        if type(secret) is SandboxSecret:
            if not secret.host:
                raise TypeError(
                    f"The secret {secret.name!r} has no host, so the sandbox has no host to "
                    "send it to. Set `host` on the SandboxSecret."
                )
            continue
        declared = f"{secret.service.__name__}.fields.{secret.name}"
        if not secret.is_secret:
            raise TypeError(
                f"{declared} is not a secret field. No sandbox holds it. Remove it from secrets=."
            )
        if not secret.service.host:
            raise TypeError(
                f"{declared} goes to a sandbox. {secret.service.__name__} must declare "
                "`host`, the one host that the sandbox can send the secret to. Set `host` on "
                f"{secret.service.__name__}."
            )
        if secret.service.secret_kind != SecretKind.STATIC:
            raise TypeError(
                f"{declared} belongs to an App key, which issues tokens. No sandbox holds "
                "it. Remove it from secrets=."
            )


async def _get_secret_refs(
    secrets: "tuple[ServiceField | SandboxSecret, ...]",
) -> tuple[list[SecretRef], dict[str, str]]:
    """What a box gets for the secrets of one call: the entry of each secret, and each
    fact of the card of a ``ServiceField`` as the variable ``<SLUG>_<FIELD>``. A fact is a
    field of the card that is not a secret. A ``SandboxSecret`` is its own entry, as the
    secrets of a workspace are. ``ServiceNotConnectedError`` when a card does not hold the
    secret."""
    refs = []
    env = {}
    # A box holds one entry under a name, so a secret that is named twice is one entry.
    for secret in dict.fromkeys(secrets):
        if type(secret) is SandboxSecret:
            refs.append(SecretRef.from_secret(secret))
            continue
        service = secret.service
        card = await service.get()
        if secret.name not in card.secrets:
            raise ServiceNotConnectedError(
                service.slug,
                f"The card of {service.slug} has no '{secret.name}'. Enter it in Settings → "
                "Connections.",
            )
        refs.append(
            SecretRef(name=secret.secret_name, secret_id=card.id, host=await service.get_host())
        )
        for name, fact in vars(service.fields).items():
            if not fact.is_secret and name in card.identity:
                env[f"{service.slug}_{name}".upper()] = str(card.identity[name])
    return refs, env


class Workflow:
    kind: ClassVar[str] = ""
    # The app that declares this workflow. It is class identity. Druks resolves it from the
    # package registrations of the loader at definition time. It namespaces ``kind``. No
    # run supplies it or stores it. The workflow of a Workflow file or a Watcher file
    # declares None: it belongs to the installation, and its kind is the name of the file.
    app: ClassVar[str | None] = None
    # The workflow of the manifest file that declares this class. None for a class of Python
    # and for the workflow of a Watcher file.
    manifest: ClassVar["WorkflowPart | None"] = None
    # The Watcher file that declares this class. None for every other workflow.
    watcher: ClassVar["Watcher | None"] = None
    # What this workflow's runs are about, written ``subject = WorkItem`` on the
    # subclass. None for a workflow about nothing, which declares no subject.
    subject = _DeclaredSubject(None)
    # A cron string here makes the workflow register a schedule too. The schedule fires
    # dispatch() on that cadence if the class declares one. That policy starts the real
    # run with a subject. If the class declares no dispatch(), the schedule fires run()
    # with no subject: a framework cron.
    every: ClassVar[str | None] = None
    # The launch policy of the workflow: a classmethod that calls start(). None for a
    # workflow that declares none.
    dispatch: ClassVar[Callable | None] = None
    # True holds one warm VM across the agent calls of the run. Druks releases it at gate
    # parks and sleeps. False gives each call a new VM.
    steps_reuse_sandbox: ClassVar[bool] = False
    # The sandbox that this workflow's agents run in. Druks runs the agent toolchain before
    # its setup. A workflow that declares none gets the toolchain alone.
    sandbox: ClassVar[Sandbox] = Sandbox(
        setup="toolchain", script="# The agent toolchain alone.\n", install_toolchain=True
    )
    # The Workspace subclass that agents run in. An app sets it. The default is the bare VM.
    workspace_class: ClassVar[type[Workspace]] = Workspace
    # The Journal subclass that the run keeps. An app sets it for named projections.
    journal_class: ClassVar[type[Journal]] = Journal
    # A workflow defines exactly one of the two. run() is a single operation that Druks
    # runs as one step. run_multistep() orchestrates explicit @step calls, gates, or both.
    run: ClassVar[Callable]
    run_multistep: ClassVar[Callable]
    _entry: ClassVar[Callable]
    # Which of run() and run_multistep() this subclass defines. Druks resolves it once, at
    # class definition. _run_instance() calls it by name.
    _body_method: ClassVar[str] = "run"
    # The declared input model of the resolved body, or None for a run with no input. Each
    # instance validates it again from the wire.
    _run_input_model: ClassVar[type[BaseModel] | None] = None
    # True puts the runs of each subject in a line: one run goes, and the others wait
    # behind it. A start with no input joins a run that waits and has not begun. The loader
    # sets it for a workflow of a file with a record.
    _runs_wait_in_line: ClassVar[bool] = False
    # True tells the account of a failed run only when the run before it on the same
    # subject did not fail too. The loader sets it for a watcher, whose cron would
    # otherwise tell each failed tick of a service that is down.
    _tells_a_failure_once: ClassVar[bool] = False
    # The fingerprint of the declaration of a workflow of a file, which start() stamps on
    # each run. At start-up, Druks cancels a live run whose fingerprint is no longer that
    # of the loaded file, before DBOS can replay it. The loader sets it.
    _fingerprint: ClassVar[str] = ""
    # How many runs can be above a run on the chain of runs that started it. A start
    # refuses a run above the limit. 0 sets no limit. The loader sets it for a workflow of
    # a file.
    _max_depth: ClassVar[int] = 0
    # The type of each input that names a user, a file or a sign-in, for a workflow of a file
    # whose steps run in the app server. Core checks the users and the files at a start, and
    # sends the app server a copy of each row that an input names.
    _checked_inputs: ClassVar[dict[str, str]] = {}
    # What core knows of the ``subject`` of a workflow of the app server, whose class is only in
    # the app server: its ``type``, its ``label``, and whether it ``has_owner``, the only
    # account that sees it.
    _app_server_row: ClassVar[dict | None] = None
    # What core shows of the file of a workflow of the app server, which is only in the app
    # server: its ``label``, its ``description``, the slug of its saved ``agent``, its
    # ``steps``, and its ``text_outputs``. None for a workflow of Python code.
    _app_server_file: ClassVar[dict | None] = None
    # For the workflow of a Workflow file in the app server: the events for which a watcher polls
    # a sign-in that lists the file.
    _app_server_sign_in_events: ClassVar[Sequence[str]] = ()
    # The fields of the ``Settings`` of a workflow in the app server, as the Settings page shows
    # them.
    _app_server_settings: ClassVar[Sequence[dict]] = ()
    # The names of the text answers of the steps of a workflow of a file.
    text_answers: ClassVar[list[str]] = []

    class Settings(BaseModel):
        # The settings that an operator tunes. A workflow overrides this inner class to
        # declare fields. It has none by default.
        pass

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if "app" in cls.__dict__:
            registry = workflow_registry
        else:
            try:
                app = get_app_by_module(cls.__module__)
            except LookupError:
                raise WorkflowError(
                    f"{cls.__module__} declares workflow {cls.__name__} outside every "
                    "app package. Declare it in a module of the app's package. Import that "
                    "module after the App class."
                ) from None
            cls.app = app.name
            local_kind = cls.__dict__.get("kind") or snake_name(cls.__name__)
            if "." in local_kind:
                raise WorkflowError(
                    f"{cls.__name__}.kind {local_kind!r} must be a local name. The app that "
                    "declares it supplies the namespace. Remove the namespace from the kind."
                )
            cls.kind = f"{cls.app}.{local_kind}"
            registry = app.workflows
        if "sandbox" in cls.__dict__ and not cls.__dict__["sandbox"]:
            raise WorkflowError(
                f"{cls.__name__}.sandbox is None. Every agent runs in a sandbox, and the "
                "default one holds the agent toolchain alone. Remove sandbox = None."
            )
        if cls.sandbox.machine:
            raise WorkflowError(
                f"{cls.__name__}.sandbox names the machine {cls.sandbox.machine!r}. The box of "
                "an agent runs on the default machine for every workflow. Remove machine, or "
                "give it to the rig that the workspace's get_rig() returns."
            )
        if sandbox := cls.__dict__.get("sandbox"):
            cls.sandbox = replace(sandbox, install_toolchain=True)
            # replace() leaves the module unset, and the module locates the setup script.
            cls.sandbox.__set_name__(cls, "sandbox")
        # This reads presence in ``cls.__dict__``, not the value. An explicit
        # ``subject = None`` declares nothing. The error that follows names it. It does not
        # let it pass.
        if "subject" in cls.__dict__:
            declaration = cls.__dict__["subject"]
            if not (
                isinstance(declaration, type) and issubclass(declaration, Subject | StoredSubject)
            ):
                raise WorkflowError(
                    f"{cls.__name__}.subject must be a Subject or StoredSubject subclass. A "
                    f"run is about a kind of thing, not {declaration!r}. Set ``subject`` to "
                    "such a subclass, or remove it from a workflow about nothing."
                )
            cls.subject = _DeclaredSubject(declaration)
        validate_settings_declaration(cls.Settings)
        if any(field_live_choices(field) for field in cls.Settings.model_fields.values()):
            raise WorkflowError(
                f"{cls.__name__}.Settings declares Choices, which applies only to app settings. "
                "Declare the field on the app Settings."
            )
        cls._body_method = _resolve_body_method(cls)
        # A workflow of a manifest file brings its input model. Its body has no signature
        # to read. This runs before _wrap_steps, because the wrapper signature of run() is
        # (*args, **kwargs).
        if "_run_input_model" not in cls.__dict__:
            cls._run_input_model = _input_model_from_signature(
                getattr(cls, cls._body_method),
                owner=f"{cls.__name__}.{cls._body_method}()",
                model_name=f"{cls.__name__}Input",
            )
        if cls._run_input_model:
            reserved_names = {"account_id", "subject"} & set(cls._run_input_model.model_fields)
            if reserved_names:
                raise WorkflowError(
                    f"{cls.__name__}.{cls._body_method}() declares {sorted(reserved_names)}. "
                    "start() takes those names itself. Give each parameter another name."
                )
        if cls.every and cls.dispatch:
            required_parameters = [
                name
                for name, parameter in inspect.signature(cls.dispatch).parameters.items()
                if parameter.default is inspect.Parameter.empty
                and parameter.kind
                in (
                    parameter.POSITIONAL_ONLY,
                    parameter.POSITIONAL_OR_KEYWORD,
                    parameter.KEYWORD_ONLY,
                )
            ]
            if required_parameters:
                raise WorkflowError(
                    f"{cls.__name__}.dispatch() requires {required_parameters}. A scheduled "
                    "dispatch fires with no arguments. Give each parameter a default."
                )
        if "dispatch" in vars(cls):
            cls.dispatch = _bind_dispatch(vars(cls)["dispatch"])
        _wrap_steps(cls)
        registry.register(cls)

    def __init__(self) -> None:
        self._workflow_id: str = ""
        # What the run is about, as {"type", "id"}. Druks sets it from the dispatch
        # arguments before run(). It is None for a framework run with no subject.
        self._subject: dict | None = None
        # The validated input of run(): the model that Druks synthesizes from its signature.
        # Druks sets it before run(), for templates and derived properties. It is None when
        # run() takes no input.
        self.input: BaseModel | None = None
        # The dispatcher binds the authenticated or default account before execution.
        self.account: Account
        self.account_id: str
        # The chat conversation of the run: the one whose tool call started the run, or
        # the one that Druks made for a run that no chat started.
        self.conversation_id: str | None = None
        # True for a run that a ``uses`` step started. Its caller takes its outputs.
        self._is_called = False
        # True for a run that no person stands behind. Its browser gets no login of a person.
        self._is_unattended = False
        self.journal = self.journal_class()
        self._host: Host | None = None
        # The run's rig, once a call of this process used it. A replay holds none and never
        # releases a rig that a later call of the run made.
        self._rig: AgentRig | None = None

    async def announce(self, topic: str, **facts) -> None:
        """Record a domain fact, then notify subscribers in a separate checkpoint. A fact
        with a ``summary`` is a line of ``SubjectActivity``."""
        await self._announce(topic, facts)

    async def _announce(self, topic: str, facts: dict, *, is_feed_only: bool = False) -> None:
        """Record and publish ``facts``, as ``announce`` does. ``is_feed_only`` keeps a fact
        of Druks itself, such as a step that ran, off ``SubjectActivity``."""
        if _in_step.get():
            raise WorkflowError(
                "announce() runs only in a workflow body, outside every @step. Call it there."
            )
        if replay := current_replay.get():
            await replay.announce(topic, facts, is_feed_only=is_feed_only)
            return

        async def record() -> None:
            async with step_session() as session:
                run = await session.get(Run, self.workflow_id)
                await Event.emit(
                    session,
                    type=topic,
                    subject=self._subject,
                    key=run.subject_key,
                    run=self.workflow_id,
                    kind=self.kind,
                    facts=facts,
                    app=self.app,
                    is_feed_only=is_feed_only,
                )

        await DBOS.run_step_async(StepOptions(name=topic, **_IO_RETRIES), record)

        async def notify() -> None:
            async with step_session():
                await publish(topic, subject=self._subject, kind=self.kind, **facts)

        await DBOS.run_step_async(StepOptions(name=f"{topic}:propagate", **_IO_RETRIES), notify)

    async def report(self, blocks: list[Block]) -> None:
        """Show ``blocks`` as the status of the workflow, in place of the status before.
        The first report posts the status in the chat of the workflow, or else
        where its account's notifications go. Each later report edits that message. The
        report is a checkpoint. A replay of it changes nothing and sends nothing."""
        stack = Stack(blocks)
        # Druks sends a status as text too. A part with no text form then fails before the step.
        stack.to_markdown()
        if replay := _get_replay("report()"):
            blocks = [block.model_dump(mode="json", by_alias=True) for block in stack.blocks]
            await replay.ask_core("report", blocks=blocks)
            return
        await DBOS.run_step_async(
            StepOptions(name="report", **_IO_RETRIES),
            _replace_status,
            self.workflow_id,
            self._subject,
            stack,
        )

    async def get_cost(self) -> float:
        """What this run's agent calls have cost so far, in US dollars, as recorded. The read
        is a checkpoint. A replay reads the cost that the run read the first time."""
        if replay := _get_replay("get_cost()"):
            return await replay.ask_core("cost")

        async def read() -> float:
            async with step_session() as session:
                return await AgentCall.get_cost_for_run(session, self.workflow_id)

        return await DBOS.run_step_async(StepOptions(name="get_cost", **_IO_RETRIES), read)

    async def get_duration(self) -> timedelta:
        """How much time this run's steps and agent calls used so far. The read is a
        checkpoint. A replay reads what the run read the first time."""
        if replay := _get_replay("get_duration()"):
            return timedelta(seconds=await replay.ask_core("duration"))
        return await DBOS.run_step_async(
            StepOptions(name="get_duration", **_IO_RETRIES),
            Run.get_duration,
            self.workflow_id,
            self.kind,
        )

    async def review(
        self,
        *,
        questions: list[BaseModel] | None = None,
        context: str | list[Block] = "",
        approver: str = "",
    ) -> OperatorReply:
        """Park for an in-app decision of the operator. Return the reply. The ask carries
        the controls, the ``questions`` and the ``context``, which the dashboard shows
        beside the reviewed document. The read side finds that document when it shows the
        ask, because a parked run makes no new artifacts. ``approver`` is the username of
        the one account that can answer. For an answer from outside Druks, use a Gate."""
        if not self._subject:
            # A person answers an in-app review on the surfaces of the subject. A run with no
            # subject has none. Nobody then ever sees the ask.
            raise SubjectlessGate(OperatorReply.name)
        request = {
            "presentation": "in_app",
            "questions": [question.model_dump(mode="json") for question in questions or ()],
        }
        if context:
            request["context"] = context
        if approver:
            request["approver"] = approver
        return await OperatorReply._ask(self, request, ttl_seconds=GATE_TTL_SECONDS)

    async def _wait_for_browser(self, error: BrowserProfileNeededError) -> None:
        """Ask the person of the workflow for the browser profile that an agent step
        needs, and wait for the answer. For a Ready profile, the person selects Allow.
        For another profile, the question links to its sign-in window, and the save of
        that window is the answer. The workflow can then use the profile."""
        label = self.get_label()
        request = {
            "presentation": "in_app",
            "approver": self.account.username,
            # Run.get_ask gives the last document of the run to an ask that names none.
            "artifact_id": None,
            # The profile that the answer lets the workflow use.
            "allows": error.profile_id,
        }
        if error.is_ready:
            request["label"] = f"Allow {label} to use your browser profile for {error.site}?"
            request["controls"] = ["continue"]
        else:
            sign_in_url = f"/browsers/profiles/{error.profile_id}/login?run={self.workflow_id}"
            request["label"] = (
                f"Sign in to {error.site}, so that {label} can use your browser profile."
            )
            request["context"] = [ui.Link("Sign in", url=sign_in_url)]
            request["controls"] = []
        await AskReply.wait(input_request=request)

        async def allow() -> None:
            async with step_session() as session:
                profile = await session.get(BrowserProfile, error.profile_id)
                await profile.allow(self.kind)

        await DBOS.run_step_async(StepOptions(name="browser.allow", **_IO_RETRIES), allow)

    async def _get_approver(self, username: str) -> str:
        """The approver of an ask: the username, as the account spells it. The account must
        be able to use the workflow, because no other account can answer."""
        async with step_session() as session:
            account = await Account.get(session, username=username)
            if await account.can_use_workflow(type(self)):
                return account.username
            raise PermissionDenied(
                f"The approver {account.username} cannot use the app {self.app}. Add the "
                "account to a team that lists the app, or name another approver."
            )

    async def wait(self, topic: str, *, label: str, ttl_seconds: float = GATE_TTL_SECONDS) -> dict:
        """Wait for the facts that ``answer`` delivers on ``topic``. Return them. The run
        stays running, shows ``label``, and keeps its warm sandbox. When ``answer``
        delivers a failure instead, the wait raises ``WaitFailed``."""
        if replay := _get_replay("wait()"):
            return await replay.ask_core("wait", topic, label=label, ttl_seconds=ttl_seconds)
        # The wait takes answers before its label shows. An answer sent after the label
        # shows then arrives.
        await DBOS.set_event_async(_WAITING_ON_EVENT, topic)
        await set_run_phase(label)
        facts = await DBOS.recv_async(topic, timeout_seconds=ttl_seconds)
        await DBOS.set_event_async(_WAITING_ON_EVENT, value="")
        # ast-grep-ignore: rule-2 -- Empty facts are an answer; None means the wait expired.
        if facts is None:
            raise WaitTimeout(topic)
        if failure := facts.get("failure"):
            raise WaitFailed(topic, failure)
        return facts

    async def sleep(self, seconds: float, *, label: str, until: str = "") -> bool:
        """Sleep for ``seconds``, or until ``answer`` arrives on ``until``. Return whether it
        arrived. The run stays running, shows ``label``, and releases its warm sandbox."""
        if replay := _get_replay("sleep()"):
            return await replay.ask_core("sleep", seconds=seconds, label=label, until=until)
        # ``answer`` ignores what arrives before the run sets ``waiting_on``. The release
        # is slow.
        await DBOS.set_event_async(_WAITING_ON_EVENT, until)
        await self._reap_run()
        await set_run_phase(label)
        if until:
            answer = await DBOS.recv_async(until, timeout_seconds=seconds)
            await DBOS.set_event_async(_WAITING_ON_EVENT, value="")
            # ast-grep-ignore: rule-2 -- An empty dict is an answer; None means no answer.
            return answer is not None
        await DBOS.sleep_async(seconds)
        return False

    async def get_prompt_context(self, **context) -> dict:
        """Everything that an agent's template renders with, in addition to the workflow
        and the workspace that it always gets. Extend it through ``super()`` to add the
        values that an app always gives. When a name is in both, Druks uses the keyword
        argument of the call."""
        return dict(context)

    @asynccontextmanager
    async def _workspace(
        self,
        host_id: str | None,
        step: str,
        refs: list[SecretRef],
        *,
        workspace: Workspace,
        secrets: dict[str, Secret],
        secrets_hash: str,
        env: dict[str, str],
    ) -> AsyncIterator[Workspace]:
        # A warm run attaches the VM that the run holds. The rest get a fresh ephemeral VM.
        # Either way, the workspace reads before the box and gets the VM for this call only.
        # No connection or credential then stays held across steps. The identity row stays
        # in the session that read it, which binds it to the box. The unit of work of that
        # session closes before the boot.
        async with step_session() as session:
            identity = None
            # A box outside a run, as ``druks check manifest --step`` asks for, follows no
            # earlier attempt, so it finds no box again and takes a key of its own.
            if refs and not host_id and self._workflow_id:
                identity = await SandboxIdentity.lookup(
                    session,
                    account_id=self.account_id,
                    run_id=self._workflow_id,
                    scoped_to=step,
                    secret_refs=refs,
                )
            if host_id:
                vm = sandbox_client.attach(host_id=host_id)
            elif identity:
                # The box of a crashed attempt still exists. Its identity finds it again.
                vm = sandbox_client.resume(host_id=identity.host_id)
            else:
                template = await get_template_id(self.sandbox)
                env = {**self.sandbox.env, **env}
                await set_run_phase("provisioning_vm")
                # A box that fetches gets its own identity. The key names that identity. A
                # replay then finds the box through the identity.
                entries = {}
                key = secrets_hash
                if refs:
                    identity, entries = await SandboxIdentity.create(
                        session,
                        account_id=self.account_id,
                        run_id=self._workflow_id or None,
                        scoped_to=step,
                        secret_refs=refs,
                        secrets_hash=secrets_hash,
                    )
                    key = identity.id
                idempotency_key = None
                if self._workflow_id:
                    idempotency_key = provisioning_key(self._workflow_id, step, key)
                vm = sandbox_client.ephemeral(
                    machine=self.sandbox.get_machine(),
                    idempotency_key=idempotency_key,
                    secrets={**secrets, **entries},
                    template=template,
                    identity=identity,
                    lease_seconds=WORKFLOW_HOST_LEASE_SECONDS,
                    env=env or None,
                )
            await session.commit()
            try:
                # The box work commits each operation on its own. A read in prepare() or in
                # a hook then holds no connection through the run.
                async with vm as box, sandbox_client.lease(host_id=box.id), autocommit_session():
                    box.secrets_hash = secrets_hash
                    box.secret_ref_keys = {ref.key for ref in refs}
                    workspace.host = box
                    yield workspace
            except HostGone as error:
                await self._reap_run()
                raise HarnessSandboxProvisioningError(str(error)) from error
            except HarnessSandboxProvisioningError:
                if host_id:
                    await self._reap_run()
                raise

    async def exec(
        self,
        command: list[str],
        *,
        timeout: float = EXEC_TIMEOUT_SECONDS,
        stdin: str = "",
        secrets: "tuple[ServiceField | SandboxSecret, ...]" = (),
    ) -> subprocess.CompletedProcess[str]:
        """Run one command in a VM of this workflow's workspace, then release the VM.
        The VM comes from the workflow's sandbox template and holds the workspace's
        secrets. It also holds ``secrets``, the secrets of this call: a field of a card,
        such as ``(Acme.fields.api_key,)``, with each fact of its card as a variable, or a
        ``SandboxSecret``, such as one person's sign-in. Druks checks no owner of a
        ``SandboxSecret``: the caller decides whose sign-in the VM holds. The command
        reads ``stdin`` to its end. Call it from ``run()`` or inside a ``@step``."""
        async with self._open_box(secrets) as workspace:
            return await workspace.exec(command, timeout=timeout, stdin=stdin)

    @asynccontextmanager
    async def _open_box(
        self, secrets: "tuple[ServiceField | SandboxSecret, ...]", *, phase: str | None = None
    ) -> AsyncIterator[Workspace]:
        """The workspace of one ``exec``, in a VM that holds ``secrets`` too, as ``exec``
        says. The caller can move files to and from the VM in the block. Druks releases
        the VM when the block ends. The run shows ``phase`` while the block works, and no
        phase after it."""
        _check_secrets(secrets)
        async with step_session():
            subject = await self.subject
            service_refs, env = await _get_secret_refs(secrets)
            refs = [*service_refs, *(await self.workspace_class.get_secret_refs(subject))]
            workspace = self.workspace_class(subject)
        digest = hashlib.sha256(json.dumps([ref.secret_id for ref in refs]).encode()).hexdigest()
        async with self._workspace(
            host_id=None,
            step="exec",
            refs=refs,
            workspace=workspace,
            secrets={},
            secrets_hash=digest,
            env=env,
        ) as workspace:
            # The VM is ready, so the run stops showing its start.
            await set_run_phase(phase)
            yield workspace
            await set_run_phase(None)

    async def _lease_host(
        self, config: AgentConfig, refs: list[SecretRef], env: dict[str, str]
    ) -> str | None:
        # The warm VM. Druks keeps it for a segment while the calls name the same secrets.
        # Git carries the state. Only the host id then matters across steps. A VM held
        # across steps never conflicts with replay.
        if self.steps_reuse_sandbox:
            # The identity row stays in the session that read it, which binds it to the box.
            # The unit of work of that session closes before the boot.
            async with step_session() as session:
                # The box of a crashed process still exists. Its identity finds it again.
                if not self._host:
                    identity = await SandboxIdentity.lookup(
                        session,
                        account_id=self.account_id,
                        run_id=self._workflow_id,
                        scoped_to="workflow",
                    )
                    if identity:
                        self._host = await sandbox_client.reattach(host_id=identity.host_id)
                        self._host.secrets_hash = identity.secrets_hash
                        self._host.secret_ref_keys = {ref.key for ref in identity.secret_refs}
                wanted = {ref.key for ref in refs}
                if self._host and (
                    self._host.secrets_hash != config.secrets_hash
                    or self._host.secret_ref_keys != wanted
                ):
                    # Drukbox binds the entries and the secrets of a box at creation. The
                    # rig holds none of them, so it stays.
                    host, self._host = self._host, None
                    await sandbox_client.release(host_id=host.id)
                if not self._host:
                    template = await get_template_id(self.sandbox)
                    env = {**self.sandbox.env, **env}
                    await set_run_phase("provisioning_vm")
                    # The key names the pasted key that the VM holds. A replay then finds
                    # its VM. A box that fetches gets its own identity. The key names that
                    # identity instead. A replay finds that box through the identity.
                    identity = None
                    entries = {}
                    key = config.secrets_hash
                    if refs:
                        identity, entries = await SandboxIdentity.create(
                            session,
                            account_id=self.account_id,
                            run_id=self._workflow_id,
                            scoped_to="workflow",
                            secret_refs=refs,
                            secrets_hash=config.secrets_hash,
                        )
                        key = identity.id
                    await session.commit()
                    self._host = await sandbox_client.provision(
                        machine=self.sandbox.get_machine(),
                        idempotency_key=provisioning_key(self._workflow_id, "workflow", key),
                        secrets={**config.secrets, **entries},
                        template=template,
                        identity=identity,
                        lease_seconds=WORKFLOW_HOST_LEASE_SECONDS,
                        env=env or None,
                    )
                    self._host.secrets_hash = config.secrets_hash
                    self._host.secret_ref_keys = wanted
            return self._host.id

    async def _reap_run(self) -> None:
        if self._host:
            host, self._host = self._host, None
            await sandbox_client.release(host_id=host.id)
        if self._rig:
            await self._rig.release()

    @property
    def workflow_id(self) -> str:
        return self._workflow_id

    # The effective schedule. Druks resolves it as it resolves the model, the effort and
    # the timeout of an agent. It takes the operator's override, or the declared default
    # when there is no override. The reconciler and the settings read both use these
    # methods. The workflow then owns its own settings.
    @classmethod
    async def get_schedule(
        cls, session: AsyncSession, *, overrides: dict[str, SettingsOverride] | None = None
    ) -> str | None:
        return await SettingsOverride.workflow_setting(
            session, kind=cls.kind, field="schedule", default=cls.every, overrides=overrides
        )

    @classmethod
    async def has_enabled_schedule(
        cls, session: AsyncSession, *, overrides: dict[str, SettingsOverride] | None = None
    ) -> bool:
        if cls.every:
            return await SettingsOverride.workflow_setting(
                session,
                kind=cls.kind,
                field="schedule_enabled",
                default=True,
                overrides=overrides,
            )
        return False

    @classmethod
    async def settings(cls) -> BaseModel:
        """The workflow's ``Settings``, resolved through the override store. It is the read
        counterpart of ``override_setting``, as ``App.settings()`` is for an app."""
        if replay := current_replay.get():
            if replay.call.run.kind != cls.kind:
                raise WorkflowError(
                    f"The settings of {cls.kind} are not available here: the app server has only "
                    f"those of {replay.call.run.kind}, the workflow of this run."
                )
            return cls._fill_settings(replay.call.settings)
        return cls._fill_settings(
            await SettingsOverride.get_workflow_overrides(db_session(), cls.kind)
        )

    @classmethod
    def _fill_settings(cls, overrides: dict) -> BaseModel:
        values = {
            name: overrides.get(name, field.default)
            for name, field in cls.Settings.model_fields.items()
        }
        return cls.Settings.model_validate(values)

    @classmethod
    def _check_setting(cls, overrides: dict, field: str, value: object) -> object:
        """``value`` in the type of ``field``. Raises ``ValueError`` when ``Settings`` does not
        take it beside ``overrides``, the values that an operator saved before."""
        value = coerce_setting_value(cls.Settings, field=field, value=value)
        validate_setting_override(
            cls.kind,
            cls.Settings,
            current=cls._fill_settings(overrides).model_dump(),
            field=field,
            value=value,
        )
        return value

    @classmethod
    async def override_setting(cls, field: str, value) -> None:
        """Save an operator's override of one setting. ``None`` removes the override. The
        declared default then applies. Raises ``ValueError``, which the API answers with
        422. Druks checks the two schedule settings here and not against ``Settings``,
        because they are beside ``every``. The app server checks a setting of its workflow."""
        # Empty for a workflow that runs in web.
        in_app_server = [described["name"] for described in cls._app_server_settings]
        if cls.every and field in ("schedule", "schedule_enabled"):
            # ast-grep-ignore: rule-2 -- None removes the override; an empty cron is invalid.
            if field == "schedule" and value is not None and not croniter.is_valid(str(value)):
                raise ValueError(
                    f"Druks cannot read the cron expression {value!r}. Write a cron such as "
                    "'0 9 * * 1'."
                )
            # ast-grep-ignore: rule-2 -- None removes the override; False pauses the schedule.
            if field == "schedule_enabled" and value is not None and not isinstance(value, bool):
                raise ValueError(
                    f"schedule_enabled must be a bool, not {value!r}. Send true or false."
                )
        elif field not in (in_app_server or cls.Settings.model_fields):
            raise ValueError(
                f"{cls.kind} has no setting {field!r}. Set a field that its Settings declares."
            )
        # ast-grep-ignore: rule-2 -- None removes an override; false or empty values can set it.
        elif value is not None:
            overrides = await SettingsOverride.get_workflow_overrides(db_session(), cls.kind)
            if in_app_server:
                value = await cls.app_server.check_setting(cls.kind, overrides, field, value)
            else:
                value = cls._check_setting(overrides, field, value)
        await SettingsOverride.set_workflow_setting(
            db_session(), kind=cls.kind, field=field, value=value
        )

    @classmethod
    def _has_owned_rows(cls) -> bool:
        """Whether each row that the workflow works on belongs to one account, and only that
        account sees the runs on it."""
        if cls._app_server_row:
            return cls._app_server_row["has_owner"]
        # A SQL expression has no truth value.
        # ast-grep-ignore: rule-2
        return bool(cls.subject) and cls.subject.owner_id is not None

    @classmethod
    def _get_row_type(cls) -> str:
        """The subject type of the rows that the workflow works on."""
        return cls._app_server_row["type"] if cls._app_server_row else cls.subject.subject_type

    @classmethod
    def _validate_subject(cls, subject: "Subject | StoredSubject | None") -> None:
        # The declaration is the contract. Subscribers derive their subject class from
        # ``workflow=``. It must then be true for every run.
        if cls.subject:
            if isinstance(subject, cls.subject):
                return
            given = type(subject).__name__ if subject else "nothing"
            raise WorkflowError(
                f"{cls.__name__} is about {cls.subject.__name__}, not {given}. "
                f"Pass a {cls.subject.__name__}."
            )
        if subject:
            raise WorkflowError(
                f"{cls.__name__} declares no subject. Declare "
                f"``subject = {type(subject).__name__}`` on it, or pass subject=None."
            )

    @classmethod
    async def cancel(cls, subject: Subject | StoredSubject, *, failure: str | None = None) -> None:
        """Cancel each live run of this workflow on ``subject``."""
        cls._validate_subject(subject)
        if await _tell_core("cancel", cls.kind, subject=subject.identity, failure=failure):
            return
        await cls._cancel(subject.identity, failure=failure)

    @classmethod
    async def _cancel(
        cls, subject: dict, *, failure: str | None, started_before: datetime | None = None
    ) -> None:
        async with bound_session() as session:
            # Newest first: the waiting run ends before the cancel of the going run frees
            # the line for it.
            for run in await Run.list_for_subject(
                session,
                subject["type"],
                str(subject["id"]),
                kind=cls.kind,
                is_active=True,
                started_before=started_before,
            ):
                await run.cancel(failure=failure)

    @classmethod
    async def answer(
        cls,
        subject: Subject | StoredSubject,
        topic: str,
        *,
        failure: str | None = None,
        **facts,
    ) -> None:
        """Deliver ``facts`` to the subject's run of this workflow, when it waits on ``topic``.
        ``failure`` instead makes that wait fail with the reason."""
        cls._validate_subject(subject)
        if failure and facts:
            raise WorkflowError(
                f"answer() on {topic!r} takes failure= or facts, not both. Pass one of them."
            )
        message = {"failure": failure} if failure else facts
        if await _tell_core(
            "answer", topic, kind=cls.kind, subject=subject.identity, message=message
        ):
            return
        await cls._answer(subject.identity, topic, message)

    @classmethod
    async def _answer(cls, subject: dict, topic: str, message: dict) -> None:
        if run_id := await cls._get_waiting_id(subject, topic):
            await DBOS.send_async(run_id, message=message, topic=topic)

    @classmethod
    async def _get_waiting_id(
        cls, subject: dict, topic: str, *, started_before: datetime | None = None
    ) -> str | None:
        """The run of ``subject`` that waits on ``topic``."""
        async with bound_session() as session:
            run = await Run.get_latest_for_subject(
                session,
                subject_type=subject["type"],
                subject_id=str(subject["id"]),
                kind=cls.kind,
                started_before=started_before,
            )
        if (
            run
            and await DBOS.get_event_async(run.id, _WAITING_ON_EVENT, timeout_seconds=0) == topic
        ):
            return run.id

    @classmethod
    async def _answer_gate(
        cls, session: AsyncSession, subject: dict, gate: str, reply: dict
    ) -> None:
        parked_run = await cls._get_parked_run(session, subject, gate)
        # A webhook and a subscriber can answer one round at the same moment. The run goes
        # on with the first answer, so the second one is no failure.
        await parked_run.resume(**reply)

    @classmethod
    async def _get_parked_run(
        cls,
        session: AsyncSession,
        subject: dict,
        gate: str,
        *,
        asked_before: datetime | None = None,
    ) -> Run:
        if parked_run := await Run.get_latest_for_subject(
            session,
            subject_type=subject["type"],
            subject_id=str(subject["id"]),
            kind=cls.kind,
            gate=gate,
            asked_before=asked_before,
        ):
            return parked_run
        raise WorkflowError(
            f"{cls.__name__} has no run for {subject['type']}:{subject['id']} "
            f"parked on gate {gate!r}. Answer the gate only while the workflow waits on "
            "it."
        )

    @classmethod
    async def _get_run_account(
        cls, session: AsyncSession, account_id: str | None, *, actor: str | None = None
    ) -> tuple[Account, bool]:
        """The account that a new run starts as, and whether nothing named an account and
        the run falls back to the default account. The account must be able to use the
        workflow. During a webhook delivery that names a person, the run starts as that
        person's account, also when the caller passes another ``account_id``. With
        ``actor``, the id that the service of the delivery gives for a person, the run
        starts as the account of that person, and it takes nothing from the sender."""
        delivery = current_delivery.get()
        if actor:
            if not delivery:
                raise PermissionDenied(
                    f"No webhook delivered the event, so no service gives the id {actor} of "
                    "'actor'. Remove 'actor' from the event."
                )
            service = service_registry.get(delivery.provider)
            if not service:
                # An app can publish an event from a webhook of its own.
                raise PermissionDenied(
                    f"No service has the name {delivery.provider!r} of the webhook of the "
                    "event, so an event of this webhook takes no 'actor'. Remove 'actor'."
                )
            try:
                authority = service.Authentication.get_authority()
            except (NotImplementedError, TypeError) as error:
                # The sign-ins of such a service have no authority, or one that needs a
                # value of the delivery, such as its workspace.
                raise PermissionDenied(
                    f"Druks cannot find the account of an id of {service.title}, so an "
                    "event of this service takes no 'actor'. Remove 'actor'."
                ) from error
            account_id = await VaultSecret.get_owner_id(session, authority=authority, subject=actor)
            if not account_id:
                raise PermissionDenied(
                    f"No account has a sign-in to {service.title} with the id {actor}. Ask "
                    f"that person to sign in to {service.title} in Druks."
                )
        elif delivery and delivery.actor_id:
            authority = service_registry.get(delivery.provider).Authentication.get_authority()
            if owner_id := await VaultSecret.get_owner_id(
                session, authority=authority, subject=delivery.actor_id
            ):
                account_id = owner_id
            elif cls.app and await Team.exists_for_app(session, get_app(cls.app)):
                # A person with no account is on no team.
                raise PermissionDenied(
                    f"A person with no account cannot use the app {cls.app}. Sign in to "
                    "Druks first. Then ask an admin to add the account to a team that lists "
                    "the app."
                )
        account = await Account.get_for_run(session, account_id)
        if DBOS.workflow_id:
            # A replay runs the caller's body again. The step keeps the first answer. A later
            # change to a team then cannot refuse a run that started.
            can_use_workflow = await DBOS.run_step_async(
                StepOptions(name=f"{cls.kind}.can_use_app"), account.can_use_workflow, cls
            )
        else:
            can_use_workflow = await account.can_use_workflow(cls)
        if can_use_workflow:
            return account, not account_id
        raise AppAccessDenied(account.username, cls.app)

    @classmethod
    def get_label(cls) -> str:
        """The name of the workflow for a person: the ``label`` of its file, or else its
        kind in words."""
        if cls.manifest:
            return cls.manifest.get_label()
        if cls._app_server_file:
            return cls._app_server_file["label"]
        return get_display_label(cls.kind)

    @classmethod
    def get_subject_label(cls) -> str | None:
        """The name for a person of what the workflow is about: the label of the record
        of its file, or else its subject type in words. None for a workflow about
        nothing."""
        if cls.manifest and cls.manifest.record:
            return cls.records[cls.manifest.record].get_label()
        if cls._app_server_row:
            return cls._app_server_row["label"]
        if cls.subject:
            return get_display_label(cls.subject.subject_type)

    @classmethod
    def get_agent_slug(cls) -> str | None:
        """The slug of the saved agent that the file of the workflow names, if it does."""
        if cls.manifest:
            return cls.manifest.agent
        return cls._app_server_file["agent"] if cls._app_server_file else None

    @classmethod
    def list_file_steps(cls) -> list["WorkflowStep"]:
        """The steps of the file of the workflow, in its order. A workflow of Python code has
        none."""
        if cls.manifest:
            return cls.manifest.steps
        return cls._app_server_file["steps"] if cls._app_server_file else []

    @classmethod
    def _get_start_question(cls) -> str:
        """What a person reads before the tool of their chat's agent starts the workflow."""
        tool, arguments = current_tool_call.get() or (None, {})
        label = cls.get_label()
        description = None
        # Only a file describes its workflow in words for a person.
        if cls.manifest:
            description = cls.manifest.description
        elif cls._app_server_file:
            description = cls._app_server_file["description"]
        # A tool of a Python app can start another workflow first, such as the one that
        # prepares a new repository. The question then names the tool.
        elif tool and (command := get_command_name(tool)):
            label = command
        parts = [f"Start **{label}**?", description, "\n".join(list_argument_rows(arguments))]
        return "\n\n".join(filter(None, parts))

    @classmethod
    async def start(
        cls,
        inputs: Mapping[str, object] | None = None,
        /,
        *,
        subject: Subject | StoredSubject | None,
        account_id: str | None = None,
        **input_,
    ) -> str:
        """Start a run of the workflow and return the id of the run to follow. A subject
        has at most one active run of a workflow, and a start on a subject with a live run
        returns that run. A workflow whose runs wait in line returns a new run instead: it
        waits behind the going run of the subject. There, a start with no input returns the
        run that waits and has not begun, because that run reads its record when it begins.

        The input must match the body's signature. A bad shape fails here. ``subject`` has
        no default. Pass ``subject=None`` for a run with no subject. ``inputs`` gives the
        input as one mapping in place of keyword arguments, so that an input of a manifest
        file can take any name, also ``subject``."""
        if inputs and input_:
            raise WorkflowError(
                "start() takes the input as one mapping or as keyword arguments. Pass one of them."
            )
        cls._validate_subject(subject)
        return await cls._start(
            inputs or input_,
            subject=subject.identity if subject else None,
            subject_key=subject.key if subject else None,
            account_id=account_id,
        )

    @classmethod
    async def _start(
        cls,
        input_: Mapping[str, object],
        *,
        subject: dict | None,
        subject_key: str | None,
        account_id: str | None,
        actor: str | None = None,
        is_called: bool = False,
        new_run_id: str | None = None,
    ) -> str:
        """What ``start`` does, from the identity and the key of the subject. It reads no
        row of the subject, so a replay takes the same path when the row is deleted.
        ``is_called`` marks the start of a ``uses`` step. The app server gives the
        ``new_run_id`` of a start that a workflow body does for it. That body checked the
        chat."""
        if _in_step.get():
            raise WorkflowError(
                "start() cannot run inside a @step, because DBOS starts a run only from a "
                "workflow body. Call it there."
            )
        if route_call := current_route_call.get():
            return await route_call.start(
                db_session(),
                cls.kind,
                input=cls._dump_given_input(input_),
                subject=subject,
                subject_key=subject_key,
                account_id=account_id,
            )
        if replay := _get_replay("start()"):
            return await replay.ask_core(
                "start",
                cls.kind,
                input=cls._dump_given_input(input_),
                subject=subject,
                subject_key=subject_key,
                account_id=account_id,
            )
        # DBOS never runs a queued start of a workflow that it does not know. A start in a
        # workflow body reads _entry, which a subclass inherits, and runs the parent.
        if is_dbos_initialized() and "_entry" not in vars(cls):
            raise WorkflowError(
                f"The workflow '{cls.kind}' did not start, because Python defined it after "
                "Druks registered the workflows with DBOS. Declare it in a workflows.py of "
                "the app."
            )
        async with bound_session() as session:
            account, is_fallback = await cls._get_run_account(
                session, account_id or current_account_id.get(), actor=actor
            )
            account_id = account.id
            arguments = cls._dump_input(input_)
            arguments[_ACCOUNT_INPUT_KEY] = account_id
            conversation_id = current_conversation_id.get()
            conversation = None
            if conversation_id:
                conversation = await Conversation.get_locked(session, conversation_id)
                if not (new_run_id or conversation.is_active):
                    raise PermissionDenied(
                        "This agent was deleted. Start a new chat with another agent."
                    )
                arguments[_CONVERSATION_INPUT_KEY] = conversation_id
            if is_called:
                arguments[CALLED_INPUT_KEY] = True
            cause = await get_cause(session)
            is_unattended = cause.is_unattended if cause else is_fallback
            if is_unattended:
                arguments[_UNATTENDED_INPUT_KEY] = True
            if not cause:
                await check_start_confirmation(
                    session, conversation, question=cls._get_start_question()
                )
            key = f"{cls.kind}:{subject['type']}:{subject['id']}" if subject else None
            if cls._runs_wait_in_line and key and not input_:
                # A run that waits has not read its record yet. It reads it when it begins,
                # so it takes this start too.
                # Two people that an event names with ``actor`` get a run each.
                waiting_account = account if actor else None
                if DBOS.workflow_id:

                    async def read_waiting_id() -> str | None:
                        async with step_session() as read_session:
                            return await Run.get_waiting_id(read_session, key, waiting_account)

                    # A replay joins the run that the first execution joined.
                    waiting_id = await DBOS.run_step_async(
                        StepOptions(name=f"{cls.kind}.join_waiting", **_IO_RETRIES),
                        read_waiting_id,
                    )
                else:
                    waiting_id = await Run.get_waiting_id(session, key, waiting_account)
                if waiting_id:
                    return waiting_id
            depth = 0
            started_by = None
            delivery = current_delivery.get()
            if cause:
                started_by = cause.started_by
                depth = 1 + cause.depth
            elif delivery and not actor:
                started_by = "webhook"
            if cls._max_depth and depth > cls._max_depth:
                raise FatalError(
                    f"The workflow '{cls.kind}' did not start, because a chain of {depth} runs "
                    f"started it, and the limit is {cls._max_depth}. Start the workflow by "
                    "hand, or make the chain of 'onWorkflowFinished' and 'onRecordChange' "
                    "shorter."
                )
            workflow_id = new_run_id or str(uuid7())
            options: EnqueueOptions = {
                "workflow_name": cls.kind,
                "queue_name": RUN_QUEUE,
                "workflow_id": workflow_id,
            }
            if subject:
                if cls._runs_wait_in_line:
                    # The queue runs one run of each key at a time, and a parked run holds
                    # its key. DBOS refuses a deduplication id beside a partition key.
                    options["queue_name"] = SUBJECT_RUN_QUEUE
                    options["queue_partition_key"] = key
                else:
                    # A subject has at most one active run of each workflow kind. The
                    # deduplication of the DBOS queue enforces this rule. The enqueue claims
                    # the slot atomically.
                    #
                    # The workflow holds it while it is enqueued or pending. A parked run
                    # keeps it. DBOS frees it at the terminal outcome, also when DBOS stops
                    # the recovery of a dead workflow. Runs with no subject have no limit.
                    options["deduplication_id"] = key
                # Druks stamps the routing metadata as DBOS custom attributes, so that
                # workflow_status itself answers "runs for this subject". The subject id is
                # a string: the one shape that every reader compares.
                options["attributes"] = {
                    "subject_type": subject["type"],
                    "subject_id": str(subject["id"]),
                    "subject_key": subject_key,
                }
            if depth:
                # A retry is a DBOS fork. It copies the attributes, so the run keeps its
                # depth.
                options.setdefault("attributes", {})["depth"] = depth
            if started_by:
                options.setdefault("attributes", {})["started_by"] = started_by
            if delivery:
                options.setdefault("attributes", {})["delivery"] = {
                    "provider": delivery.provider,
                    "key": delivery.key,
                }
            if cls._fingerprint:
                # A retry is a DBOS fork, so it keeps the fingerprint of the file it started on.
                options.setdefault("attributes", {})["fingerprint"] = cls._fingerprint
            if DBOS.workflow_id:
                # In a workflow body, DBOS records the start as a child of the workflow. A
                # replay then finds the run. It does not start the run again.
                enqueue_options = nullcontext()
                if "queue_partition_key" in options:
                    enqueue_options = SetEnqueueOptions(
                        queue_partition_key=options["queue_partition_key"]
                    )
                elif subject:
                    enqueue_options = SetEnqueueOptions(
                        deduplication_id=options["deduplication_id"],
                        duplication_policy="return-existing",
                    )
                with (
                    SetWorkflowID(workflow_id),
                    SetWorkflowAttributes(options.get("attributes")),
                    enqueue_options,
                ):
                    handle = await DBOS.enqueue_workflow_async(
                        options["queue_name"], cls._entry, subject, arguments
                    )
                run_id = handle.workflow_id
            else:
                # Outside a workflow the run enters the queue in the caller's transaction.
                # A rollback then starts nothing.
                run_id = await enqueue_in_transaction(session, options, subject, arguments)
            if run_id != workflow_id:
                # Another run holds the slot. That run is the live run of the subject.
                return run_id

            async def record(session: AsyncSession) -> None:
                # The body also creates its row, idempotently.
                await Run.create_row(
                    session,
                    workflow_id=workflow_id,
                    kind=cls.kind,
                    account_id=account_id,
                    conversation_id=conversation_id,
                    schedule_id=current_schedule_id.get(),
                    schedule_item=current_schedule_item.get(),
                )
                if subject:
                    facts = {}
                    # Only a start that a person asked for names the person. A start that
                    # follows an event runs in the request of the person whose action made
                    # the event, and it belongs to the event.
                    if (
                        not started_by
                        and not is_following_event.get()
                        and (new_run_id or not DBOS.workflow_id)
                        and not current_schedule_id.get()
                        and (caller := await Account.get_current(session))
                    ):
                        facts["person"] = caller.username
                    await Event.emit(
                        session,
                        type=WorkflowEvent.SCHEDULED,
                        facts=facts,
                        subject=subject,
                        key=subject_key,
                        run=workflow_id,
                        kind=cls.kind,
                        app=cls.app,
                    )
                    await publish(WorkflowEvent.SCHEDULED, subject=subject, kind=cls.kind)

            if not new_run_id:
                # The row commits with the start.
                await record(session)
                return workflow_id

        async def record_once() -> None:
            async with step_session() as step:
                await record(step)

        # A replay has the same id, and gets here again. It must not write a second line.
        await DBOS.run_step_async(
            StepOptions(name=f"{cls.kind}.record_start", **_IO_RETRIES), record_once
        )
        return workflow_id

    @classmethod
    def _dump_input(cls, input_: Mapping[str, object]) -> dict:
        """``input_`` as the run gets it, when it matches the signature of the body."""
        if cls._run_input_model:
            return cls._run_input_model.model_validate(input_).model_dump(mode="json")
        if input_:
            raise WorkflowError(
                f"{cls.__name__}.{cls._body_method}() takes no input. Call start() with "
                "only subject= and account_id=."
            )
        return {}

    @classmethod
    def _dump_given_input(cls, input_: Mapping[str, object]) -> dict:
        """``input_`` for a start that core does. The defaults alone are no input: a start
        with no input can join a run that waits."""
        arguments = cls._dump_input(input_)
        return arguments if input_ else {}

    @classmethod
    async def replace(
        cls, *, subject: Subject | StoredSubject, account_id: str | None = None, **input_
    ) -> str:
        """Start a new run of this workflow in place of the subject's active run."""
        replay = current_replay.get()
        if _in_step.get() or not (replay or DBOS.workflow_id):
            raise WorkflowError(
                "replace() runs only in a workflow body, outside every @step. Call it there."
            )
        cls._validate_subject(subject)
        if replay:
            return await replay.ask_core(
                "replace",
                cls.kind,
                input=cls._dump_given_input(input_),
                subject=subject.identity,
                subject_key=subject.key,
                account_id=account_id,
            )
        return await cls._replace(
            input_, subject=subject.identity, subject_key=subject.key, account_id=account_id
        )

    @classmethod
    async def _replace(
        cls,
        input_: Mapping[str, object],
        *,
        subject: dict,
        subject_key: str | None,
        account_id: str | None,
    ) -> str:
        # DBOS has no start that replaces the active run. Its cancel joins no transaction.
        # The cancel is one recorded step. A replay then cannot cancel the new run.
        await DBOS.run_step_async(
            StepOptions(name=f"{cls.kind}.replace", **_IO_RETRIES),
            partial(cls._cancel, subject, failure=REPLACED_FAILURE),
        )
        return await cls._start(
            input_, subject=subject, subject_key=subject_key, account_id=account_id
        )


async def get_cause(session: AsyncSession) -> Cause | None:
    """The run that starts a run or publishes an event here. None for a person, a webhook,
    and a tick."""
    if starter := current_workflow.get(None):
        # A start stamps the depth of a run once, and a retry copies it, so a replay reads the
        # same number.
        depth = await session.scalar(
            select(workflow_status.c.attributes["depth"].as_integer()).where(
                workflow_status.c.workflow_uuid == starter.workflow_id
            )
        )
        return Cause(
            depth=depth or 0,
            started_by="watcher" if starter.watcher else "workflow",
            is_unattended=starter._is_unattended,
        )
    return current_cause.get()


def _bind_dispatch(method: classmethod) -> classmethod:
    # dispatch() is launch policy that reads. A route, a subscriber, and the cron tick
    # call it with a session bound. A workflow body calls it with none.
    policy = method.__func__

    @wraps(policy)
    async def dispatch(cls: type[Workflow], *args, **kwargs):
        async with bound_session():
            return await policy(cls, *args, **kwargs)

    return classmethod(dispatch)


def _wrap_steps(cls: type[Workflow]) -> None:
    for method_name, method in list(vars(cls).items()):
        if getattr(method, "_durable_step", False):
            setattr(
                cls,
                method_name,
                _make_step(
                    kind=cls.kind,
                    name=method._step_name or method_name,
                    method=method,
                    retries=method._step_retries,
                ),
            )


def _make_step(kind: str, name: str, method: Callable, retries: int) -> Callable:
    # The step runs the method inside its own session, through a closure with no
    # arguments. DBOS then never serializes `self` into the checkpoint. Each operation
    # commits on its own. The step then holds no connection through a call that leaves
    # the database.
    async def _step(self: Workflow, *args, **kwargs):
        async def _do():
            token = _in_step.set(True)
            try:
                async with autocommit_session():
                    return await method(self, *args, **kwargs)
            finally:
                _in_step.reset(token)

        if replay := current_replay.get():
            if _in_step.get():
                # A step inside a step is a part of it, as in DBOS.
                return await _do()
            return await replay.step(name, method=method, run=_do, retries=retries)

        # A cancel of the run stops the step while it runs. An agent call in the step
        # then stops its agent.
        options = StepOptions(name=f"{kind}.{name}", preemptible=True)
        if retries > 0:
            options["retries_allowed"] = True
            options["max_attempts"] = retries + 1
            options["should_retry"] = lambda error: not isinstance(error, FatalError)
        while True:
            try:
                return await DBOS.run_step_async(options, _do)
            except BrowserProfileNeededError as error:
                # A step cannot wait for a person. The body waits, and then the step
                # runs again from its start.
                await self._wait_for_browser(error)

    _step.__name__ = name
    _step.__wrapped__ = method  # A test calls the method through it, without DBOS.
    return _step


def _bind_instance(
    cls: type[Workflow], subject: dict | None, input_: dict, *, account: Account
) -> tuple[Workflow, dict]:
    """Return a workflow instance with its subject and validated input. Also return the
    keyword arguments that its body takes."""
    instance = cls()
    instance._subject = subject
    input_ = dict(input_)
    input_.pop(_ACCOUNT_INPUT_KEY, None)
    instance.account = account
    instance.account_id = account.id
    instance._is_called = input_.pop(CALLED_INPUT_KEY, False)
    instance._is_unattended = input_.pop(_UNATTENDED_INPUT_KEY, False)
    instance.conversation_id = input_.pop(_CONVERSATION_INPUT_KEY, None)
    # The body's input validates again from its wire dict. A cron fires with no input. A
    # scheduled workflow must then give every parameter a default. Druks also sets the
    # validated input on the instance, for templates and derived properties.
    run_kwargs = {}
    if cls._run_input_model:
        validated_input = cls._run_input_model.model_validate(input_)
        instance.input = validated_input
        run_kwargs = dict(validated_input)
    return instance, run_kwargs


async def _run_instance(cls: type[Workflow], subject: dict | None, input_: dict):
    async with step_session() as session:
        account = await Account.get_for_run(session, input_.get(_ACCOUNT_INPUT_KEY))
    instance, run_kwargs = _bind_instance(cls, subject=subject, input_=input_, account=account)
    instance._workflow_id = DBOS.workflow_id  # type: ignore[assignment]
    # The workflow's span names the subject of the run, so that a trace store groups the
    # runs of a subject.
    attributes = {"druks.run_id": instance._workflow_id}
    if cls.app:
        attributes["druks.app"] = cls.app
    if subject:
        attributes |= {
            "druks.subject_type": subject["type"],
            "druks.subject_id": str(subject["id"]),
        }
    trace.get_current_span().set_attributes(attributes)
    token = current_workflow.set(instance)
    # The run's account is ambient, as a request's is. A workspace reads the dispatcher
    # from it. A child run that the body starts belongs to it too.
    account_token = current_account_id.set(instance.account_id)
    try:
        return await _execute_run(
            instance._workflow_id,
            kind=cls.kind,
            subject=subject,
            account_id=instance.account_id,
            body=lambda: getattr(instance, cls._body_method)(**run_kwargs),
        )
    finally:
        current_account_id.reset(account_token)
        current_workflow.reset(token)
        await instance._reap_run()
        if instance._rig:
            # Not a step: DBOS starts no step in a cancelled run, and that run's key ends too.
            await instance._rig.revoke()


async def _dispatch_instance(cls: type[Workflow], _context: dict):
    # The cron tick runs no workflow of its own kind. It makes no Run row. It only
    # calls dispatch(), which starts the real run with a subject. It runs at body level,
    # not in a step. DBOS allows the child-start inside start() only from a workflow body.
    return await cls.dispatch()


async def _run_scheduled_instance(cls: type[Workflow], _context: dict):
    # The cron tick of a workflow with no dispatch() is the run itself, as the default
    # account.
    async with step_session() as session:
        account, _ = await cls._get_run_account(session, account_id=None)
    return await _run_instance(
        cls,
        subject=None,
        input_={_ACCOUNT_INPUT_KEY: account.id, _UNATTENDED_INPUT_KEY: True},
    )


# The DBOS workflow of each kind. A kind registers with DBOS one time. Its workflow asks the
# registry for the workflow of the kind when a run starts. So a class that takes the place of
# another of its kind registers nothing with DBOS.
_entries: dict[str, Callable] = {}
# How long a run waits for the workflow of its kind. The app server declares it when it
# connects.
_WORKFLOW_WAIT_SECONDS = 10 * 60


async def _wait_for_workflow(kind: str) -> type[Workflow]:
    """The workflow that runs as ``kind``. A run that wakes before the app server is connected
    waits for it, as a step waits for an app server that is down."""
    deadline = time.monotonic() + _WORKFLOW_WAIT_SECONDS
    while not (workflow := get_workflow(kind)):
        if time.monotonic() > deadline:
            raise FatalError(
                f"Druks has no workflow {kind}. The app server did not declare it in "
                f"{_WORKFLOW_WAIT_SECONDS // 60} minutes. Run `druks apps install`, then retry "
                "the run."
            )
        await asyncio.sleep(0.5)
    return workflow


def _ensure_entry(kind: str) -> Callable:
    """The DBOS workflow of ``kind``. It needs no workflow of that kind when it registers."""
    # A test can build a new DBOS registry, which knows no kind.
    if kind not in _entries or kind not in _get_or_create_dbos_registry().workflow_info_map:

        @DBOS.workflow(name=kind)
        async def _entry(subject: dict | None, input_: dict):
            try:
                cls = await _wait_for_workflow(kind)
            except FatalError as error:
                # No instance of the workflow exists, which records each other failure.
                await _record_failure(
                    DBOS.workflow_id,
                    subject=subject,
                    conversation_id=None,
                    failure=str(error),
                    code="",
                )
                raise
            return await _run_instance(cls, subject=subject, input_=input_)

        _entries[kind] = _entry
    return _entries[kind]


def register_live_kinds(kinds: list[str]) -> None:
    """Register the DBOS workflow of each of ``kinds``, the kinds of the live runs, when no
    workflow of this process has it. Else DBOS finds no workflow for such a run and leaves
    it where it is."""
    for kind in kinds:
        if kind not in _get_or_create_dbos_registry().workflow_info_map:
            _ensure_entry(kind)


def register_live_ticks(kinds: list[str]) -> None:
    """Register the DBOS workflow of the ticks of each of ``kinds``, as ``register_live_kinds``
    does for the runs."""
    for kind in kinds:
        # DBOS knows the tick of a task already.
        if f"{kind}{TICK_SUFFIX}" not in _get_or_create_dbos_registry().workflow_info_map:
            register_tick(kind, partial(_fire_schedule, kind))


def _register_entry(cls: type[Workflow]) -> None:
    # The NAME of the DBOS workflow, the kind, says which class this is. Recovery then finds
    # the class again by name. No checkpoint ever holds a class object. The workflow's output
    # is the run's result, which a caller that waits for the run reads with
    # DBOS.get_result_async.
    cls._entry = staticmethod(_ensure_entry(cls.kind))  # type: ignore[assignment]

    if cls.every:
        register_schedule(cls, partial(_fire_schedule, cls.kind))


async def _fire_schedule(kind: str, context: dict):
    cls = await _wait_for_workflow(kind)
    fire = _dispatch_instance if cls.dispatch else _run_scheduled_instance
    return await fire(cls, context)


def register_workflows() -> None:
    """Register each declared workflow with DBOS, which runs it in this process. A second
    call registers only the workflows that Python defined after the first. It also files the
    schedule of a workflow again when another class of its kind took it."""
    for workflow in iter_workflows():
        if "_entry" not in vars(workflow) or (workflow.every and not has_schedule(workflow)):
            _register_entry(workflow)


class CallCode:
    """What one call of an instruction needs from the code of its app: the prompt, and the
    meaning of the answer. ``step``, ``contract`` and ``context`` are those of the call. Core
    has a version of its own for an app whose code is in the app server."""

    def __init__(
        self,
        instruction: "Instruction",
        workflow: "Workflow",
        *,
        contract: type[InstructionOutput] | None,
        step: str | None,
        context: dict,
    ) -> None:
        if not (instruction.prompt or instruction.prompt_text):
            raise WorkflowError(
                f"instruction {instruction.id!r} has no prompt to render. Set its prompt= to "
                "the path of a template, or its prompt_text= to the prompt itself."
            )
        self.instruction = instruction
        self.workflow = workflow
        self.contract = contract or instruction.contract
        self.step = step
        self.context = context
        # What ``read_output`` finds in the answer of the agent.
        self.event: dict[str, str] = {}
        self.artifact: dict[str, str] = {}

    def get_schema(self) -> dict:
        return self.contract.model_json_schema()

    async def load(self, session: AsyncSession) -> None:
        """Read what the prompt needs from rows, before the box exists."""
        # A File argument that someone deleted, or that does not exist, stops the call
        # before the box exists. The workspace ships the rest when the box runs. The
        # template reads each file as its path in the VM.
        await check_files(session, list_files(self.context))
        self.prompt_context = await self.workflow.get_prompt_context(**self.context)
        self.template = await self.instruction.get_prompt_template(self.prompt_context)

    async def render(self, runner: Workspace, call_id: str) -> str:
        """The prompt, on the box of ``runner``. Druks uploads each File argument to the
        directory of the call there."""
        paths = {
            file.id: await file.upload(runner.host, call_id)
            for file in list_files(self.prompt_context)
        }
        return await self.render_with(self.template, self.prompt_context, runner, paths)

    async def render_with(
        self, template: "Template", context: dict, workspace: Workspace, paths: dict[str, str]
    ) -> str:
        """The text of ``template``. ``paths`` holds the path of each file on the box, by its
        id. A file of ``context`` reads as its path, at the top level or inside a list."""
        context_on_box = {}
        for key, value in context.items():
            if type(value) is File:
                context_on_box[key] = paths[value.id]
            elif type(value) is list:
                context_on_box[key] = [
                    paths[item.id] if type(item) is File else item for item in value
                ]
            else:
                context_on_box[key] = value
        context_on_box.setdefault("workflow", self.workflow)
        context_on_box["workspace"] = workspace
        return await template.render_async(**context_on_box)

    async def read_output(self, output: object, runner: Workspace, call_id: str) -> None:
        """Read ``output``, the answer of the agent, while the box of ``runner`` runs. Druks
        records each file that the answer names."""
        self.output, workspace_files = self.parse_output(output)
        if workspace_files:
            await self._save_files(workspace_files, runner, call_id)
        self.event, self.artifact = self.get_event_and_artifact(self.output)

    async def _save_files(self, files: list[File], runner: Workspace, call_id: str) -> None:
        async with step_session() as session:
            await runner.host.save_files(
                session, files, app=self.workflow.app, agent_call_id=call_id
            )

    def get_result(self) -> object:
        """What the call gives to the workflow."""
        return self.output.to_result()

    async def answer_prompt(self, question: Question) -> str:
        """The prompt, in the app server, from what core says about the sandbox."""
        context = await self.workflow.get_prompt_context(**self.context)
        if self.instruction.prompt_text:
            template = get_template_from_text(self.instruction.prompt_text)
        else:
            template = load_template(self.instruction.prompt, override=question.override)
        workspace = self.workflow.workspace_class(await self.workflow.subject)
        workspace.host = RemoteHost(question.ssh_username)
        return await self.render_with(template, context, workspace, question.paths)

    def answer_output(self, question: Question) -> dict:
        """What the output of the agent means, in the app server: the files that core must
        store first, or else the event and the artifact."""
        output, files = self.parse_output(question.output)
        # ast-grep-ignore: rule-2 -- None says that core stored no file yet.
        if files and question.files is None:
            return {"files": [file.path for file in files]}
        for file in files:
            file._hydrate(question.files[file.path])
        event, artifact = self.get_event_and_artifact(output)
        return {"event": event, "artifact": artifact}

    def parse_output(self, answer: object) -> tuple[InstructionOutput, list[File]]:
        """The answer of the agent as the contract, with the files that it names. An answer
        that does not fit fails with one reason for two readers: Druks gives it to the agent
        for its second try, and a run that fails shows it to a person."""
        workspace_files: list[File] = []
        try:
            output = self.contract.model_validate(
                answer, context={"workspace_files": workspace_files}
            )
        except pydantic.ValidationError as error:
            reasons = []
            for detail in error.errors():
                place = ".".join(map(str, detail["loc"]))
                reason = detail["msg"].removesuffix(".")
                if place:
                    reason = f"{place}: {reason}"
                if detail["type"] != "missing":
                    given = json.dumps(detail["input"], default=str)
                    if len(given) > _ANSWER_LENGTH:
                        given = given[: _ANSWER_LENGTH - 1] + "…"
                    reason += f" (the agent gave {given})"
                reasons.append(reason)
            id = self.instruction.id
            where = f"the step '{self.step}' of" if self.step else f"the instruction '{id}' in"
            raise HarnessInvalidOutputError(
                f"The agent of {where} the workflow '{self.workflow.kind}' gave an answer that "
                f"does not fit its outputs: {'; '.join(reasons)}. The answer must fit these "
                "outputs. When a workflow fails with this reason, start it again, or make "
                f"the prompt of the instruction '{id}' ask for these outputs."
            ) from error
        return output, workspace_files

    def get_event_and_artifact(
        self, output: InstructionOutput
    ) -> tuple[dict[str, str], dict[str, str]]:
        event = output.to_event()
        artifact = output.to_artifact()
        if event and not artifact:
            raise WorkflowError(
                f"{self.contract.__name__}.to_event() returned an event without an "
                "artifact. Implement to_artifact() for the saved result."
            )
        return event, artifact


def list_files(context: dict) -> list[File]:
    """Each file of the arguments of a call, at the top level or inside a list."""
    return [
        item
        for value in context.values()
        for item in (value if type(value) is list else [value])
        if type(item) is File
    ]


class RemoteHost:
    """The sandbox of a call, for the prompt that the app server makes. Only core reaches the
    sandbox itself."""

    def __init__(self, ssh_username: str) -> None:
        self.ssh_username = ssh_username

    def __getattr__(self, name: str) -> object:
        # Jinja and markupsafe ask an object for dunder names such as ``__html__``.
        if name.startswith("_"):
            raise AttributeError(name)
        raise WorkflowError(
            f"The prompt asks the sandbox for {name!r}, and the app server does not reach the "
            "sandbox. Read it in the prompt from the paths of the workspace, or run the app in "
            "web."
        )


async def check_files(session: AsyncSession, files: list[File]) -> list[File]:
    """``files`` with the facts of their rows. A file that someone deleted, or that does not
    exist, raises ``FileUnavailableError``."""
    found = []
    for file in files:
        record = await session.get(FileRecord, file.id)
        if not record or record.deleted_at:
            raise FileUnavailableError(
                f"file {file.id} is deleted or does not exist. Pass a file that exists."
            )
        file = File(id=file.id)
        file._hydrate(record)
        found.append(file)
    return found


@dataclass(frozen=True)
class Instruction:
    contract: type[InstructionOutput]
    # The display label for the settings UI. The attribute name shows when it is None.
    name: str | None = None
    # A short description of what the instruction does. The settings UI shows it.
    description: str = ""
    # The prompt template that ``run`` renders. It is None for an instruction that builds
    # its prompt inline and drives the harness itself, as planning does.
    prompt: str | None = None
    # The prompt itself, for an instruction of a manifest file, which has no template file.
    prompt_text: str | None = None
    # The declared run timeout in seconds. Each instruction can override it. None inherits
    # the harness default. How long a step can run is a fact about the task. The model
    # and the effort are the operator's, set in Settings.
    timeout: int | None = None
    # ``include_plugins=False`` skips the operator's plugin state for prompts
    # that use no MCP server.
    include_plugins: bool = True
    # ``include_mcp=False`` gives the call no MCP server, its sandbox no server entry and
    # no app of the subscription, for an instruction that reads untrusted content. None
    # gives a call as a saved agent the servers of that agent's services, and a call with
    # no saved agent no server.
    include_mcp: bool | None = True
    # The service secrets that the call's sandbox holds, ``(Acme.fields.api_key,)``.
    # Each is a placeholder that the secrets proxy replaces with the secret at the host of
    # the service.
    secrets: "tuple[ServiceField, ...]" = ()
    # The names of the skills that the call's sandbox holds, exactly. None gives each
    # enabled skill that the workspace names, or the whole enabled catalog. An empty tuple
    # gives no skill.
    skills: tuple[str, ...] | None = None
    # The saved browser session that the call drives, with the client that Druks starts
    # beside Chrome for it. The call gets the ``browser`` MCP server beside the
    # servers that it has anyway.
    # A session is mutable. It stays out of the instruction's hash.
    browser: "BrowserSession | None" = field(default=None, compare=False)
    browser_client: BrowserClient | None = None
    # ``allow_rig=True`` lets the call's agent ask for the rig that the workspace's
    # ``get_rig`` returns for the subject. The call gets the ``rig`` MCP server beside the
    # servers that it has anyway. Druks creates the rig when the agent asks, not before.
    allow_rig: bool = False
    # ``id`` is the instruction's durable key for the settings, the timeline, the registry
    # and the step name. It is ``<app>.<attribute>``, from the App that declares it.
    # ``app`` is the name of that App. __set_name__ reads both from the class. The loader
    # gives an instruction of a Workflow file the id ``<file name>.<instruction>``, and
    # no app.
    id: str = field(default="", init=False, compare=False)
    app: str | None = field(init=False, compare=False, default=None)
    _after_agent: list[Callable[..., Awaitable[str | None]]] = field(
        default_factory=list, init=False, compare=False, repr=False
    )

    def __post_init__(self) -> None:
        if self.prompt and self.prompt_text:
            raise TypeError(
                "An instruction takes prompt=, the path of a template, or prompt_text=, the "
                "prompt itself. Pass one of them."
            )
        if self.browser and self.browser_client != BrowserClient.PINCHTAB:
            raise TypeError(
                "An instruction with browser= needs browser_client=BrowserClient.PINCHTAB. "
                "Druks starts no other client for an agent call. Pass that client with "
                "browser=."
            )
        if self.browser_client and not self.browser:
            raise TypeError(
                "Instruction(browser_client=...) needs browser=, the session that it drives. "
                "Pass the session as browser=, or remove browser_client=."
            )
        _check_secrets(self.secrets)

    @property
    def has_own_browser(self) -> bool:
        """Whether a manifest file declares the browser with the instruction. The session of
        an app has a name, from the class that declares it."""
        return bool(self.browser) and not self.browser.name

    def __set_name__(self, owner: type, attribute: str) -> None:
        if self.id:  # The App already declares this instruction under another name.
            return
        self.register(owner.instructions, f"{owner.name}.{attribute}", app=owner.name)

    def register(self, registry: Registry, id: str, *, app: str | None = None) -> None:
        """File the instruction in ``registry`` under ``id``. ``app`` is the name of the
        App that holds it, and it is None for an instruction of a Workflow file or of
        a Step file."""
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "app", app)
        registry.register(self)

    @classmethod
    def get(cls, id: str) -> "Instruction":
        """The instruction registered as ``id``, ``<app>.<attribute>``. Its app loads first
        when no instruction has that id yet."""
        if not get_instruction(id):
            resolve_app(id.partition(".")[0])
        instruction = get_instruction(id)
        if not instruction:
            raise ObjectNotFound("instruction", {"id": id})
        return instruction

    def after_agent(
        self, hook: Callable[..., Awaitable[str | None]]
    ) -> Callable[..., Awaitable[str | None]]:
        """When this agent ends its turn, call ``hook(prompt=..., workspace=...)``. Druks
        sends the text that it returns to the agent as one more turn."""
        self._after_agent.append(hook)
        return hook

    async def get_config(self) -> AgentConfig:
        """How this instruction runs for the current run's actor. Druks reads it from
        the settings at each call."""
        workflow = current_workflow.get(None)
        if not workflow:
            raise WorkflowError(
                f"instruction {self.id!r} reads its config only inside a workflow. "
                "Call it from a workflow."
            )
        return await get_config(db_session(), agent_name=self.id, account_id=workflow.account_id)

    async def get_prompt_template(self, context: dict) -> "Template":
        """The template of the prompt, for ``context``, what ``get_prompt_context`` of the
        workflow gives. A repository of the context can override the template of
        ``prompt``."""
        if self.prompt_text:
            return get_template_from_text(self.prompt_text)
        # The override lookup reads the repository's credential from a row.
        return await get_template(self.prompt, repo=context.get("repo"))

    async def __call__(
        self,
        *,
        contract: type[InstructionOutput] | None = None,
        agent_id: str | None = None,
        step: str | None = None,
        secrets: "tuple[ServiceField | SandboxSecret, ...]" = (),
        agent_services: Sequence[str] | None = None,
        _code: "CallCode | None" = None,
        _grants: dict | None = None,
        **context: object,
    ):
        """Run the instruction as a durable step in the current workflow. Return its parsed
        output, as in ``await MyApp.summarize(...)``. Druks always memoizes the
        run, in a step of its own or in the @step that it is already inside. The workflow
        id comes from the workflow. Every other argument is prompt context.

        ``contract`` overrides the output contract for this call, including schema
        generation and validation. ``agent_id`` runs the call as that saved agent: with
        its prompt, its model, its billing, and only its skills and its services. ``step``
        names the checkpoint of the call, ``<kind>.step.<step>``, so that two calls of one
        instruction in a run are two checkpoints. With no ``step``, the checkpoint is
        ``<kind>.agent.<id>``. ``secrets`` names the secrets of this call, as
        ``Workflow.exec`` takes them. The sandbox holds them beside the secrets that the
        instruction declares. ``agent_services`` keeps only the services of the saved
        agent that it names: the MCP server and the sign-in of each one. An empty
        ``agent_services`` keeps none. Each name is a service that the agent lists, and
        only a call with ``agent_id`` takes it. The ``browser`` and the ``rig`` servers
        of the instruction stay. ``_code`` is the code of an app in the app server, for a call
        that core runs for it. ``_grants`` names what a step of a manifest file can use, and
        core makes ``secrets`` from it for a call in the app server."""
        _check_secrets(secrets)
        if not self.id:
            # A loose instruction belongs to no App. Its settings, its registry entry and the
            # record of its call then all key on nothing.
            raise WorkflowError("An instruction runs under its own id. Declare it on an App.")
        workflow = current_workflow.get(None)
        if not workflow:
            raise WorkflowError(
                f"instruction {self.id!r} runs only inside a workflow. Call it from a workflow."
            )
        if step and _in_step.get():
            raise WorkflowError(
                f"instruction {self.id!r} got step={step!r} inside a @step. The @step around "
                "the call is its checkpoint. Remove step=, or call the instruction in the "
                "workflow body."
            )
        name = f"step.{step}" if step else f"agent.{self.id}"
        if replay := _get_replay(f"The instruction {self.id}"):
            result = await self._ask_core(
                replay,
                name,
                CallCode(self, workflow, contract=contract, step=step, context=context),
                agent_id=agent_id,
                secrets=secrets,
                agent_services=agent_services,
                grants=_grants,
            )
            workflow.journal.add(result)
            return result
        checkpoint = f"{workflow.kind}.{name}"

        async def _invoke(last_failure: str):
            with trace.get_tracer(__name__).start_as_current_span(
                f"agent_call {self.id}",
                # A call inside a @step names its run as well.
                attributes={"druks.agent": self.id, "druks.run_id": workflow.workflow_id},
            ):
                return await self._run(
                    workflow_id=workflow.workflow_id,
                    contract=contract,
                    agent_id=agent_id,
                    last_failure=last_failure,
                    step=step,
                    secrets=secrets,
                    agent_services=agent_services,
                    _code=_code,
                    **context,
                )

        last_failure = ""
        if _in_step.get():
            transient_retry_index = 0
            while True:
                try:
                    # The @step around the call memoizes it.
                    return await _invoke(last_failure)
                except HarnessError as error:
                    last_failure = str(error)
                    # Only a transient error retries here, on the error's own schedule. A
                    # quota wait can last hours. A wait that long must not be inside a held
                    # step. A quota error then fails here. It does not sleep.
                    if error.retry is not Retry.TRANSIENT or transient_retry_index >= len(
                        error.retry_delays
                    ):
                        raise
                    delay = error.retry_delays[transient_retry_index]
                    transient_retry_index += 1
                    # The sleep is a plain one. Nothing checkpoints inside a step. A crash runs
                    # the whole step around it again from attempt one anyway.
                    await asyncio.sleep(delay * random.uniform(0.9, 1.1))

        transient_retry_index = 0
        has_waited_without_reset = False
        while True:
            try:
                result = await DBOS.run_step_async(
                    # A cancel of the run stops the call while its agent runs.
                    StepOptions(name=checkpoint, preemptible=True),
                    _invoke,
                    last_failure,
                )
            except BrowserProfileNeededError as error:
                await workflow._wait_for_browser(error)
                continue
            except HarnessError as error:
                last_failure = str(error)
                if error.retry is Retry.TRANSIENT:
                    # One retry for each delay on the error's own schedule. After the last
                    # delay, the failure is final.
                    if transient_retry_index >= len(error.retry_delays):
                        raise
                    delay = error.retry_delays[transient_retry_index]
                    transient_retry_index += 1
                    # Druks adds jitter, so that a provider outage does not wake every run at the
                    # same time.
                    wait_seconds = delay * random.uniform(0.9, 1.1)
                elif error.retry is Retry.QUOTA:
                    # A usage scrape of the subscription says when the limit is over.
                    wait = await DBOS.run_step_async(
                        StepOptions(name=f"{checkpoint}.retry_wait"),
                        _quota_wait,
                        self,
                        workflow.account_id,
                        agent_id,
                    )
                    # When no scrape says when the limit is over, the call runs only one
                    # more time.
                    if has_waited_without_reset and not wait["resumes_at"]:
                        raise
                    has_waited_without_reset = not await self._wait_out_quota(
                        workflow=workflow, wait=wait, agent_id=agent_id, checkpoint=checkpoint
                    )
                    continue
                else:
                    # The error is permanent or unclassified. Druks never retries it.
                    raise
                # A long sleep must not hold a VM. The next attempt builds its workspace
                # again from git, as after a gate park.
                if wait_seconds >= _REAP_BEFORE_WAIT_SECONDS:
                    await workflow._reap_run()
                # The sleep is durable. Its end time checkpoints at this point. A restart then
                # resumes with the rest of the wait. A replay skips the sleep entirely.
                await DBOS.sleep_async(wait_seconds)
            else:
                # Only a call at body level adds its result to the journal, on the first pass
                # and on a replay. A call inside a step returns early. On replay, its
                # memoized step skips it.
                workflow.journal.add(result)
                return result

    async def _ask_core(
        self,
        replay: Replay,
        name: str,
        code: "CallCode",
        *,
        agent_id: str | None,
        secrets: "tuple[ServiceField | SandboxSecret, ...]",
        agent_services: Sequence[str] | None,
        grants: dict | None,
    ) -> object:
        """The call in the app server. Core runs the agent. While it does, it asks for the
        prompt and for the meaning of the answer, and the app server gives them from ``code``."""
        workflow = code.workflow
        refused = {
            # Druks gives a workflow of a file its workspace class.
            "a workspace class of its own": not workflow.manifest
            and workflow.workspace_class not in (Workspace, RepoWorkspace),
            "an after_agent hook": self._after_agent,
            "allow_rig": self.allow_rig,
            "browser": self.browser and not self.has_own_browser,
            "a SandboxSecret": any(type(secret) is SandboxSecret for secret in secrets),
        }
        for part, is_used in refused.items():
            if is_used:
                raise WorkflowError(
                    f"instruction {self.id!r} uses {part}, which the app server does not have. "
                    "The app must run in web."
                )

        async def describe() -> dict:
            context = await workflow.get_prompt_context(**code.context)
            checkout = None
            if workflow.workspace_class is RepoWorkspace:
                subject = await workflow.subject
                checkout = {"repo": subject.repo, "ref": subject.ref}
            return {
                "id": self.id,
                "step": code.step,
                "schema": code.get_schema(),
                "agent_id": agent_id,
                "agent_services": agent_services,
                "declared_secrets": [secret.id for secret in self.secrets],
                "secrets": [secret.id for secret in secrets],
                "grants": grants,
                "checkout": checkout,
                "files": list(dict.fromkeys(file.id for file in list_files(context))),
                # A repository can override the template, and core reads the override.
                "prompt": self.prompt,
                "repo": context.get("repo"),
            }

        async def prepare() -> dict:
            question = replay.call.question
            token = _in_step.set(True)
            try:
                async with autocommit_session():
                    if not question:
                        return await describe()
                    if question.asks == "prompt":
                        return {"text": await code.answer_prompt(question)}
                    return code.answer_output(question)
            except Exception as error:
                # Core fails the call with it, and the body gets it from the history.
                logger.exception("The instruction %s failed.", self.id)
                return {"error": dump_error(error)}
            finally:
                _in_step.reset(token)

        done = await replay.ask_core("instruction", name, prepare)
        output, files = replay.read_saved(
            replay.position - 1, lambda: code.parse_output(done["output"])
        )
        for file in files:
            file._hydrate(SavedFile.model_validate(done["files"][file.path]))
        return output.to_result()

    async def _wait_out_quota(
        self, workflow, wait: dict, agent_id: str | None, checkpoint: str
    ) -> bool:
        """Sleep until the usage limit that refused the call is over. Return whether a usage
        scrape said when that is. During the sleep, the run reads the usage again each hour,
        and when an account, a model, or a billing changes. The run tells each time that
        differs from the last one. The call runs at once when the limit is over, or when the
        agent switched. ``checkpoint`` is the name of the checkpoint of the call."""
        told_time = None
        while wait["wait_seconds"] > 0:
            if wait["resumes_at"] and wait["resumes_at"] != told_time:
                told_time = wait["resumes_at"]
                await set_run_phase("waiting_for_quota", ends_at=told_time)
                if workflow.conversation_id:
                    await _post_to_chat(
                        workflow.workflow_id,
                        name="chat.report_quota_wait",
                        post=partial(report_quota_wait, resumes_at=told_time),
                    )
                if wait["wait_seconds"] > _QUOTA_LONG_WAIT_SECONDS:
                    await _notify_quota_wait(workflow.workflow_id, workflow._subject, told_time)
            elif wait["looks_again_at"]:
                # No scrape says when the limit is over, so the run page shows when the run
                # looks again.
                await set_run_phase("waiting_for_quota", ends_at=wait["looks_again_at"])
            is_woken = await workflow.sleep(
                min(wait["wait_seconds"], _QUOTA_READ_AGAIN_SECONDS),
                label="waiting_for_quota",
                until=_QUOTA_TOPIC,
            )
            # The sleep reached the time that the run told, so the call runs.
            if told_time and not is_woken and wait["wait_seconds"] <= _QUOTA_READ_AGAIN_SECONDS:
                break
            # Every run that waits gets the wake. The step says how long this run still waits.
            # A replay then waits in the same way.
            wait = await DBOS.run_step_async(
                StepOptions(name=f"{checkpoint}.wait_remaining"),
                _quota_wait,
                self,
                workflow.account_id,
                agent_id,
                wait,
            )
        if told_time and workflow.conversation_id:
            await _post_to_chat(
                workflow.workflow_id, name="chat.report_quota_resume", post=report_quota_resume
            )
        return bool(told_time)

    async def _get_config(
        self, session: AsyncSession, account_id: str | None, agent_id: str | None
    ) -> AgentConfig:
        """How one call runs: as its saved agent, or by this instruction's settings for the
        account when it has no saved agent."""
        if agent_id:
            config = await (await Agent.get(session, id=agent_id)).get_config(session)
            # A saved agent reads its credential without the run's account.
            await check_billing(session, account_id, config.model, config.billing)
            return config
        return await get_config(session, agent_name=self.id, account_id=account_id)

    @classmethod
    async def wake_runs_waiting_for_quota(cls, session: AsyncSession) -> None:
        """Wake every run that waits for the end of a quota window, so that it reads its
        agent's provider and account again. The wake commits with the session."""
        running_ids = await session.scalars(
            select(Run.id).where(Run.state == RunState.RUNNING.value)
        )
        for run_id in running_ids:
            if (
                await DBOS.get_event_async(run_id, _WAITING_ON_EVENT, timeout_seconds=0)
                == _QUOTA_TOPIC
            ):
                await session.run_sync(
                    get_dbos_client().send_in_transaction,
                    destination_id=run_id,
                    message={},
                    topic=_QUOTA_TOPIC,
                )

    async def _run(
        self,
        *,
        workflow_id: str,
        contract: type[InstructionOutput] | None = None,
        agent_id: str | None = None,
        last_failure: str = "",
        step: str | None = None,
        secrets: "tuple[ServiceField | SandboxSecret, ...]" = (),
        agent_services: Sequence[str] | None = None,
        _code: "CallCode | None" = None,
        **context,
    ):
        """The raw execution: read what the call needs, provision or attach a host,
        run the harness, record the call. ``__call__`` makes the call durable and handles a
        call inside a step. Each read is a unit of work of its own. No connection then stays
        idle through the boot, the preparation, or the run."""
        workflow = current_workflow.get()
        code = _code or CallCode(self, workflow, contract=contract, step=step, context=context)
        # The span that __call__ opened for this call.
        span = trace.get_current_span()
        if db_session.registry.has():
            # An agent call is a durability boundary. Its effects do not roll back. The work
            # of the step around it then commits at this point. It does not wait in an open
            # transaction through the run.
            await db_session().commit()
        artifact_dir = get_settings().artifacts_dir / f"run-{workflow_id}"
        engine = _step_engine()

        async with step_session() as session:
            # Refuse a call that cannot run here, before Druks provisions a VM. If Druks does
            # not refuse it here, the call fails with a 401 in the middle of the run.
            config = await self._get_config(
                session, account_id=workflow.account_id, agent_id=agent_id
            )
            call_id = config.harness_class.mint_run_id(call_id=None)
            running_call = await AgentCall.lookup_running(
                session, run_id=workflow_id, agent=self.id
            )
            # The workflow that asks its person for a browser profile.
            borrower = None
            if (
                self.browser
                and workflow.account.kind == AccountKind.OPERATOR
                and not workflow._is_unattended
            ):
                borrower = workflow.kind
            # A later call of the instruction in a run is the next round of the same task.
            # It continues the session of the last call that succeeded, when the harness can
            # continue that session with the credential of this call. A call that borrows
            # the browser of one site runs on a box of its own, and a call from an
            # after-agent hook is no next round. Each starts a session.
            continued_session = None
            # The call that a usage limit stopped, when this call continues its session.
            stopped_call = None
            retry_prompt = RETRY_PROMPT
            session_filename = config.harness_class.session_filename
            # The instruction of a manifest file: its browser opens each site, and it
            # starts at the first page that the agent opens.
            is_multi_site = bool(self.browser and self.browser.is_multi_site)
            can_continue_session = (
                bool(session_filename)
                and (not self.browser or is_multi_site)
                and not _hooked_workspace.get()
            )
            if can_continue_session:
                # Count the calls that succeeded or failed: a call that a stopped process left
                # running did neither, so the attempt after it picks the same session.
                calls = [
                    call
                    for call in await AgentCall.list_for_run(session, workflow_id)
                    if call.agent == self.id
                    and call.status in (AgentCallStatus.SUCCEEDED, AgentCallStatus.FAILED)
                ]
                sessions = [
                    artifact_dir / call.id / session_filename
                    for call in calls
                    if call.status == AgentCallStatus.SUCCEEDED
                ]
                if (
                    sessions
                    and sessions[-1].is_file()
                    and config.harness_class.can_continue(sessions[-1], config.identity)
                ):
                    continued_session = sessions[-1]
                # The retry after a usage limit, or after a result that Druks refused,
                # continues the session of the call that failed, so the agent does not do
                # the work of that call again.
                if last_failure and calls and calls[-1].failure_code in _CONTINUED_RETRY_PROMPTS:
                    failed_session = artifact_dir / calls[-1].id / session_filename
                    if failed_session.is_file() and config.harness_class.can_continue(
                        failed_session, config.identity
                    ):
                        continued_session = failed_session
                        retry_prompt = _CONTINUED_RETRY_PROMPTS[calls[-1].failure_code]
                        stopped_call = calls[-1]
        model = config.model
        span.set_attributes({"druks.harness": config.harness, "druks.model": model})
        subscription_id = config.subscription.id if config.subscription else None
        api_key_id = config.api_key.id if config.api_key else None

        # The gate registers the call from provisioning through execution. The rotation of
        # the subscription waits until the call ends. A key never rotates.
        gate = nullcontext()
        if subscription_id:
            gate = sandbox_gate.use(subscription_id, call_id)
        borrow = nullcontext()
        if self.browser:
            borrow = AgentBrowser.lend(
                self.browser,
                self.browser_client,
                account_id=workflow.account_id,
                workflow=borrower,
                # The box of a call that a stopped process left holds the key of that
                # call. With the same key, this attempt finds that box again.
                call_id=running_call.id if is_multi_site and running_call else call_id,
            )
        rig_loan = nullcontext()
        async with step_session():
            rig_sandbox = await workflow.workspace_class.get_rig(await workflow.subject)
        if rig_sandbox:
            rig_loan = AgentRig.lend(
                rig_sandbox,
                account_id=workflow.account_id,
                run_id=workflow_id,
                is_allowed=self.allow_rig,
                lease_seconds=config.timeout + RIG_LEASE_MARGIN_SECONDS,
            )
        async with gate, contextlib.AsyncExitStack() as browser_loan, rig_loan as lent_rig:
            lent_browser = await browser_loan.enter_async_context(borrow)
            await set_run_phase("provisioning_vm")
            async with step_session() as session:
                # The session reads everything that the box and the prompt need from rows,
                # before the box exists. The workspace takes it to the box.
                subject = await workflow.subject
                workspace_class = workflow.workspace_class
                workspace = workspace_class(subject)
                agent = await Agent.get(session, id=agent_id) if agent_id else None
                # ast-grep-ignore: rule-2 -- An empty list keeps no service, and None keeps all.
                if agent_services is not None:
                    if not agent:
                        raise FatalError(
                            f"instruction {self.id!r} got agent_services, and the call has no "
                            "saved agent. agent_services keeps fewer of the services of a "
                            "saved agent. Pass agent_id, or remove agent_services."
                        )
                    unlisted = [name for name in agent_services if name not in agent.services]
                    if unlisted:
                        raise FatalError(
                            f"instruction {self.id!r} got agent_services that the agent "
                            f"{agent.name!r} does not list: {', '.join(unlisted)}. A call keeps "
                            "only services of its agent. Remove each one from agent_services, "
                            "or add it to the services of the agent."
                        )
                elif agent:
                    agent_services = agent.services
                has_mcp = self.include_mcp
                # ast-grep-ignore: rule-2 -- None differs from False: it follows the saved agent.
                if self.include_mcp is None:
                    # With no saved agent, the call would reach every registry server.
                    has_mcp = bool(agent)
                mcp_servers = ()
                mcp_secret_refs = []
                if has_mcp:
                    mcp_servers, mcp_secret_refs = await workspace_class.get_all_mcp_servers(
                        session,
                        subject=subject,
                        account_id=workflow.account_id,
                        # A saved agent reaches only the services that it lists, and the
                        # call only those that it keeps.
                        services=agent_services,
                    )
                if lent_browser:
                    server, secret = lent_browser
                    mcp_servers = (*mcp_servers, server)
                    mcp_secret_refs = [*mcp_secret_refs, secret]
                if lent_rig:
                    server, secret, rig = lent_rig
                    # Every call names the key, also a call without allow_rig. The rig then
                    # never changes the secrets of a call, and the warm box stays. Only a
                    # call with allow_rig gets the tool.
                    mcp_secret_refs = [*mcp_secret_refs, secret]
                    if self.allow_rig:
                        mcp_servers = (*mcp_servers, server)
                    workflow._rig = rig
                # An optional service that is not connected gives the box no declared
                # secret. A secret of the call always needs its card.
                declared = [
                    secret
                    for secret in self.secrets
                    if secret.service.required or await secret.service.is_connected()
                ]
                service_refs, env = await _get_secret_refs((*declared, *secrets))
                env = {**env, **config.env}
                workspace_secrets = await workspace_class.get_secrets(subject)
                refs = [
                    *config.secret_refs,
                    *service_refs,
                    *(SecretRef.from_secret(secret) for secret in workspace_secrets),
                    *mcp_secret_refs,
                ]
                agent_prompt = ""
                # The workspace's own credentials prepare the box before any sign-in does, so
                # that the co-author line of a sign-in is the one that stays.
                connections = []
                for secret in workspace_secrets:
                    row = await session.get(VaultSecret, secret.secret_id)
                    service = service_registry.get(row.audience_name)
                    if service and row.audience == Audience.service(service.slug):
                        connections.append(Connection(service, row))
                if agent:
                    agent_prompt = await agent.get_prompt(
                        await Lesson.list_for_agent(session, agent)
                    )
                    account = await session.get(Account, workflow.account_id)
                    # Only an operator holds sign-ins of their own.
                    if account.kind == AccountKind.OPERATOR:
                        # The token that the workflow gives the box reaches less than the
                        # sign-in of the person, so it stays.
                        held = {ref.name for ref in refs}
                        services = [name for name in agent_services if name not in held]
                        sign_in_connections = await list_connections(session, account, services)
                        refs.extend(
                            [
                                SecretRef(
                                    name=connection.service.slug,
                                    secret_id=connection.id,
                                    host=await connection.service.get_host(),
                                )
                                for connection in sign_in_connections
                            ]
                        )
                        connections.extend(sign_in_connections)
                        sign_ins = await list_sign_ins(session, account, services)
                        if sign_ins:
                            facts = await render_prompt("chat/_sign_ins.md", sign_ins=sign_ins)
                            # The facts follow the list of the lessons, so a heading
                            # keeps them apart.
                            agent_prompt = (
                                f"{agent_prompt}\n\nThe person's sign-ins:\n{facts.strip()}"
                            )
                await code.load(session)
                harness = config.harness_class(
                    model=config.model,
                    fast_mode=config.fast_mode,
                    effort=config.effort,
                    continued_session=continued_session,
                    prices=await ProviderCatalog.get_prices(
                        session, config.model.partition("/")[0]
                    ),
                )
                if agent:
                    # An agent with no skills gets none, not the whole catalog.
                    skills = await agent.list_enabled_skills(session)
                # ast-grep-ignore: rule-2 -- An empty tuple gives no skill, and None gives all.
                elif self.skills is not None:
                    enabled = {skill.name for skill in await Skill.list_enabled(session)}
                    if missing := [name for name in self.skills if name not in enabled]:
                        raise FatalError(
                            f"instruction {self.id!r} lists skills that are not added or are "
                            f"disabled: {', '.join(missing)}. Add and enable each one in "
                            "Settings → Skills."
                        )
                    skills = self.skills
                else:
                    skills = [
                        skill.name
                        for skill in await Skill.list_delivered(
                            session, await workspace_class.get_skills(subject)
                        )
                    ]
                manifest = await harness.get_manifest(
                    session, mcp_servers=mcp_servers, skills=skills
                )
            if hooked_workspace := _hooked_workspace.get():
                # The hooked agent holds its box until the hook answers, so a call from the hook
                # runs there. Agents that all wait for one more box never free one.
                hooked_host = hooked_workspace.host
                if (
                    config.secrets_hash != hooked_host.secrets_hash
                    or not {ref.key for ref in refs} <= hooked_host.secret_ref_keys
                ):
                    raise WorkflowError(
                        f"instruction {self.id!r} runs in the sandbox of the agent that its hook "
                        "follows, and that sandbox lacks a secret of the call. Give both "
                        "instructions the same provider and billing. The call can use no browser, "
                        "service, or secret that the hooked agent does not have."
                    )
                box = nullcontext(hooked_workspace)
            else:
                # The box of a call that borrows the browser of one site holds the key of
                # the call. The box then belongs to the call. It is never the warm box. No
                # other attempt resumes it.
                scope = self.id
                host_id = None
                if self.browser and not is_multi_site:
                    scope = call_id
                else:
                    host_id = await workflow._lease_host(config, refs, env)
                box = workflow._workspace(
                    host_id=host_id,
                    step=scope,
                    refs=refs,
                    workspace=workspace,
                    secrets=config.secrets,
                    secrets_hash=config.secrets_hash,
                    env=env,
                )

            # When the call has a host to run on, record it as RUNNING, so that the live step
            # shows while the agent runs. The id of the call names its transcript directory
            # on disk. Then finish the call. If the run raised after the call started, fail the
            # call instead. A provisioning failure happens before this point and records no
            # call.
            async with box as runner:
                # The running call's box is this box when its identity found it again. This
                # attempt then continues that call, under its id. It does not start a
                # second agent beside it. When the box does not exist, the call starts again on a
                # new box.
                if running_call and running_call.sandbox_host_id == runner.host_id:
                    call_id = running_call.id
                    resume_from = running_call
                    runner.is_ready = True
                else:
                    resume_from = None
                    # The files of the stopped call come back before prepare(). It then finds
                    # them as it finds the files on a box that the run keeps.
                    if stopped_call:
                        work_archive = artifact_dir / stopped_call.id / _WORK_ARCHIVE_FILENAME
                        if work_archive.is_file():
                            try:
                                await runner.host.upload_work_files(local=work_archive)
                                retry_prompt = USAGE_LIMIT_FILES_BACK_RETRY_PROMPT
                            except Exception as error:  # noqa: BLE001 — the call runs without them
                                logger.warning(
                                    "Druks could not put back the files of agent call %s: %s",
                                    stopped_call.id,
                                    error,
                                )
                if lent_rig and self.allow_rig:
                    # The rig tool binds this box to the rig.
                    await rig.save(runner.host_id)

                prompt = await code.render(runner, call_id)
                if agent_prompt:
                    prompt = f"{agent_prompt}\n\n{prompt}"
                hooks = {}
                if self._after_agent:
                    hooks["after_agent"] = partial(
                        self._run_after_agent,
                        harness=config.harness_class,
                        prompt=prompt,
                        workspace=runner,
                    )
                if last_failure:
                    prompt = f"{prompt}\n\n{retry_prompt.format(failure=last_failure)}"
                if resume_from:
                    await set_run_phase("agent_running")
                    attempt = runner.host.resume_agent(
                        harness,
                        agent=self.id,
                        artifact_dir=artifact_dir,
                        call_id=call_id,
                        started_at=resume_from.started_at,
                        timeout=config.timeout,
                        hooks=hooks,
                    )
                else:
                    if not runner.is_ready:
                        await runner.prepare()
                        for connection in connections:
                            await connection.service.prepare_sandbox(runner.host, connection)
                        runner.is_ready = True
                    await set_run_phase("agent_running")
                    await AgentCall.start(
                        engine,
                        call_id=call_id,
                        run_id=workflow_id,
                        model=model,
                        harness=harness.name,
                        agent=self.id,
                        host_id=runner.host_id,
                        subscription_id=subscription_id,
                        api_key_id=api_key_id,
                    )
                    attempt = runner.run_agent(
                        harness=harness,
                        manifest=manifest,
                        timeout=config.timeout,
                        identity=config.identity,
                        # The subscription's connectors are MCP servers too, and an
                        # instruction without MCP reads untrusted content.
                        include_apps=config.include_apps and self.include_mcp is not False,
                        agent=self.id,
                        prompt=prompt,
                        schema=code.get_schema(),
                        artifact_dir=artifact_dir,
                        call_id=call_id,
                        include_plugins=self.include_plugins,
                        mcp_servers=mcp_servers,
                        hooks=hooks,
                    )
                try:
                    result = await attempt
                    # The end of the loan raises when the agent ended its turn for an
                    # Allow or a sign-in. That turn has no output to check.
                    if is_multi_site:
                        await browser_loan.aclose()
                except BaseException as error:
                    # The host writes the cost of an agent that it stopped for a cancel.
                    cost_usd, cost_metadata = read_cost(artifact_dir / call_id)
                    await AgentCall.fail(
                        engine,
                        call_id=call_id,
                        error=error,
                        failure_code=None,
                        cost_usd=cost_usd,
                        cost_metadata=cost_metadata,
                    )
                    raise
                if usage := normalize_token_usage(result.cost_metadata):
                    span.set_attributes(
                        {f"druks.usage.{name}": count for name, count in usage.items()}
                    )
                # A call can cost nothing. Its cost is then 0.0.
                # ast-grep-ignore: rule-2
                if result.cost_usd is not None:
                    span.set_attribute("druks.cost_usd", result.cost_usd)
                if result.error:
                    await AgentCall.finish(engine, call_id=call_id, result=result)
                    # The wait for the limit releases this box. The call after the wait
                    # continues this session, and gets back the files of the agent. A call
                    # inside a step does not wait, so it saves nothing.
                    if (
                        can_continue_session
                        and not _in_step.get()
                        and result.error.retry is Retry.QUOTA
                    ):
                        try:
                            await runner.host.download_work_files(
                                local=artifact_dir / call_id / _WORK_ARCHIVE_FILENAME
                            )
                        except Exception as error:  # noqa: BLE001 — the limit error stands
                            logger.warning(
                                "Druks kept no files of agent call %s for the call after its "
                                "usage limit: %s",
                                call_id,
                                error,
                            )
                    raise result.error
                try:
                    await code.read_output(result.output, runner, call_id)
                    await AgentCall.finish(engine, call_id=call_id, result=result)
                except HarnessInvalidOutputError as error:
                    # The retry finds the refused call by its code and continues its session.
                    await AgentCall.fail(
                        engine,
                        call_id=call_id,
                        error=error,
                        failure_code=error.code,
                        cost_usd=result.cost_usd,
                        cost_metadata=result.cost_metadata,
                    )
                    raise
                except BaseException as error:
                    await AgentCall.fail(
                        engine,
                        call_id=call_id,
                        error=error,
                        failure_code=None,
                        cost_usd=result.cost_usd,
                        cost_metadata=result.cost_metadata,
                    )
                    raise

        if code.artifact:
            async with step_session() as session:
                await Artifact.record(
                    session,
                    call_dir=artifact_dir / call_id,
                    call_id=call_id,
                    event=code.event,
                    **code.artifact,
                )
        return code.get_result()

    async def _run_after_agent(
        self, *, harness: type["Harness"], prompt: str, workspace: Workspace
    ) -> str:
        # The hooks run inside the hooked call's step. An agent call in a hook then replays
        # with that step. It takes no checkpoint of its own.
        step_token = _in_step.set(True)
        workspace_token = _hooked_workspace.set(workspace)
        try:
            # The hooks run in the box work, through its session.
            texts = [await hook(prompt=prompt, workspace=workspace) for hook in self._after_agent]
        finally:
            _in_step.reset(step_token)
            _hooked_workspace.reset(workspace_token)
        return harness.get_after_agent_reply("\n\n".join(text for text in texts if text))


async def _quota_wait(
    instruction: Instruction,
    account_id: str | None,
    agent_id: str | None,
    previous_wait: dict | None = None,
) -> dict:
    """How long a call that a usage limit refused waits before it runs again, and the time
    that the run tells for it. Each usage scrape of its subscription gives that time: one
    minute after the limit resets. ``previous_wait`` is the wait so far, when the run looks
    again during it. A scrape that shows no exhausted window that stops the model ends the
    wait. With no time, the run looks again once, five minutes after the refusal. It runs
    as a step of its own, so that a replay waits in the same way and does not poll the usage
    again."""
    now = datetime.now(UTC)
    async with step_session() as session:
        try:
            config = await instruction._get_config(
                session, account_id=account_id, agent_id=agent_id
            )
        except HarnessError:
            if not previous_wait:
                raise
            # A configuration that Druks cannot read says nothing, so the wait so far holds.
            # The call at the end of the wait fails when Druks still cannot read it.
            config = None
            wait = {fact: previous_wait[fact] for fact in ("model", "billing", "identity")}
        else:
            wait = {"model": config.model, "billing": config.billing, "identity": config.identity}
            # Another account, model, or billing calls at once.
            if previous_wait and any(previous_wait[fact] != wait[fact] for fact in wait):
                return {**wait, "wait_seconds": 0, "resumes_at": None, "looks_again_at": None}
        resumes_at = previous_wait["resumes_at"] if previous_wait else None
        if config and config.subscription:
            provider_id = config.model.partition("/")[0]
            provider = get_provider(provider_id)
            if not provider.has_usage(config.subscription):
                raise HarnessUsageLimitError(
                    f"A usage limit of the {provider.label} subscription refused the call. "
                    "Druks cannot read the usage of this subscription, so it does not know "
                    "when the limit resets. Start the workflow again after the reset."
                )
            scrape = await UsageScrape.latest_for(
                session, provider_id=provider_id, account_id=config.charged_account_id
            )
            if not scrape or (now - scrape.scraped_at).total_seconds() >= _USAGE_FRESH_SECONDS:
                await provider.poll_usage(session, config.subscription)
                scrape = await UsageScrape.latest_for(
                    session, provider_id=provider_id, account_id=config.charged_account_id
                )
            # A scrape that failed says nothing, so the wait so far holds.
            if scrape.parse_ok:
                limit_resets_at = scrape.get_limit_resets_at(config.model)
                if limit_resets_at:
                    # Anthropic gives the reset of a window up to two seconds away from its
                    # whole minute, differently in each scrape. The nearest minute is the same
                    # in each scrape. It can come before the reset, so the call runs one
                    # minute after it.
                    reset_minute = (limit_resets_at + timedelta(seconds=30)).replace(
                        second=0, microsecond=0
                    )
                    resumes_at = reset_minute + timedelta(minutes=1)
                else:
                    resumes_at = None
    wait_seconds = 0
    looks_again_at = None
    if resumes_at:
        # Druks adds jitter, so that the reset of one window does not start every call at the
        # same time.
        wait_seconds = max(0, (resumes_at - now).total_seconds()) + random.uniform(0, 60)
    elif not previous_wait:
        looks_again_at = now + timedelta(seconds=_QUOTA_LOOK_AGAIN_SECONDS)
        wait_seconds = _QUOTA_LOOK_AGAIN_SECONDS
    elif not previous_wait["resumes_at"]:
        # A wake that changes nothing for this run does not end its five minutes.
        looks_again_at = previous_wait["looks_again_at"]
        wait_seconds = max(0, (looks_again_at - now).total_seconds())
    return {
        **wait,
        "wait_seconds": wait_seconds,
        "resumes_at": resumes_at,
        "looks_again_at": looks_again_at,
    }
