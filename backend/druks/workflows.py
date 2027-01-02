import asyncio
import contextlib
import hashlib
import inspect
import json
import logging
import random
import subprocess
from abc import ABCMeta
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import cache, partial, wraps
from types import UnionType
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Literal,
    Self,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    overload,
)
from zoneinfo import ZoneInfo

import pydantic
from croniter import croniter
from dbos import EnqueueOptions, StepOptions, WorkflowSerializationFormat
from dbos import error as dbos_error
from drukbox_sdk import Secret
from opentelemetry import trace
from pydantic import BaseModel, Field, JsonValue, create_model
from pydantic_core import to_jsonable_python
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils import uuid7

from druks import registry, ui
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
from druks.catalog import Catalog
from druks.chat.bots.service import ask_for_answer, request_approval
from druks.chat.constants import CREDIT_WAIT_MESSAGE, QUOTA_WAIT_MESSAGE, REFUSED_FIELDS
from druks.chat.exceptions import StartConfirmationRequired
from druks.chat.models import Conversation
from druks.chat.service import (
    check_start_confirmation,
    deliver,
    get_start_question,
    report_failure,
    report_result,
    report_resume,
    report_wait,
    require_start_confirmation,
    start_workflow_conversation,
)
from druks.db import db_session
from druks.durable import engine
from druks.durable.activity import set_run_phase
from druks.durable.constants import (
    ANSWER_CLAIM_SECONDS,
    CALLED_INPUT_KEY,
    CREDIT_WAIT_PHASE,
    EARLIER_RUN_EVENT,
    NOTIFICATIONS_QUEUE,
    OVERLAP_LOCK,
    QUOTA_WAIT_PHASE,
    REPLACED_FAILURE,
    RUN_QUEUE,
    STEP_CHANGED_FAILURE,
    STEP_CHANGED_WORKFLOW,
    SUBJECT_RUN_QUEUE,
    TASK_QUEUE,
    TICK_WORKFLOW,
)
from druks.durable.datastructures import Subject
from druks.durable.dbos_state import workflow_status
from druks.durable.engine import (
    _step_engine,
    autocommit_session,
    bound_session,
    enqueue_in_transaction,
    register_task_schedule,
    step_session,
)
from druks.durable.enums import AgentCallStatus, FailureKind, RunState, WorkflowEvent
from druks.durable.exceptions import (
    FatalError,
    GateTimeout,
    ResultNotJson,
    RunOverlapError,
    SubjectlessGate,
    WaitFailed,
    WaitTimeout,
    WorkflowError,
)
from druks.durable.models import AgentCall, Artifact, Run, StepResult
from druks.durable.schemas import (
    AgentCallResponse,
    RunResponse,
    SubjectStatus,
    SubjectSummary,
    get_display_label,
)
from druks.events.models import Event
from druks.exceptions import ObjectNotFound, PermissionDenied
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
from druks.harnesses.credit import ModelCredit
from druks.harnesses.exceptions import (
    HarnessCreditError,
    HarnessError,
    HarnessInvalidOutputError,
    HarnessKnownCreditError,
    HarnessKnownLimitError,
    HarnessRateLimitError,
    HarnessSandboxProvisioningError,
    HarnessUsageLimitError,
    Retry,
)
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import get_provider, provider_label
from druks.lessons.models import Lesson
from druks.locks import lock
from druks.mcp.server import current_tool_call
from druks.models import StoredSubject, snake_name
from druks.notifications.constants import (
    CREDIT_WAIT_REASON,
    QUOTA_WAIT_REASON,
    RUN_CREDIT_WAIT_MESSAGE,
    RUN_FAILED_MESSAGE,
    RUN_QUOTA_WAIT_MESSAGE,
    STATUS_REASON,
)
from druks.notifications.models import Notification
from druks.notifications.outbox import notify_account, queue_status_send, send_notification
from druks.notifications.services import create_park_notification, get_run_card
from druks.prompts.resolver import get_template, get_template_from_text, render_prompt
from druks.redis import get_client
from druks.registry import (
    Registry,
    find_declaring_app,
    get_app,
    get_instruction,
    get_workflow,
    service_registry,
    workflow_registry,
)
from druks.sandbox import gate as sandbox_gate
from druks.sandbox.client import provisioning_key, sandbox_client
from druks.sandbox.constants import (
    EXEC_TIMEOUT_SECONDS,
    RIG_LEASE_MARGIN_SECONDS,
    SANDBOX_HOST_LEASE_SECONDS,
    SHARED_SANDBOX_ENDED_KEY,
    SHARED_SANDBOX_KEY,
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
from druks.services.sign_ins import list_connections, list_sign_in_facts
from druks.settings import get_settings
from druks.signals import is_following_event, publish
from druks.skills.models import Skill
from druks.teams.exceptions import AppAccessDenied
from druks.teams.models import Team
from druks.tracing import record_gate_wait
from druks.ui.blocks import Action, Block, Follows, Stack, iter_parts
from druks.ui.fields import PageField
from druks.usage.models import UsageScrape
from druks.user_settings.models import SettingsOverride
from druks.workspaces import Workspace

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
    from druks.manifests.definitions import Definitions
    from druks.manifests.spec import Watcher, WorkflowPart
    from druks.sandbox.datastructures import AgentResult
    from druks.sandbox.host import Host
    from druks.services.base import ServiceField

logger = logging.getLogger(__name__)

# A human gate can park for days. A long recv TTL still caps a park that nobody answers.
GATE_TTL_SECONDS = 14 * 24 * 60 * 60

T = TypeVar("T")
GateReply = TypeVar("GateReply", bound="Gate")

# The running workflow instance. A Gate's on_wait() finds its app through it when
# the gate parks. It has no default, because Gate.wait() runs only inside a workflow,
# which sets it.
current_workflow: ContextVar["Workflow"] = ContextVar("current_workflow")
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
# The admins hear once of an API key with no credit. The notice counts as given while runs
# still wait on the key: each refused call gives this time again.
_CREDIT_NOTICE_KEY = "notifications:credit-wait:{api_key}"
_CREDIT_NOTICE_SECONDS = 2 * ModelCredit.hold_seconds
# The failures whose retry continues the session of the failed call, each with the prompt
# of that retry.
_CONTINUED_RETRY_PROMPTS = {
    HarnessRateLimitError.code: USAGE_LIMIT_RETRY_PROMPT,
    HarnessUsageLimitError.code: USAGE_LIMIT_RETRY_PROMPT,
    HarnessCreditError.code: USAGE_LIMIT_RETRY_PROMPT,
    HarnessInvalidOutputError.code: INVALID_OUTPUT_RETRY_PROMPT,
}
# The archive, in the artifacts of a call that a usage limit or used-up credit stopped, of the
# files that its agent wrote outside the checkouts of Druks.
_WORK_ARCHIVE_FILENAME = "work.tar"
# The length of a value of an answer that does not fit, in the failure that names it.
_ANSWER_LENGTH = 80
# The topic that a run listens on while it waits for its provider: for the end of a quota
# window, or for credit on an API key. A changed provider, account or key arrives on it.
_PROVIDER_TOPIC = "agents.quota"

# The workspace of the hooked agent, while its after-agent hooks run.
_hooked_workspace: ContextVar[Workspace | None] = ContextVar("_hooked_workspace", default=None)

# Identity travels with the durable arguments, separate from the body's parameters.
# A body parameter must not use these reserved names.
_ACCOUNT_INPUT_KEY = "__account_id__"
_CONVERSATION_INPUT_KEY = "__conversation_id__"
_SCHEDULE_INPUT_KEY = "__schedule_id__"
_UNATTENDED_INPUT_KEY = "__unattended__"
_RELEASE_INPUT_KEY = "__release__"
# How often a run from before Druks kept the files looks for its file, while Druks refuses the
# folder that holds it.
_FOLDER_WAIT_SECONDS = 30
# The name of the sandbox that a ``uses`` step gives the run that it starts. Without it,
# the agents of that run cannot find the box of the run that called it.
_SHARED_SANDBOX_INPUT_KEY = "__shared_sandbox__"

# The DBOS event that names what a run waits on: a topic, or the reset of its quota. It is
# portable JSON, because web reads it to know whether an answer has a taker.
_WAITING_ON_EVENT = "waiting_on"

# Lifecycle steps do real IO: the database, Redis and the event subscribers. A transient
# failure must not become a failed run.
_IO_RETRIES: StepOptions = {"retries_allowed": True, "max_attempts": 5}

# A park sets the gate pair together. A resume and a failure clear it together. A run
# that ended or resumed then never keeps a stale ask.
_GATE_CLEARED = {"input_gate": None, "input_request": None}


def _is_step(member: object) -> bool:
    return getattr(member, "_durable_step", False)


def _get_members(cls: type["Workflow"]) -> dict[str, object]:
    """What ``cls`` declares: its own names, and each name that it inherits from an abstract
    base. What a parent workflow has, from an abstract base too, stays with that parent.
    Raises ``WorkflowError`` when a method that is no step of ``cls`` takes the place of a
    step of an abstract base."""
    ancestors = [base for base in cls.__mro__[1:] if issubclass(base, Workflow)]
    parents = [base for base in ancestors if not base.abstract]
    abstract_bases = [base for base in ancestors if base.abstract]
    declarers = [cls]
    for base in abstract_bases:
        if not any(issubclass(parent, base) for parent in parents):
            declarers.append(base)
    # The class where Python finds each name.
    owners = {name: base for base in reversed(cls.__mro__) for name in vars(base)}
    members = {name: vars(base)[name] for name, base in owners.items() if base in declarers}
    for base in [cls, *abstract_bases]:
        for name, value in vars(base).items():
            if not _is_step(value) or _is_step(members.get(name)):
                continue
            # A parent workflow made each step of its abstract base its own, so ``cls`` can
            # leave that step with the parent. It cannot put a method that is no step there.
            if base in declarers or owners[name] not in parents:
                raise WorkflowError(
                    f"{owners[name].__name__}.{name}() overrides a step of an abstract base, and "
                    f"it is not a step of {cls.__name__}. Define {name}() with @step in "
                    f"{cls.__name__}."
                )
    return members


def _resolve_body_method(cls: type["Workflow"], members: dict[str, object]) -> str:
    has_run = "run" in members
    has_multistep = "run_multistep" in members
    if has_run and has_multistep:
        raise WorkflowError(
            f"{cls.__name__} defines both run() and run_multistep(). A workflow defines "
            "exactly one of the two. Define run() for a single durable operation, or "
            "run_multistep() to orchestrate steps and gates."
        )
    if has_run:
        if getattr(members["run"], "_durable_step", False):
            raise WorkflowError(
                f"{cls.__name__}.run() does not take @step. The whole call is "
                "already the durable step. Remove the decorator."
            )
        return "run"
    if has_multistep:
        if getattr(members["run_multistep"], "_durable_step", False):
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


def _check_return_type(function: Callable, *, owner: str) -> None:
    """Refuse a body that declares a result which JSON can never hold, before a run does its
    work and fails on it. A refusal stops the load of the app. Each type that can hold one
    JSON value, and each that nothing here can judge, is thus left to
    ``Workflow._dump_result``."""
    try:
        returned = get_type_hints(function).get("return")
    except Exception:  # noqa: BLE001 — the hint can be a text that only a type checker reads
        return
    if not _can_be_json(returned):
        raise WorkflowError(
            f"{owner} returns {inspect.formatannotation(returned)}, and Pydantic knows no "
            "JSON for that type. Druks keeps the result of each run as JSON. Return None, "
            "a model, or a JSON value."
        )


def _can_be_json(declared: object) -> bool:
    """Whether JSON can hold a value of the type ``declared``. True for a type that this
    cannot judge. A list of any type can, because it can be empty."""
    if get_origin(declared) in (Union, UnionType):
        return any(_can_be_json(member) for member in get_args(declared))
    # A protocol and an abstract class say what a value does, and not what it is.
    # ast-grep-ignore: rule-3
    if declared is Any or not isinstance(declared, type) or isinstance(declared, ABCMeta):
        return True
    unknown = []
    try:
        # The dump hands ``fallback`` each value whose type it does not know. Any other
        # error says that it knows the type, and needs more than an empty value.
        value = object.__new__(declared)
        to_jsonable_python(value, fallback=unknown.append)
        is_known = value not in unknown
    except Exception:  # noqa: BLE001 — code of the type itself can run here
        is_known = True
    return is_known or any(_can_be_json(subclass) for subclass in declared.__subclasses__())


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
        if parked_run := await Run.get_latest_for_subject(
            db_session(),
            subject_app=subject.subject_app,
            subject_type=subject.subject_type,
            subject_id=str(subject.id),
            kind=workflow.kind,
            gate=cls.name,
        ):
            # A webhook and a subscriber can answer one round at the same moment. The
            # run goes on with the first answer, so the second one is no failure.
            await parked_run.resume(**reply)
            return
        raise WorkflowError(
            f"{workflow.__name__} has no run for {subject.subject_type}:{subject.id} "
            f"parked on gate {cls.name!r}. Answer the gate only while the workflow waits on "
            "it."
        )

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

        async def _on_wait() -> None:
            # on_wait is real IO. It tells a person. It gets its own checkpointed step
            # with a DB session.
            async with step_session():
                await cls.on_wait(workflow)

        await engine.run_step(StepOptions(name=f"{cls.name}._on_wait"), _on_wait)
        reply = await _park(
            workflow, gate=cls, input_request=input_request, ttl_seconds=ttl_seconds
        )
        workflow.journal.add(reply)
        return reply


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
    gate: type[GateReply],
    input_request: dict | None,
    ttl_seconds: float,
) -> GateReply:
    # The shared core of a park. A park lasts days. The park reaps the warm VM. It then
    # suspends on the gate's channel until Run.resume answers it.
    await workflow._reap_run()
    if input_request and input_request.get("presentation") == "in_app":
        # The dashboard shows a note box only for a gate whose reply fields
        # include note. Druks fills the fields of Gate itself. No answer sends them.
        reply_fields = [name for name in gate.model_fields if name not in Gate.model_fields]
        input_request = {"questions": [], **input_request, "reply_fields": reply_fields}
        context = input_request.get("context", "")
        if stack := Stack.from_context(context):
            # A Workflow file has no app, so no action of its ask names an operation.
            operations = {}
            if workflow.app:
                app = get_app(workflow.app)
                operations = app.operations()
                subjects = app.subjects_by_type()
                for follows in iter_parts(stack.blocks, Follows):
                    follows.check_subject(workflow.app, subjects)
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
        if action := gate.model_fields.get("action"):
            # A request for changes needs a note to guide the next pass, unless the ask
            # carries its own context. The context of an ``ask`` step is what the person
            # decides on, so it guides nothing. Every place that takes an answer reads this.
            is_guided = gate.name != AskReply.name and bool(stack or context and context.strip())
            input_request["controls"] = [
                {
                    "id": control,
                    "label": Run.get_control_label(input_request, control),
                    "note_required": control == "request_changes" and not is_guided,
                }
                for control in input_request.get("controls", get_args(action.annotation))
            ]
        if approver := input_request.get("approver"):
            # The ask keeps the username as the account spells it. Each answer then
            # compares it exactly.
            input_request["approver"] = await engine.run_step(
                StepOptions(name=f"{gate.name}.approver"), workflow._get_approver, approver
            )
    requested_at = datetime.now(UTC)
    await _emit_run_event(
        workflow.workflow_id,
        RunState.PARKED,
        subject=workflow._subject,
        facts={
            "input_gate": gate.name,
            "input_request": input_request,
            "input_requested_at": requested_at,
            "input_expires_at": requested_at + timedelta(seconds=ttl_seconds),
        },
    )
    # Druks tells the person of a park with no author opt-in, unless on_wait tells them of
    # a park with no subject.
    is_told_by_druks = workflow._subject or not gate._tells_on_wait()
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
    payload = await engine.recv(gate.name, timeout_seconds=ttl_seconds)
    # ast-grep-ignore: rule-2 -- An empty reply is valid; None means the wait expired.
    if payload is None:
        raise GateTimeout(gate.name)
    reply = gate.model_validate(payload)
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

    notification_id = await engine.run_step(
        StepOptions(name="notifications.gate_park", **_IO_RETRIES), _create
    )
    if notification_id:
        # The step memoized the row, one for each parked round. This enqueue at body level
        # is the deterministic child-start of DBOS. A replayed park then never sends twice.
        await engine.enqueue_workflow(NOTIFICATIONS_QUEUE, send_notification, notification_id)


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

    notification_id = await engine.run_step(
        StepOptions(name="notifications.chat_park", **_IO_RETRIES), _create
    )
    if notification_id:
        await engine.enqueue_workflow(NOTIFICATIONS_QUEUE, send_notification, notification_id)
    return bool(notification_id)


async def _notify_failure(workflow_id: str, subject: dict | None, failure: str) -> None:
    notification_id = await engine.run_step(
        StepOptions(name="notifications.run_failed", **_IO_RETRIES),
        _create_failure_notification,
        workflow_id,
        subject,
        failure,
    )
    if notification_id:
        await engine.enqueue_workflow(NOTIFICATIONS_QUEUE, send_notification, notification_id)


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
        workflow = await Catalog.for_run(session, run)
        if subject and workflow and workflow.is_watcher:
            newest = await Run.list_for_subject(
                session, subject["app"], subject["type"], str(subject["id"]), run.kind, limit=2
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
    notification_id = await engine.run_step(
        StepOptions(name="notifications.quota_wait", **_IO_RETRIES),
        _create_quota_wait_notification,
        workflow_id,
        subject,
        resumes_at,
    )
    if notification_id:
        await engine.enqueue_workflow(NOTIFICATIONS_QUEUE, send_notification, notification_id)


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
            reason=QUOTA_WAIT_REASON,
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


async def _set_waiting_on(topic: str) -> None:
    await engine.set_event(
        _WAITING_ON_EVENT, topic, serialization_type=WorkflowSerializationFormat.PORTABLE
    )


async def _post_to_chat(workflow_id: str, name: str, post: Callable) -> None:
    # A run with a chat answers through chat. When post() returns the conversation, the
    # conversation's agent takes its message from there.
    async def _post() -> str | None:
        async with step_session() as session:
            run = await session.get(Run, workflow_id)
            if run.conversation_id:
                return await post(session, run)

    conversation_id = await engine.run_step(StepOptions(name=name, **_IO_RETRIES), _post)
    if conversation_id:
        # The start is at body level. A replay then never starts it twice.
        await engine.start_workflow(deliver, conversation_id)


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
            app = find_declaring_app(function.__module__).name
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
        # enqueue then runs the other body, with no error.
        if self.name in engine.list_workflow_names():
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

        @engine.workflow(name=self.name)
        async def _entry(input_: dict) -> None:
            await self._run(input_)

        self._entry = _entry

        if every:

            @engine.workflow(name=f"{self.name}.scheduled")
            async def _scheduled_entry(
                _scheduled_at: datetime, _context: dict | None = None
            ) -> None:
                await self._run({})

            self._scheduled_entry = _scheduled_entry
            register_task_schedule(f"{self.name}.scheduled", cron=every)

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
        if engine.get_workflow_id():
            # Inside a workflow, DBOS records the enqueue as a child of the workflow. A
            # replay then does not enqueue the task again.
            await engine.enqueue_workflow(TASK_QUEUE, self._entry, arguments)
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

        await engine.run_step(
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

    transition = await engine.run_step(
        StepOptions(name=f"run.{state.value}", **_IO_RETRIES), _transition
    )
    # Only the execution that records the step traces the wait. A replay adds no trace.
    if left_gate:
        gate, parked_at = left_gate
        record_gate_wait(
            workflow_id, gate=gate, parked_at=parked_at, is_answered=state == RunState.RUNNING
        )

    async def _propagate() -> None:
        async with step_session() as session:
            await publish(
                session,
                WorkflowEvent.for_state(state),
                subject=transition["subject"],
                kind=transition["kind"],
                **{name: value for name, value in transition["payload"].items() if name != "kind"},
            )

    if transition:
        await engine.run_step(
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
        # A dict can hold values that are not JSON themselves, such as a time.
        facts["result"] = to_jsonable_python(result)
    payload = {"run": run.id, "kind": run.kind, **facts}
    # The question is another event, so the answer keeps the approval that it asked for and
    # the questions that it answers. Only the feed reads them, so the payload of a subscriber
    # does not hold them.
    if approves:
        facts["approves"] = approves
    if questions:
        facts["questions"] = questions
    workflow = await Catalog.for_run(session, run)
    await Event.emit(
        session,
        type=WorkflowEvent.for_state(state),
        subject=subject,
        key=key,
        run=run.id,
        kind=run.kind,
        facts=facts,
        # A question without a row has no entry in the app's Activity.
        app=workflow.app if subject and workflow else None,
    )
    return payload


async def _broadcast_fatal(error: FatalError) -> None:
    # A fatal error that names a topic announces itself after Druks records the run as
    # failed. A subscriber can then repair the state that the rolled-back body left.

    async def _fan_out() -> None:
        async with step_session() as session:
            await publish(session, error.broadcast_topic, **error.broadcast_facts)

    await engine.run_step(StepOptions(name=error.broadcast_topic, **_IO_RETRIES), _fan_out)


async def _record_failure(
    workflow_id: str,
    *,
    subject: dict | None,
    conversation_id: str | None,
    failure: str,
    code: str,
    kind: FailureKind,
) -> None:
    facts = {
        **_GATE_CLEARED,
        "failure": failure,
        "failure_code": code,
        "failure_kind": kind.value,
    }
    await _emit_run_event(workflow_id, RunState.FAILED, subject=subject, facts=facts)
    if conversation_id:
        post = partial(report_failure, failure=failure)
        await _post_to_chat(workflow_id, name="chat.report_failure", post=post)
    await _notify_failure(workflow_id, subject=subject, failure=failure)


@engine.workflow(name=STEP_CHANGED_WORKFLOW)
async def record_step_change(run_id: str) -> None:
    """Record the failure of a run that DBOS cannot go on with: its replay met a step that the
    code of its workflow no longer has at that place, or Druks cannot run the version of the
    file that it started on. ``Run.record_step_change`` queues it by name."""
    step_change = await engine.run_step(
        StepOptions(name="run.step_changed", **_IO_RETRIES), _read_step_change, run_id
    )
    await _record_failure(
        run_id,
        subject=step_change["subject"],
        conversation_id=step_change["conversation_id"],
        failure=step_change["failure"],
        code=step_change["code"],
        kind=FailureKind(step_change["kind"]),
    )


async def _read_step_change(run_id: str) -> dict:
    async with step_session() as session:
        run = await session.get(Run, run_id)
        facts = {"subject": await run.get_subject(), "conversation_id": run.conversation_id}
        if step_change := await run.get_step_change():
            _, _, expected, recorded = step_change.inputs
            return facts | {
                "failure": STEP_CHANGED_FAILURE.format(recorded=recorded, expected=expected),
                "code": "",
                "kind": FailureKind.STEP_CHANGED.value,
            }
        error = await run.get_error()
        return facts | {
            "failure": str(error),
            "code": error.code,
            "kind": FailureKind.FATAL.value,
        }


async def _execute_run(
    workflow_id: str,
    kind: str,
    subject: dict | None,
    account_id: str,
    input_: dict | None,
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
            input=input_,
            conversation_id=workflow.conversation_id,
            schedule_id=workflow._schedule_id,
            release_id=workflow._release_id,
        )
        run = await session.get(Run, workflow_id)
        if run.schedule_id:
            await session.refresh(run, ["schedule"])
            workflow._has_room = bool(run.schedule and run.schedule.room_id)

    async def record_failed(error: BaseException, code: str, kind: FailureKind) -> None:
        # DBOS records no exception on the workflow's span.
        span = trace.get_current_span()
        span.record_exception(error)
        if code:
            span.set_attribute("druks.failure_code", code)
        if workflow._has_room and not workflow.conversation_id:
            await workflow.open_conversation(outcome="failed")
        await _record_failure(
            workflow_id,
            subject=subject,
            conversation_id=workflow.conversation_id,
            failure=str(error),
            code=code,
            kind=kind,
        )

    await _emit_run_event(workflow_id, RunState.RUNNING, subject=subject)
    try:
        if workflow._has_room and workflow._always_reports:
            await workflow.open_conversation()
        result = await body()
        stored_result = workflow._dump_result(result)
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
            await record_failed(error, code="", kind=FailureKind.CRASH)
        raise
    except FatalError as error:
        await record_failed(error, code=error.code, kind=FailureKind.FATAL)
        if error.broadcast_topic:
            await _broadcast_fatal(error)
        raise
    except HarnessError as error:
        await record_failed(error, code=error.code, kind=FailureKind.HARNESS)
        raise
    except Exception as error:
        await record_failed(error, code="", kind=FailureKind.CRASH)
        raise
    await _emit_run_event(
        workflow_id,
        RunState.FINISHED,
        subject=subject,
        facts={"result": stored_result},
        result=result,
    )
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
    # True marks a base that workflows share. It has no kind and no runs, and Druks does not
    # register it. A subclass that does not set it is a workflow. What the base declares is
    # then the subclass's own: the checkpoint of an inherited step takes its kind.
    abstract: ClassVar[bool] = False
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
    # True for the workflow of a manifest file, which the ``Definitions`` of a release hold.
    is_of_file: ClassVar[bool] = False
    # Every run of the workflow has something to tell, so a run for a room has its
    # conversation before its body. A task can end with nothing to say.
    _always_reports: ClassVar[bool] = True
    # The fingerprint of the declaration of a workflow of a file. Two releases with the same
    # one run the workflow the same way. The loader sets it.
    _fingerprint: ClassVar[str] = ""
    # How many runs can be above a run on the chain of runs that started it. A start
    # refuses a run above the limit. 0 sets no limit. The loader sets it for a workflow of
    # a file.
    _max_depth: ClassVar[int] = 0

    class Settings(BaseModel):
        # The settings that an operator tunes. A workflow overrides this inner class to
        # declare fields. It has none by default.
        pass

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if "abstract" not in cls.__dict__:
            cls.abstract = False
        elif type(cls.abstract) is not bool:
            raise WorkflowError(
                f"{cls.__name__} has a step or a value named abstract. Druks reads abstract to "
                "know whether a class is only a base. Give the step another name."
            )
        members = _get_members(cls)
        if cls.abstract:
            if "kind" in members:
                raise WorkflowError(
                    f"{cls.__name__} sets both abstract and kind. An abstract base has no runs, "
                    "so it has no kind. Set kind on a subclass."
                )
            return
        # The ``Definitions`` of a release hold the classes of its files, and another release can
        # have another class of the same kind. So only a class of Python registers.
        cls.is_of_file = not members.keys().isdisjoint({"manifest", "watcher"})
        holder = workflow_registry
        if "app" not in members:
            try:
                app = find_declaring_app(cls.__module__)
            except LookupError:
                raise WorkflowError(
                    f"{cls.__module__} declares workflow {cls.__name__} outside every "
                    "app package. Declare it in a module of the app's package. Import that "
                    "module after the App class."
                ) from None
            cls.app = app.name
            local_kind = members.get("kind") or snake_name(cls.__name__)
            if "." in local_kind:
                raise WorkflowError(
                    f"{cls.__name__}.kind {local_kind!r} must be a local name. The app that "
                    "declares it supplies the namespace. Remove the namespace from the kind."
                )
            cls.kind = f"{cls.app}.{local_kind}"
            holder = app.workflows
        if "sandbox" in members and not members["sandbox"]:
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
        if sandbox := members.get("sandbox"):
            declarer = next(base for base in cls.__mro__ if "sandbox" in vars(base))
            cls.sandbox = replace(sandbox, install_toolchain=True)
            # replace() leaves the module unset, and the module locates the setup script.
            cls.sandbox.__set_name__(declarer, "sandbox")
        # This reads presence in ``members``, not the value. An explicit
        # ``subject = None`` declares nothing. The error that follows names it. It does not
        # let it pass.
        if "subject" in members:
            declaration = members["subject"]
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
        cls._body_method = _resolve_body_method(cls, members)
        # A workflow of a manifest file brings its input model. Its body has no signature
        # to read. This runs before _wrap_steps, because the wrapper signature of run() is
        # (*args, **kwargs).
        if "_run_input_model" not in members:
            cls._run_input_model = _input_model_from_signature(
                getattr(cls, cls._body_method),
                owner=f"{cls.__name__}.{cls._body_method}()",
                model_name=f"{cls.__name__}Input",
            )
        _check_return_type(
            getattr(cls, cls._body_method), owner=f"{cls.__name__}.{cls._body_method}()"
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
        if "dispatch" in members:
            cls.dispatch = _bind_dispatch(members["dispatch"])
        _wrap_steps(cls, members)
        if cls.is_of_file:
            cls._entry = staticmethod(get_file_entry(cls.kind))
        else:
            _register_entry(cls)
            holder.register(cls)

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
        # The schedule whose call started the run.
        self._schedule_id: str | None = None
        # The release that the run started on.
        self._release_id: str | None = None
        # True for a run that a schedule for a room started. Druks makes its conversation.
        self._has_room = False
        # True for a run that a ``uses`` step started. Its caller takes its outputs.
        self._is_called = False
        # The name of the sandbox that the agents of this run share with the runs that
        # it calls: the id of the first run of the owner. A retry of the owner keeps it.
        self._shared_sandbox: str | None = None
        # True for the run whose file opened the shared sandbox with ``sandbox: shared``.
        self._is_sandbox_owner = False
        # True for a run that no person stands behind. Its browser gets no login of a person.
        self._is_unattended = False
        self.journal = self.journal_class()
        self._host: Host | None = None
        # The run's rig, once a call of this process used it. A replay holds none and never
        # releases a rig that a later call of the run made.
        self._rig: AgentRig | None = None

    async def open_conversation(
        self,
        *,
        agent_id: str | None = None,
        facts: dict[str, str] | None = None,
        outcome: str = "",
    ) -> None:
        """Make the conversation of a run that no chat started, with a card as its first
        message. The card names the workflow and what the run is about, with ``facts`` and
        ``outcome`` under it. ``agent_id`` is the agent of a workflow of a file. The call is
        a checkpoint, so a replay and a retry get the same conversation."""
        self.conversation_id = await engine.run_step(
            StepOptions(name="chat.start_workflow_conversation"),
            start_workflow_conversation,
            self.workflow_id,
            agent_id,
            facts or {},
            outcome=outcome,
        )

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

        await engine.run_step(StepOptions(name=topic, **_IO_RETRIES), record)

        async def notify() -> None:
            async with step_session() as session:
                await publish(session, topic, subject=self._subject, kind=self.kind, **facts)

        await engine.run_step(StepOptions(name=f"{topic}:propagate", **_IO_RETRIES), notify)

    async def report(self, blocks: list[Block]) -> None:
        """Show ``blocks`` as the status of the workflow, in place of the status before.
        The first report posts the status in the chat of the workflow, or else
        where its account's notifications go. Each later report edits that message. The
        report is a checkpoint. A replay of it changes nothing and sends nothing."""
        stack = Stack(blocks)
        # Druks sends a status as text too. A part with no text form then fails before the step.
        stack.to_markdown()
        await engine.run_step(
            StepOptions(name="report", **_IO_RETRIES),
            _replace_status,
            self.workflow_id,
            self._subject,
            stack,
        )

    async def get_cost(self) -> float:
        """What this run's agent calls have cost so far, in US dollars, as recorded. The read
        is a checkpoint. A replay reads the cost that the run read the first time."""

        async def read() -> float:
            async with step_session() as session:
                return await AgentCall.get_cost_for_run(session, self.workflow_id)

        return await engine.run_step(StepOptions(name="get_cost", **_IO_RETRIES), read)

    async def get_duration(self) -> timedelta:
        """How much time this run's steps and agent calls used so far. The read is a
        checkpoint. A replay reads what the run read the first time."""
        return await engine.run_step(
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
        reply = await _park(
            self, gate=OperatorReply, input_request=request, ttl_seconds=GATE_TTL_SECONDS
        )
        self.journal.add(reply)
        return reply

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

        await engine.run_step(StepOptions(name="browser.allow", **_IO_RETRIES), allow)

    async def _wait_for_credit(
        self, error: HarnessCreditError, *, seconds: float, is_first: bool
    ) -> None:
        """Sleep until the next call on the API key whose credit is used up. The chat of the
        run reads of the first wait on each key. A new key, account, model or billing wakes
        the run."""
        await engine.run_step(
            StepOptions(name="notifications.credit_wait", **_IO_RETRIES),
            self._notify_credit_wait,
            error,
            is_first=is_first,
        )
        if is_first and self.conversation_id:
            await _post_to_chat(
                self.workflow_id,
                name="chat.report_credit_wait",
                post=partial(report_wait, body=CREDIT_WAIT_MESSAGE),
            )
        # Druks adds jitter, so that the run that wakes first asks the provider, and the
        # others find its refusal.
        await self.sleep(
            seconds + ModelCredit.hold_seconds * random.uniform(0, 0.15),
            label=CREDIT_WAIT_PHASE,
            until=_PROVIDER_TOPIC,
        )

    async def _notify_credit_wait(self, error: HarnessCreditError, *, is_first: bool) -> None:
        """Tell each admin that the credit of the API key is used up. All the runs that
        wait on one key give one notice."""
        if is_first:
            await set_run_phase(CREDIT_WAIT_PHASE, model=error.model)
        notice_key = _CREDIT_NOTICE_KEY.format(api_key=error.key_fingerprint)
        async with lock(f"{notice_key}:lock"):
            if not await get_client().exists(notice_key):
                async with step_session() as session:
                    provider = await provider_label(session, error.model.partition("/")[0])
                    for admin in await Account.list_admins(session):
                        await notify_account(
                            session,
                            admin.id,
                            reason=CREDIT_WAIT_REASON,
                            body=RUN_CREDIT_WAIT_MESSAGE.format(provider=provider),
                            path="/settings/providers",
                            run_id=self.workflow_id,
                        )
            await get_client().set(notice_key, 1, ex=_CREDIT_NOTICE_SECONDS)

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
        # The wait takes answers before its label shows. An answer sent after the label
        # shows then arrives.
        await _set_waiting_on(topic)
        await set_run_phase(label)
        facts = await engine.recv(topic, timeout_seconds=ttl_seconds)
        await _set_waiting_on("")
        # ast-grep-ignore: rule-2 -- Empty facts are an answer; None means the wait expired.
        if facts is None:
            raise WaitTimeout(topic)
        if failure := facts.get("failure"):
            raise WaitFailed(topic, failure)
        return facts

    async def sleep(self, seconds: float, *, label: str, until: str = "") -> bool:
        """Sleep for ``seconds``, or until ``answer`` arrives on ``until``. Return whether it
        arrived. The run stays running, shows ``label``, and releases its warm sandbox."""
        # ``answer`` ignores what arrives before the run sets ``waiting_on``. The release
        # is slow.
        await _set_waiting_on(until)
        await self._reap_run()
        await set_run_phase(label)
        if until:
            answer = await engine.recv(until, timeout_seconds=seconds)
            await _set_waiting_on("")
            # ast-grep-ignore: rule-2 -- An empty dict is an answer; None means no answer.
            return answer is not None
        await engine.sleep(seconds)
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
        shared_host: "Host | None" = None,
    ) -> AsyncIterator[Workspace]:
        # A warm run attaches the VM that the run holds. The rest get a fresh ephemeral VM.
        # Either way, the workspace reads before the box and gets the VM for this call only.
        # No connection or credential then stays held across steps. The identity row stays
        # in the session that read it, which binds it to the box. The unit of work of that
        # session closes before the boot.
        try:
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
                    vm = shared_host or sandbox_client.attach(host_id=host_id)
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
                    async with (
                        vm as box,
                        sandbox_client.lease(host_id=box.id),
                        autocommit_session(),
                    ):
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
        finally:
            if shared_host:
                await self._release_shared_host(agent_folder=shared_host.agent_folder)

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

    async def _lease_shared_host(
        self,
        config: AgentConfig,
        refs: list[SecretRef],
        env: dict[str, str],
        *,
        agent: str,
        skills: Sequence[str],
        include_plugins: bool,
        workspace: Workspace,
        connections: list[Connection],
        running_host_id: str | None,
    ) -> "Host | None":
        """The handle of the sandbox that this run shares, ready for a call of ``agent``,
        or None when the run shares none, or when the agent needs another box than the
        one that the first agent opened. Such an agent gets a box of its own, and the
        shared one stays.

        The lock of the sandbox covers the search for the box, its start, the clone and
        the folder of the agent. The first agent opens the box and readies it with
        ``workspace.prepare()`` and the ``connections``. Each agent then gets its own
        folder, new for each call. The folder of the call that works on the box
        ``running_host_id`` stays, because this call goes on with that call. The agent
        runs after the lock is free. The box holds the agent until
        ``_release_shared_host`` takes it out."""
        if not self._shared_sandbox:
            return
        sharing = hashlib.sha256(
            json.dumps(
                [
                    self.account_id,
                    config.harness,
                    config.secrets_hash,
                    sorted(ref.key for ref in refs),
                    {**self.sandbox.env, **env},
                    sorted(skills),
                    include_plugins,
                    workspace.repo,
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        redis = get_client()
        key = SHARED_SANDBOX_KEY.format(name=self._shared_sandbox)
        async with lock(f"lock:{key}"):
            record = json.loads(await redis.get(key) or "null")
            if record and record["sharing"] != sharing:
                return
            host = None
            agent_folders = set()
            if record:
                agent_folders = set(record["agent_folders"])
                try:
                    async with sandbox_client.attach(host_id=record["host_id"]) as host:
                        pass
                except HostGone:
                    await redis.delete(key)
                    await sandbox_client.release(host_id=record["host_id"])
                    host = None
            is_opened = not host
            if is_opened:
                template = await get_template_id(self.sandbox)
                # The identity row stays in the session that binds it to the box.
                async with step_session() as session:
                    identity = None
                    entries = {}
                    if refs:
                        identity, entries = await SandboxIdentity.create(
                            session,
                            account_id=self.account_id,
                            run_id=self._workflow_id,
                            scoped_to="shared",
                            secret_refs=refs,
                            secrets_hash=config.secrets_hash,
                        )
                    await session.commit()
                    host = await sandbox_client.provision(
                        machine=self.sandbox.get_machine(),
                        secrets={**config.secrets, **entries},
                        template=template,
                        identity=identity,
                        lease_seconds=WORKFLOW_HOST_LEASE_SECONDS,
                        env={**self.sandbox.env, **env} or None,
                    )
            host.shared_lock = f"lock:{key}"
            try:
                async with host, autocommit_session():
                    workspace.host = host
                    if is_opened:
                        await workspace.prepare()
                        for connection in connections:
                            await connection.service.prepare_sandbox(host, connection)
                    host.agent_folder = hashlib.sha256(
                        f"{self._workflow_id}:{agent}".encode()
                    ).hexdigest()[:16]
                    if host.id != running_host_id:
                        await workspace.prepare_folder()
            except BaseException:
                if is_opened:
                    await sandbox_client.release(host_id=host.id)
                raise
            # Drukbox ends a box that no agent uses for the longest lease.
            await redis.set(
                key,
                json.dumps(
                    {
                        "host_id": host.id,
                        "sharing": sharing,
                        "agent_folders": sorted(agent_folders | {host.agent_folder}),
                    }
                ),
                ex=SANDBOX_HOST_LEASE_SECONDS,
            )
            workspace.is_ready = True
            return host

    async def _release_shared_host(self, *, agent_folder: str = "") -> None:
        """Release the sandbox that this run shares, once no agent works in it. An agent
        call takes its ``agent_folder`` out first, and releases the box only when the
        owner ended and no retry took its place. The owner of the sandbox passes no
        folder: it releases the box when it ends and before a wait. A box that an agent
        still works in stays, and its last agent releases it."""
        redis = get_client()
        key = SHARED_SANDBOX_KEY.format(name=self._shared_sandbox)
        async with lock(f"lock:{key}"):
            record = json.loads(await redis.get(key) or "null")
            if record:
                agent_folders = set(record["agent_folders"]) - {agent_folder}
                has_owner = bool(agent_folder)
                ended_id = await redis.get(
                    SHARED_SANDBOX_ENDED_KEY.format(name=self._shared_sandbox)
                )
                if agent_folder and ended_id:
                    async with step_session() as session:
                        has_owner = await Run.has_active_retry(session, ended_id.decode())
                if agent_folders or has_owner:
                    record["agent_folders"] = sorted(agent_folders)
                    await redis.set(key, json.dumps(record), keepttl=True)
                else:
                    await redis.delete(key)
                    await sandbox_client.release(host_id=record["host_id"])

    async def _reap_run(self, *, is_ending: bool = False) -> None:
        """Release the warm sandbox and the rig of the run, and the sandbox that the run
        shares with the runs that it calls. Only the run that owns a shared sandbox
        releases it here. ``is_ending`` says that the run ends: the last agent that
        leaves the box then releases it."""
        if self._host:
            host, self._host = self._host, None
            await sandbox_client.release(host_id=host.id)
        if self._is_sandbox_owner:
            if is_ending:
                await get_client().set(
                    SHARED_SANDBOX_ENDED_KEY.format(name=self._shared_sandbox),
                    self._workflow_id,
                    ex=SANDBOX_HOST_LEASE_SECONDS,
                )
            await self._release_shared_host()
        if self._rig:
            await self._rig.release()

    @property
    def workflow_id(self) -> str:
        return self._workflow_id

    @classmethod
    async def settings(cls) -> BaseModel:
        """The workflow's ``Settings``, resolved through the override store. It is the read
        counterpart of ``override_setting``, as ``App.settings()`` is for an app."""
        values = {
            name: await SettingsOverride.workflow_setting(
                db_session(), kind=cls.kind, field=name, default=field.default
            )
            for name, field in cls.Settings.model_fields.items()
        }
        return cls.Settings.model_validate(values)

    @classmethod
    async def override_setting(cls, field: str, value) -> None:
        """Save an operator's override of one setting. ``None`` removes the override. The
        declared default then applies. Raises ``ValueError``, which the API answers with
        422. Druks checks the two schedule settings here and not against ``Settings``,
        because they are beside ``every``."""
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
        elif field not in cls.Settings.model_fields:
            raise ValueError(
                f"{cls.kind} has no setting {field!r}. Set a field that its Settings declares."
            )
        # ast-grep-ignore: rule-2 -- None removes an override; false or empty values can set it.
        elif value is not None:
            value = coerce_setting_value(cls.Settings, field=field, value=value)
            validate_setting_override(
                cls.kind,
                cls.Settings,
                current=(await cls.settings()).model_dump(),
                field=field,
                value=value,
            )
        await SettingsOverride.set_workflow_setting(
            db_session(), kind=cls.kind, field=field, value=value
        )

    @classmethod
    def _dump_result(cls, result: object) -> JsonValue:
        """What the body returned, as the JSON that Druks keeps. ``ResultNotJson`` when JSON
        cannot hold it."""
        try:
            dumped = to_jsonable_python(result)
            # The dump keeps NaN and Infinity, and JSON has neither.
            json.dumps(dumped, allow_nan=False)
        except ValueError as error:
            raise ResultNotJson(cls.kind, str(error)) from error
        return dumped

    @classmethod
    def _validate_subject(cls, subject: "Subject | StoredSubject | None") -> None:
        # An abstract base has no kind, and a read of runs with no kind finds the runs of
        # every workflow on the subject.
        if cls.abstract:
            raise WorkflowError(
                f"{cls.__name__} is an abstract base, which has no runs. Use one of its subclasses."
            )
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
        async with bound_session() as session:
            # Newest first: the waiting run ends before the cancel of the going run frees
            # the line for it.
            for run in await Run.list_for_subject(
                session,
                subject.subject_app,
                subject.subject_type,
                str(subject.id),
                kind=cls.kind,
                is_active=True,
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
        async with bound_session() as session:
            run = await Run.get_latest_for_subject(
                session,
                subject_app=subject.subject_app,
                subject_type=subject.subject_type,
                subject_id=str(subject.id),
                kind=cls.kind,
            )
        message = {"failure": failure} if failure else facts
        if run and await engine.get_event(run.id, _WAITING_ON_EVENT) == topic:
            await engine.send(run.id, message, topic=topic)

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
        if engine.get_workflow_id():
            # A replay runs the caller's body again. The step keeps the first answer. A later
            # change to a team then cannot refuse a run that started.
            can_use_workflow = await engine.run_step(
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
        return get_display_label(cls.kind)

    @classmethod
    def get_subject_label(cls) -> str | None:
        """The name for a person of what the workflow is about: the label of the record
        of its file, or else its subject type in words. None for a workflow about
        nothing."""
        if cls.manifest and cls.manifest.record:
            return cls.records[cls.manifest.record].get_label()
        if cls.subject:
            return get_display_label(cls.subject.subject_type)

    @classmethod
    async def _get_start_question(cls, session: AsyncSession) -> str:
        """What a person reads before the tool of their chat's agent starts the workflow."""
        tool, _ = current_tool_call.get() or (None, {})
        label = cls.get_label()
        description = None
        # Only a file describes its workflow in words for a person.
        if cls.manifest:
            description = cls.manifest.description
        # A tool of a Python app can start another workflow first, such as the one that
        # prepares a new repository. The question then names the tool.
        elif tool and (record := (await Catalog.current(session)).tools.get(tool)):
            label = record.command or label
        return get_start_question(label, description)

    @classmethod
    async def require_start_confirmation(cls) -> None:
        """Refuse the request of a chat's agent until its person confirms the start of the
        workflow, as ``start`` does. Call it in a request that publishes an event whose
        subscriber starts the workflow. The worker runs that subscriber after the request,
        and there a start that nobody confirmed only ends."""
        async with bound_session() as session:
            await require_start_confirmation(session, await cls._get_start_question(session))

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
    ) -> str:
        """What ``start`` does, from the identity and the key of the subject. It reads no
        row of the subject, so a replay takes the same path when the row is deleted.
        ``is_called`` marks the start of a ``uses`` step.

        A start that must not overlap raises ``RunOverlapError`` while an earlier run is
        queued or running. It commits in a session of its own, so its run stays when the
        transaction of the caller rolls back."""
        if cls.abstract:
            raise WorkflowError(
                f"{cls.__name__} is an abstract base, which has no runs. Start one of its "
                "subclasses."
            )
        if _in_step.get():
            raise WorkflowError(
                "start() cannot run inside a @step, because DBOS starts a run only from a "
                "workflow body. Call it there."
            )
        # Each item of the list of a schedule gets a run of its own.
        is_by_schedule = bool(current_schedule_id.get()) and not current_schedule_item.get()
        must_not_overlap = (
            cls.manifest
            and not subject
            and cls.manifest.runs.must_not_overlap(is_by_schedule=is_by_schedule)
        )
        overlap_lock, start_session = nullcontext(), bound_session
        if must_not_overlap:
            # The next start finds this run, because the run commits before the lock ends.
            overlap_lock, start_session = lock(OVERLAP_LOCK.format(kind=cls.kind)), step_session
        async with overlap_lock, start_session() as session:
            account, is_fallback = await cls._get_run_account(
                session, account_id or current_account_id.get(), actor=actor
            )
            account_id = account.id
            arguments = {}
            if cls._run_input_model:
                arguments = cls._run_input_model.model_validate(input_).model_dump(mode="json")
            elif input_:
                raise WorkflowError(
                    f"{cls.__name__}.{cls._body_method}() takes no input. Call start() with "
                    "only subject= and account_id=."
                )
            arguments[_ACCOUNT_INPUT_KEY] = account_id
            conversation_id = current_conversation_id.get()
            conversation = None
            if conversation_id:
                conversation = await Conversation.get_locked(session, conversation_id)
                if not conversation.is_active:
                    raise PermissionDenied(
                        "This agent was deleted. Start a new chat with another agent."
                    )
                arguments[_CONVERSATION_INPUT_KEY] = conversation_id
            if schedule_id := current_schedule_id.get():
                # A retry is a DBOS fork. It copies the input, so it starts with its schedule.
                arguments[_SCHEDULE_INPUT_KEY] = schedule_id
            if is_called:
                arguments[CALLED_INPUT_KEY] = True
            starter = current_workflow.get(None)
            # A called run is a part of its caller, so both are of the same files.
            release_id = starter._release_id if is_called else None
            release_id = release_id or (await Catalog.current(session)).release_id
            arguments[_RELEASE_INPUT_KEY] = release_id
            # Another start can join the run of a subject, so that run shares no box.
            if is_called and not subject and starter._shared_sandbox:
                arguments[_SHARED_SANDBOX_INPUT_KEY] = starter._shared_sandbox
            is_unattended = starter._is_unattended if starter else is_fallback
            if is_unattended:
                arguments[_UNATTENDED_INPUT_KEY] = True
            if not starter:
                try:
                    await check_start_confirmation(
                        session, conversation, question=await cls._get_start_question(session)
                    )
                except StartConfirmationRequired as error:
                    error.workflow = cls.kind
                    raise
            # The key names no app: the kind of a workflow admits one subject class.
            key = f"{cls.kind}:{subject['type']}:{subject['id']}" if subject else None
            if cls._runs_wait_in_line and key and not input_:
                # A run that waits has not read its record yet. It reads it when it begins,
                # so it takes this start too.
                # Two people that an event names with ``actor`` get a run each.
                waiting_account = account if actor else None
                if engine.get_workflow_id():

                    async def read_waiting_id() -> str | None:
                        async with step_session() as read_session:
                            return await Run.get_waiting_id(read_session, key, waiting_account)

                    # A replay joins the run that the first execution joined.
                    waiting_id = await engine.run_step(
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
            if starter:
                started_by = "watcher" if starter.watcher else "workflow"
                # A start stamps the depth of a run once, and a retry copies it, so a replay
                # reads the same number.
                depth = 1 + (
                    await session.scalar(
                        select(workflow_status.c.attributes["depth"].as_integer()).where(
                            workflow_status.c.workflow_uuid == starter.workflow_id
                        )
                    )
                    or 0
                )
            elif delivery and not actor:
                started_by = "webhook"
            if cls._max_depth and depth > cls._max_depth:
                raise FatalError(
                    f"The workflow '{cls.kind}' did not start, because a chain of {depth} runs "
                    f"started it, and the limit is {cls._max_depth}. Start the workflow by "
                    "hand, or make the chain of 'onWorkflowFinished' and 'onRecordChange' "
                    "shorter."
                )
            # A cancel in DBOS joins no transaction, so each other refusal comes first.
            if must_not_overlap:
                await engine.run_recorded(f"{cls.kind}.replace", cls._replace_parked)
            workflow_id = str(uuid7())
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
                    # keeps it. DBOS frees it at the terminal outcome. Runs with no subject
                    # have no limit.
                    options["deduplication_id"] = key
                # Druks stamps the routing metadata as DBOS custom attributes, so that
                # workflow_status itself answers "runs for this subject". The subject id is
                # a string: the one shape that every reader compares.
                options["attributes"] = {
                    "subject_app": subject["app"],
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
            if engine.get_workflow_id():
                # In a workflow body, DBOS records the start as a child of the workflow. A
                # replay then finds the run. It does not start the run again.
                run_id = await engine.enqueue_workflow(
                    options["queue_name"],
                    cls._entry,
                    subject,
                    arguments,
                    workflow_id=workflow_id,
                    attributes=options.get("attributes"),
                    deduplication_id=options.get("deduplication_id"),
                    partition_key=options.get("queue_partition_key"),
                )
            else:
                # Outside a workflow the run enters the queue in the caller's transaction.
                # A rollback then starts nothing.
                run_id = await enqueue_in_transaction(session, options, subject, arguments)
            if run_id != workflow_id:
                # Another run holds the slot. That run is the live run of the subject.
                return run_id
            # The body also creates its row, idempotently. This one commits with the start.
            await Run.create_row(
                session,
                workflow_id=workflow_id,
                kind=cls.kind,
                account_id=account_id,
                input=arguments,
                conversation_id=conversation_id,
                schedule_id=current_schedule_id.get(),
                schedule_item=current_schedule_item.get(),
                release_id=release_id,
            )
            if subject:
                facts = {}
                # Only a start that a person asked for names the person. A start that
                # follows an event runs in the request of the person whose action made the
                # event, and it belongs to the event.
                if (
                    not started_by
                    and not is_following_event.get()
                    and not engine.get_workflow_id()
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
                await publish(session, WorkflowEvent.SCHEDULED, subject=subject, kind=cls.kind)
            return workflow_id

    @classmethod
    async def replace(cls, *, subject: Subject | StoredSubject, **input_) -> str:
        """Start a new run of this workflow in place of the subject's active run."""
        if _in_step.get() or not engine.get_workflow_id():
            raise WorkflowError(
                "replace() runs only in a workflow body, outside every @step. Call it there."
            )
        # DBOS has no start that replaces the active run. Its cancel joins no transaction.
        # The cancel is one recorded step. A replay then cannot cancel the new run.
        await engine.run_step(
            StepOptions(name=f"{cls.kind}.replace", **_IO_RETRIES),
            partial(cls.cancel, subject, failure=REPLACED_FAILURE),
        )
        return await cls.start(subject=subject, **input_)

    @classmethod
    async def _replace_parked(cls, session: AsyncSession) -> None:
        """Cancel each run of this workflow that waits at a question, for a start that must
        not overlap. Raise ``RunOverlapError`` while a run is queued or running, and cancel
        nothing."""
        # The run that starts can have its row already.
        active_runs = [
            run
            for run in await Run.list_active(session, [cls.kind])
            if run.id != engine.get_workflow_id()
        ]
        parked_runs = [run for run in active_runs if run.is_parked]
        busy_run = next((run for run in active_runs if not run.is_parked), None)
        claimed_runs = []
        try:
            while parked_runs and not busy_run:
                run = parked_runs.pop()
                # This start takes the answer of the question, so that no answer resumes a
                # cancelled run. A run whose answer is on its way goes on.
                if await get_client().set(run.answer_claim, "1", nx=True, ex=ANSWER_CLAIM_SECONDS):
                    claimed_runs.append(run)
                else:
                    busy_run = run
            if busy_run:
                raise RunOverlapError(busy_run.id, busy_run.get_link())
            while claimed_runs:
                await claimed_runs[-1].cancel(failure=REPLACED_FAILURE)
                claimed_runs.pop()
        finally:
            # A question that stays open takes an answer again, also when a cancel fails.
            for run in claimed_runs:
                await get_client().delete(run.answer_claim)

    @classmethod
    async def _create_scheduled_run(cls, release_id: str) -> None:
        """Make the row of the tick that calls this, which is the run itself. Raise
        ``RunOverlapError`` and make none while an earlier run must finish first."""
        run_id = engine.get_workflow_id()
        # The next start finds the row, because it commits before the lock ends.
        async with lock(OVERLAP_LOCK.format(kind=cls.kind)), step_session() as session:
            # A retry has its row before it begins, and a step that runs again made it.
            if await session.get(Run, run_id):
                return
            account, _ = await cls._get_run_account(session, account_id=None)
            await Run.create_row(
                session,
                workflow_id=run_id,
                kind=cls.kind,
                account_id=account.id,
                input=None,
                release_id=release_id,
            )
            run = await session.get_one(Run, run_id)
            # A person starts Run now.
            if cls.manifest.runs.must_not_overlap(is_by_schedule=run.started_by == "schedule"):
                await cls._replace_parked(session)


def _bind_dispatch(method: classmethod) -> classmethod:
    # dispatch() is launch policy that reads. A route, a subscriber, and the cron tick
    # call it with a session bound. A workflow body calls it with none.
    policy = method.__func__

    @wraps(policy)
    async def dispatch(cls: type[Workflow], *args, **kwargs):
        async with bound_session():
            return await policy(cls, *args, **kwargs)

    return classmethod(dispatch)


def _wrap_steps(cls: type[Workflow], members: dict[str, object]) -> None:
    if cls._body_method == "run":
        # Workflows with one abstract base share the function of run(), so a mark on it
        # would be the mark of all of them.
        cls.run = _make_step(kind=cls.kind, name="run", method=members["run"], retries=0)
    for method_name, method in members.items():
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
                async with autocommit_session() as session:
                    result = await method(self, *args, **kwargs)
                    # The tick of a schedule or of a timer has no run that a page shows.
                    if self.manifest and self._workflow_id:
                        await StepResult.record(
                            session,
                            run_id=self._workflow_id,
                            function_id=engine.get_step_id(),
                            result=result,
                        )
                    return result
            finally:
                _in_step.reset(token)

        # A cancel of the run stops the step while it runs. An agent call in the step
        # then stops its agent.
        options = StepOptions(name=f"{kind}.{name}", preemptible=True)
        if retries > 0:
            options["retries_allowed"] = True
            options["max_attempts"] = retries + 1
            options["should_retry"] = lambda error: not isinstance(error, FatalError)
        while True:
            try:
                return await engine.run_step(options, _do)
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
    instance._shared_sandbox = input_.pop(_SHARED_SANDBOX_INPUT_KEY, None)
    instance._is_unattended = input_.pop(_UNATTENDED_INPUT_KEY, False)
    instance.conversation_id = input_.pop(_CONVERSATION_INPUT_KEY, None)
    instance._schedule_id = input_.pop(_SCHEDULE_INPUT_KEY, None)
    instance._release_id = input_.pop(_RELEASE_INPUT_KEY, None)
    # The body's input validates again from its wire dict. A cron fires with no input. A
    # scheduled workflow must then give every parameter a default. Druks also sets the
    # validated input on the instance, for templates and derived properties.
    run_kwargs = {}
    if cls._run_input_model:
        validated_input = cls._run_input_model.model_validate(input_)
        instance.input = validated_input
        run_kwargs = dict(validated_input)
    return instance, run_kwargs


async def _run_instance(
    cls: type[Workflow], subject: dict | None, input_: dict, *, is_cron: bool = False
):
    async with step_session() as session:
        account = await Account.get_for_run(session, input_.get(_ACCOUNT_INPUT_KEY))
    instance, run_kwargs = _bind_instance(cls, subject=subject, input_=input_, account=account)
    instance._workflow_id = engine.get_workflow_id()  # type: ignore[assignment]
    if cls.manifest and cls.manifest.sandbox and not instance._shared_sandbox:
        async with step_session() as session:
            instance._shared_sandbox = await Run.get_first_id(session, instance._workflow_id)
        instance._is_sandbox_owner = True
    # The workflow's span names the subject of the run, so that a trace store groups the
    # runs of a subject.
    attributes = {"druks.run_id": instance._workflow_id}
    if cls.app:
        attributes["druks.app"] = cls.app
    if subject:
        attributes |= {
            "druks.subject_app": subject["app"],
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
            input_=None if is_cron else input_,
            body=lambda: getattr(instance, cls._body_method)(**run_kwargs),
        )
    except dbos_error.DBOSUnexpectedStepError as error:
        # record_step_change records the failure later. A retry can come before it, and the
        # kind says that it goes on from the changed step. Not a step: a step of this run can
        # meet the same mismatch.
        if error.inputs[0] == instance._workflow_id:
            async with step_session() as session:
                run = await session.get(Run, instance._workflow_id)
                run.failure_kind = FailureKind.STEP_CHANGED.value
        raise
    finally:
        current_account_id.reset(account_token)
        current_workflow.reset(token)
        await instance._reap_run(is_ending=True)
        if instance._rig:
            # Not a step: DBOS starts no step in a cancelled run, and that run's key ends too.
            await instance._rig.revoke()


async def _run_scheduled_instance(
    cls: type[Workflow], definitions: registry.Definitions | None = None
):
    """Do what a tick of ``cls`` does. ``definitions`` are those of the release of a workflow of
    a file."""
    if cls.dispatch:
        # The cron tick runs no workflow of its own kind. It makes no Run row. It only
        # calls dispatch(), which starts the real run with a subject. It runs at body level,
        # not in a step. DBOS allows the child-start inside start() only from a workflow body.
        with registry.pin(definitions) if definitions else nullcontext():
            return await cls.dispatch()
    # The cron tick of a workflow with no dispatch() is the run itself, as the default
    # account.
    async with step_session() as session:
        account, _ = await cls._get_run_account(session, account_id=None)
        release_id = definitions.release_id if definitions else None
        # A replay keeps the release that the first attempt put in the row of the run.
        release_id = release_id or await session.scalar(
            select(Run.release_id).where(Run.id == engine.get_workflow_id())
        )
        release_id = release_id or (await Catalog.current(session)).release_id
    return await _run_instance(
        cls,
        subject=None,
        input_={
            _ACCOUNT_INPUT_KEY: account.id,
            _UNATTENDED_INPUT_KEY: True,
            _RELEASE_INPUT_KEY: release_id,
        },
        is_cron=True,
    )


def _register_entry(cls: type[Workflow]) -> None:
    # The closure binds cls outside the durable arguments. The NAME of the DBOS workflow,
    # the kind, says which class this is. Recovery then binds the class again by name. No
    # checkpoint ever holds a class object. The workflow's output is the run's result, for
    # a body that waits for the run. Each other reader takes it from ``Run.result``.
    @engine.workflow(name=cls.kind)
    async def _entry(subject: dict | None, input_: dict):
        # DBOS saves the arguments when a run starts. A run from before subjects named
        # their app replays with a subject that has none.
        if subject and "app" not in subject:
            subject = {"app": cls.subject.subject_app, **subject}
        return await _run_instance(cls, subject=subject, input_=input_)

    cls._entry = staticmethod(_entry)  # type: ignore[assignment]

    if cls.every:
        # DBOS requires the scheduled time and context in this signature.
        @engine.workflow(name=f"{cls.kind}.scheduled")
        async def _tick(_scheduled_at: datetime, context: dict | None = None) -> None:
            await _run_scheduled_instance(cls)


@cache
def get_file_entry(kind: str) -> Callable:
    """The DBOS workflow of each run of ``kind``, the workflow of a manifest file, in every
    release. It runs the version of the file that the run started on."""

    @engine.workflow(name=kind)
    async def _entry(subject: dict | None, input_: dict):
        # The row of a called run can come after its first attempt.
        definitions = await _get_definitions(kind, input_.get(_RELEASE_INPUT_KEY))
        cls = definitions.get_workflow(kind)
        # A run from before subjects named their app.
        if subject and "app" not in subject:
            subject = {"app": cls.subject.subject_app, **subject}
        input_ = {**input_, _RELEASE_INPUT_KEY: definitions.release_id}
        return await _run_instance(cls, subject=subject, input_=input_)

    return _entry


async def _get_definitions(kind: str, given: str | None = None) -> "Definitions":
    """The definitions that the run of ``kind`` of this body started on. ``given`` is the
    release that its input names, and the row of the run comes before it: a run that someone
    continued on the current file has the input of the run before it. No DBOS step is here, so
    that a run from before this replays."""
    # The definitions make classes of this module.
    from druks.manifests.definitions import Definitions  # noqa: PLC0415

    run_id = engine.get_workflow_id()
    while True:
        async with step_session() as session:
            release_id = (
                await session.scalar(select(Run.release_id).where(Run.id == run_id))
                or given
                or await Run.adopt_release(session, run_id, kind)
            )
            if release_id:
                return await Definitions.of(session, release_id)
        await asyncio.sleep(_FOLDER_WAIT_SECONDS)


@engine.workflow(name=TICK_WORKFLOW)
async def run_tick(_scheduled_at: datetime, context: dict) -> None:
    """One firing of the schedule of a workflow of a file: ``context`` names its ``kind``. It
    runs in the release that is current when it starts, also after a restart. A workflow that
    the release does not have, or whose file gives no schedule any more, runs nothing."""
    from druks.manifests.definitions import Definitions  # noqa: PLC0415

    async def read_release() -> str:
        async with step_session() as session:
            release_id = (await Catalog.current(session)).release_id
            definitions = await Definitions.of(session, release_id)
        # A step of its own for the row would end each run that waits while Druks upgrades,
        # because its replay would meet a step that it did not record.
        with registry.pin(definitions):
            workflow = get_workflow(context["kind"])
            if workflow and workflow.every and not workflow.dispatch:
                await workflow._create_scheduled_run(release_id)
        return release_id

    options = StepOptions(name=f"{TICK_WORKFLOW}.release", **_IO_RETRIES)
    options["should_retry"] = lambda error: not isinstance(error, FatalError)
    try:
        release_id = await engine.run_step(options, read_release)
    except RunOverlapError as error:
        await engine.set_event(
            EARLIER_RUN_EVENT,
            error.run_id,
            serialization_type=WorkflowSerializationFormat.PORTABLE,
        )
        return
    async with step_session() as session:
        # A tick that is a run itself can go on from another run: a retry has the release of
        # that run, and a run that someone continued has the current one.
        own_release = select(Run.release_id).where(Run.id == engine.get_workflow_id())
        release_id = await session.scalar(own_release) or release_id
        definitions = await Definitions.of(session, release_id)
    with registry.pin(definitions):
        workflow = get_workflow(context["kind"])
    if workflow and workflow.every:
        await _run_scheduled_instance(workflow, definitions)


@cache
def get_file_tick(kind: str) -> Callable:
    """The DBOS workflow of a tick that fired before ``manifest.tick`` ran the schedules of
    ``kind``, the workflow of a file. A restart or a retry goes on with such a tick."""

    @engine.workflow(name=f"{kind}.scheduled")
    async def _tick(_scheduled_at: datetime, context: dict | None = None) -> None:
        definitions = await _get_definitions(kind)
        await _run_scheduled_instance(definitions.get_workflow(kind), definitions)

    return _tick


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

    def __set_name__(self, owner: type, attribute: str) -> None:
        if self.id:  # The App already declares this instruction under another name.
            return
        self.register(owner.instructions, f"{owner.name}.{attribute}", app=owner.name)

    def identify(self, id: str, *, app: str | None = None) -> None:
        """Give the instruction its id. ``app`` is the name of the App that holds it, and it is
        None for an instruction of a Workflow file or of a Step file."""
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "app", app)

    def register(self, registry: Registry, id: str, *, app: str) -> None:
        """File the instruction in ``registry`` under ``id``."""
        self.identify(id, app=app)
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
        return await get_config(
            db_session(), agent_name=self.id, account_id=workflow.account_id, instruction=self
        )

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
        of the instruction stay."""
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
        checkpoint = f"{workflow.kind}.agent.{self.id}"
        if step:
            checkpoint = f"{workflow.kind}.step.{step}"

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
                    # quota wait can last hours, and a wait for credit days. A wait that long
                    # must not be inside a held step. Such an error then fails here. It does
                    # not sleep.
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
        # The fingerprint of the API key and the model that the run waited for last.
        last_unpaid = None
        while True:
            try:
                result = await engine.run_step(
                    # A cancel of the run stops the call while its agent runs.
                    StepOptions(name=checkpoint, preemptible=True),
                    _invoke,
                    last_failure,
                )
            except BrowserProfileNeededError as error:
                await workflow._wait_for_browser(error)
                continue
            except HarnessKnownLimitError:
                # No provider refused this call, so the call after the wait reads of no
                # failure.
                wait = await engine.run_step(
                    StepOptions(name=f"{checkpoint}.retry_wait"),
                    _quota_wait,
                    self,
                    workflow.account_id,
                    agent_id,
                    is_refused=False,
                )
                await self._wait_out_quota(
                    workflow=workflow,
                    wait=wait,
                    agent_id=agent_id,
                    checkpoint=checkpoint,
                    is_refused=False,
                )
                continue
            except HarnessKnownCreditError as error:
                # No provider refused this call, so the call after the wait reads of no
                # failure.
                unpaid = (error.key_fingerprint, error.model)
                await workflow._wait_for_credit(
                    error, seconds=error.wait_seconds, is_first=unpaid != last_unpaid
                )
                last_unpaid = unpaid
                continue
            except HarnessCreditError as error:
                # A call on a subscription has no key to add credit to.
                if not error.key_fingerprint:
                    raise
                last_failure = str(error)
                # The wait can last days, so the call gets its transient retries again.
                transient_retry_index = 0
                unpaid = (error.key_fingerprint, error.model)
                await workflow._wait_for_credit(
                    error, seconds=ModelCredit.hold_seconds, is_first=unpaid != last_unpaid
                )
                last_unpaid = unpaid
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
                    wait = await engine.run_step(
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
                await engine.sleep(wait_seconds)
            else:
                if last_unpaid and workflow.conversation_id:
                    await _post_to_chat(
                        workflow.workflow_id, name="chat.report_credit_resume", post=report_resume
                    )
                # Only a call at body level adds its result to the journal, on the first pass
                # and on a replay. A call inside a step returns early. On replay, its
                # memoized step skips it.
                workflow.journal.add(result)
                return result

    async def _wait_out_quota(
        self, workflow, wait: dict, agent_id: str | None, checkpoint: str, is_refused: bool = True
    ) -> bool:
        """Sleep until the usage limit that refused the call is over. Return whether a usage
        scrape said when that is. During the sleep, the run reads the usage again each hour,
        and when an account, a model, or a billing changes. The run tells each time that
        differs from the last one. The call runs at once when the limit is over, or when the
        agent switched. ``checkpoint`` is the name of the checkpoint of the call.
        ``is_refused`` says whether the provider refused this call. A call that waits for the
        refusal of another call also runs when that refusal no longer stands."""
        told_time = None
        while wait["wait_seconds"] > 0:
            if wait["resumes_at"] and wait["resumes_at"] != told_time:
                told_time = wait["resumes_at"]
                await set_run_phase(QUOTA_WAIT_PHASE, ends_at=told_time)
                if workflow.conversation_id:
                    local_time = told_time.astimezone(ZoneInfo(get_settings().timezone))
                    await _post_to_chat(
                        workflow.workflow_id,
                        name="chat.report_quota_wait",
                        post=partial(
                            report_wait, body=QUOTA_WAIT_MESSAGE.format(resumes_at=local_time)
                        ),
                    )
                if wait["wait_seconds"] > _QUOTA_LONG_WAIT_SECONDS:
                    await _notify_quota_wait(workflow.workflow_id, workflow._subject, told_time)
            elif wait["looks_again_at"]:
                # No scrape says when the limit is over, so the run page shows when the run
                # looks again.
                await set_run_phase(QUOTA_WAIT_PHASE, ends_at=wait["looks_again_at"])
            is_woken = await workflow.sleep(
                min(wait["wait_seconds"], _QUOTA_READ_AGAIN_SECONDS),
                label=QUOTA_WAIT_PHASE,
                until=_PROVIDER_TOPIC,
            )
            # The sleep reached the time that the run told, so the call runs.
            if told_time and not is_woken and wait["wait_seconds"] <= _QUOTA_READ_AGAIN_SECONDS:
                break
            # Every run that waits gets the wake. The step says how long this run still waits.
            # A replay then waits in the same way.
            wait = await engine.run_step(
                StepOptions(name=f"{checkpoint}.wait_remaining"),
                _quota_wait,
                self,
                workflow.account_id,
                agent_id,
                wait,
                is_refused=is_refused,
            )
        if told_time and workflow.conversation_id:
            await _post_to_chat(
                workflow.workflow_id, name="chat.report_quota_resume", post=report_resume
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
        return await get_config(
            session, agent_name=self.id, account_id=account_id, instruction=self
        )

    @classmethod
    async def wake_runs_waiting_for_provider(cls, session: AsyncSession) -> None:
        """Wake every run that waits for the end of a quota window, or for credit on an API
        key, so that it reads its agent's provider, account and key again. The wake commits
        with the session."""
        running_ids = await session.scalars(
            select(Run.id).where(Run.state == RunState.RUNNING.value)
        )
        for run_id in running_ids:
            if await engine.get_event(run_id, _WAITING_ON_EVENT) == _PROVIDER_TOPIC:
                await engine.send_in_transaction(session, run_id, {}, topic=_PROVIDER_TOPIC)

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
        **context,
    ):
        """The raw execution: read what the call needs, provision or attach a host,
        run the harness, record the call. ``__call__`` makes the call durable and handles a
        call inside a step. Each read is a unit of work of its own. No connection then stays
        idle through the boot, the preparation, or the run."""
        if not (self.prompt or self.prompt_text):
            raise WorkflowError(
                f"instruction {self.id!r} has no prompt to render. Set its prompt= to the path "
                "of a template, or its prompt_text= to the prompt itself."
            )
        contract = contract or self.contract
        workflow = current_workflow.get()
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
            # A call inside a step cannot wait. A wait releases the warm sandbox of the
            # run with the files in it, and a call on that sandbox starts none.
            can_wait = not running_call and not _in_step.get() and not workflow._host
            if can_wait and config.subscription:
                refusal = await AgentCall.lookup_limit_refusal(
                    session, config.subscription, config.model
                )
                if refusal:
                    raise HarnessKnownLimitError(refusal.last_error)
            if can_wait and config.api_key:
                hold_seconds = await ModelCredit(config.api_key, config.model).get_hold_seconds()
                if hold_seconds:
                    error = HarnessKnownCreditError("The credit of the API key is used up.")
                    error.key_fingerprint = config.api_key.get_fingerprint()
                    error.model = config.model
                    error.wait_seconds = hold_seconds
                    raise error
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
            # The call that a usage limit or used-up credit stopped, when this call continues
            # its session.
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
                # running did neither, so the attempt after it picks the same session. A call
                # refused for credit before the agent used a token added only its prompt to
                # the session. The run can get such a refusal for days, so none counts.
                calls = [
                    call
                    for call in await AgentCall.list_for_run(session, workflow_id)
                    if call.agent == self.id
                    and call.status in (AgentCallStatus.SUCCEEDED, AgentCallStatus.FAILED)
                    and (call.failure_code != HarnessCreditError.code or call.token_usage)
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
                # The retry after a usage limit, after used-up credit, or after a result that
                # Druks refused, continues the session of the call that failed, so the agent
                # does not do the work of that call again.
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
        has_browser = bool(self.browser)
        if is_multi_site and workflow._shared_sandbox:
            # A shared box cannot hold the browser key of each call.
            has_browser = False
        if has_browser:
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
                        sign_ins = await list_sign_in_facts(session, account, services)
                        if sign_ins:
                            facts = await render_prompt("chat/_sign_ins.md", sign_ins=sign_ins)
                            # The facts follow the list of the lessons, so a heading
                            # keeps them apart.
                            agent_prompt = (
                                f"{agent_prompt}\n\nThe person's sign-ins:\n{facts.strip()}"
                            )
                # A File argument that someone deleted, or that does not exist, stops the call
                # before the box exists. The workspace ships the rest when the box runs. The
                # template reads each file as its path in the VM.
                for value in context.values():
                    for file in value if type(value) is list else [value]:
                        if type(file) is File:
                            record = await session.get(FileRecord, file.id)
                            if not record or record.deleted_at:
                                raise FileUnavailableError(
                                    f"file {file.id} is deleted or does not exist. Pass a "
                                    "file that exists."
                                )
                prompt_context = await workflow.get_prompt_context(**context)
                template = await self.get_prompt_template(prompt_context)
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
                shared_host = None
                if self.browser and not is_multi_site:
                    scope = call_id
                else:
                    shared_host = await workflow._lease_shared_host(
                        config,
                        refs,
                        env,
                        agent=self.id,
                        skills=skills,
                        include_plugins=self.include_plugins,
                        workspace=workspace,
                        connections=connections,
                        running_host_id=running_call.sandbox_host_id if running_call else None,
                    )
                    if shared_host:
                        host_id = shared_host.id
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
                    shared_host=shared_host,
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

                context_on_box = await self._upload_files(
                    context=prompt_context, host=runner.host, call_id=call_id
                )
                context_on_box.setdefault("workflow", workflow)
                context_on_box["workspace"] = runner
                prompt = await template.render_async(**context_on_box)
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
                    # Only the prompt for the files that came back names where they are.
                    retry = retry_prompt.format(
                        failure=last_failure, work_root=runner.host.work_root
                    )
                    prompt = f"{prompt}\n\n{retry}"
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
                        schema=contract.model_json_schema(),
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
                    has_work = result.error.retry is Retry.QUOTA
                    if result.error.retry is Retry.CREDIT:
                        result.error.model = model
                        if config.api_key:
                            result.error.key_fingerprint = config.api_key.get_fingerprint()
                            await ModelCredit(config.api_key, model).hold_calls()
                        # The provider can refuse the call before the agent uses a token.
                        has_work = bool(usage)
                    # The wait for the limit, or for credit, releases this box. The call after
                    # the wait continues this session, and gets back the files of the agent. A
                    # call inside a step does not wait, so it saves nothing.
                    if can_continue_session and not _in_step.get() and has_work:
                        try:
                            await runner.host.download_work_files(
                                local=artifact_dir / call_id / _WORK_ARCHIVE_FILENAME
                            )
                        except Exception as error:  # noqa: BLE001 — the limit error stands
                            logger.warning(
                                "Druks kept no files of agent call %s for the call after its "
                                "wait: %s",
                                call_id,
                                error,
                            )
                    raise result.error
                try:
                    output, workspace_files = self._parse_output(
                        contract, result, step=step, workflow_kind=workflow.kind
                    )
                    if workspace_files:
                        # The files come from the box. Druks records them while the box runs.
                        async with step_session() as session:
                            await runner.host.save_files(
                                session,
                                workspace_files,
                                app=workflow.app,
                                agent_call_id=call_id,
                            )
                    event, artifact = self._get_event_and_artifact(contract, output)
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

        if artifact:
            async with step_session() as session:
                await Artifact.record(
                    session,
                    call_dir=artifact_dir / call_id,
                    call_id=call_id,
                    event=event,
                    **artifact,
                )
        return output.to_result()

    async def _upload_files(self, context: dict, host: "Host", call_id: str) -> dict:
        # Druks uploads each File argument to the call's directory on the box. The context then
        # holds its path there, at the top level or inside a list.
        context_on_box = {}
        for key, value in context.items():
            if type(value) is File:
                context_on_box[key] = await value.upload(host, call_id)
            elif type(value) is list:
                context_on_box[key] = [
                    await item.upload(host, call_id) if type(item) is File else item
                    for item in value
                ]
            else:
                context_on_box[key] = value
        return context_on_box

    def _parse_output(
        self,
        contract: type[InstructionOutput],
        result: "AgentResult",
        *,
        step: str | None,
        workflow_kind: str,
    ) -> tuple[InstructionOutput, list[File]]:
        """The answer of the agent as ``contract``. An answer that does not fit fails with
        one reason for two readers: Druks gives it to the agent for its second try, and a
        run that fails shows it to a person."""
        workspace_files: list[File] = []
        try:
            output = contract.model_validate(
                result.output, context={"workspace_files": workspace_files}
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
            where = f"the step '{step}' of" if step else f"the instruction '{self.id}' in"
            raise HarnessInvalidOutputError(
                f"The agent of {where} the workflow '{workflow_kind}' gave an answer that "
                f"does not fit its outputs: {'; '.join(reasons)}. The answer must fit these "
                "outputs. When a workflow fails with this reason, start it again, or make "
                f"the prompt of the instruction '{self.id}' ask for these outputs."
            ) from error
        return output, workspace_files

    def _get_event_and_artifact(
        self, contract: type[InstructionOutput], output: InstructionOutput
    ) -> tuple[dict[str, str], dict[str, str]]:
        event = output.to_event()
        artifact = output.to_artifact()
        if event and not artifact:
            raise WorkflowError(
                f"{contract.__name__}.to_event() returned an event without an "
                "artifact. Implement to_artifact() for the saved result."
            )
        return event, artifact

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
    *,
    is_refused: bool = True,
) -> dict:
    """How long a call that a usage limit refused waits before it runs again, and the time
    that the run tells for it. Each usage scrape of its subscription gives that time: one
    minute after the limit resets. ``previous_wait`` is the wait so far, when the run looks
    again during it. A scrape that shows no exhausted window that stops the model ends the
    wait. With no time, the run looks again once, five minutes after the refusal.
    ``is_refused`` says whether the provider refused this call. A call that waits for the
    refusal of another call waits only while that refusal stands. It runs as a step of its
    own, so that a replay waits in the same way and does not poll the usage again."""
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
            # The refusal stands no longer: a new scrape shows room, another call of the
            # model ran after it, or it is one hour old. This call then asks the provider.
            if not is_refused and not await AgentCall.lookup_limit_refusal(
                session, config.subscription, config.model
            ):
                return {**wait, "wait_seconds": 0, "resumes_at": None, "looks_again_at": None}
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
    if not previous_wait:
        await set_run_phase("waiting_for_quota", model=wait["model"])
    return {
        **wait,
        "wait_seconds": wait_seconds,
        "resumes_at": resumes_at,
        "looks_again_at": looks_again_at,
    }
