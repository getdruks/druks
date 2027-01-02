"""The steps of a workflow of a manifest file: how a run does each one. ``workflow_body``
holds the body that goes through the steps.

A step is two checkpoints of the run: ``<kind>.step.<name>``, which fills its values and
runs its script, and ``<kind>.step.<name>.write``, which saves the answer. So a replay
does not run a finished step again, a write that runs again saves the answer that the
script gave, and a step that the run skipped stays skipped. An ``instruction`` step, and a
``uses`` step on a Step file with a ``prompt``, is three: ``<kind>.step.<name>.read``, the
call ``<kind>.step.<name>``, and ``<kind>.step.<name>.write``. An ``ask`` step is the
checkpoint ``<kind>.step.<name>.read``, and then the run waits on the gate ``ask``. With
``approves``, the run saves the approval in ``<kind>.step.<name>.write`` after Approve,
with each text that the person changed in the question. A ``uses`` step on a Workflow file
is two: ``<kind>.step.<name>.read``, which lists the start of the workflow of that file,
and ``<kind>.step.<name>.write``, which saves its outputs. Between them the body starts
that workflow and waits for it. With ``forEach``, the read lists one start for each item,
``<kind>.step.<name>.for_each`` checks the starts of one pass, and the body starts each
workflow and then waits for all of them. A step with an ``actor`` starts with one more
checkpoint, ``<kind>.step.<name>.actor``, which finds the sign-ins of that user, as
``find_user_sign_ins`` says. While the user has none that allows the app, the run waits on
the gate ``ask`` and then reads them again. A ``call`` step is two checkpoints, as a step
with a script: ``<kind>.step.<name>`` calls the client of the service and holds its
answer. With ``repeat``, each try has its own checkpoints. The write also keeps the answer
of ``until``. Each wait has its own checkpoint. A step with ``announce`` ends with the
checkpoint ``<kind>.step.<name>.announce``, which fills the sentence. After a request for
changes, the run does the steps again. A step that it then skips has the checkpoint
``<kind>.step.<name>.left_out``, which empties what the step gave before. In a workflow
with no repository, a step with a GitHub sign-in whose answer is from an agent gets its
token in the checkpoint ``<kind>.step.<name>.github``. A step with a script gets the token
in the checkpoint of its script.

No checkpoint starts a run. A checkpoint lists what its work starts, and the body starts
it, as ``starts`` says."""

import copy
import functools
import inspect
import logging
import posixpath
from collections.abc import Callable, Container
from datetime import UTC, datetime
from pathlib import Path
from types import NoneType
from typing import TYPE_CHECKING, ClassVar
from zoneinfo import ZoneInfo

import jinja2
import pydantic
from blinker import signal
from dbos import error as dbos_error
from githubkit.exception import RequestError, RequestFailed
from pydantic_core import to_json, to_jsonable_python
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import druks.workflows
from druks import registry, ui
from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.core.models import uuid7_str
from druks.durable import Run, RunState, engine
from druks.durable.engine import autocommit_session, bound_session, step_session
from druks.durable.exceptions import FatalError
from druks.files import File
from druks.files.exceptions import FileError
from druks.prompts.constants import TEMPLATE_ERRORS
from druks.prompts.resolver import TemplateTime, get_template_from_text, render_text
from druks.sandbox import repo as checkout
from druks.sandbox.constants import EXEC_TIMEOUT_SECONDS
from druks.sandbox.datastructures import SandboxSecret
from druks.sandbox.exceptions import CommitNotFoundError, SandboxDownloadError
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import exceptions as service_errors
from druks.services.base import Connection, ServiceField
from druks.services.constants import NO_SIGN_IN_CLIENT
from druks.services.github import Github
from druks.services.github.exceptions import (
    GitHubOwnerUnknownError,
    GitHubUnavailableError,
    RepositoryNotFoundError,
)
from druks.signals import every_signal
from druks.workflows import AskReply, step
from druks.workspaces import RepoWorkspace, Workspace

from . import constants, exceptions, python_types, schemas, spec, starts
from .cells import Clock, ValueCells
from .contracts import ManifestOutput, StoredFile
from .datastructures import NoBox
from .field_types import FileType, UserType
from .models import Changes
from .starts import EventDelivery, Start, run_recorded

if TYPE_CHECKING:
    from .workflow_body import ManifestWorkflow

logger = logging.getLogger(__name__)


class PinnedWorkspace(RepoWorkspace):
    """The checkout of the repository of a run of a file, at the commit that the run
    pinned when it started. Its box holds one GitHub token, which reaches only that
    repository: the token of the sign-in that the step acts with, or else the token of
    the GitHub App when the App covers the repository. The token only reads, unless the
    step names ``github.write``. With no sign-in and no App that covers the repository,
    the box holds no GitHub token. Git then reads a public repository with no token, and
    nobody authors its commits."""

    def __init__(self, subject) -> None:
        super().__init__(subject)
        # The run sets its pin, and the step its sign-in, before the step asks for a box.
        workflow = druks.workflows.current_workflow.get()
        self.pin = workflow.pin
        self.github_sign_in = workflow.github_sign_in

    @classmethod
    async def read_pin(cls, repo: str | None) -> dict | None:
        """The repository ``repo`` and the head commit of its default branch, as GitHub
        answers them now, and whether the GitHub App covers the repository. None when there
        is no repository. A repository that GitHub does not find, or that holds no commit,
        fails the run at once: a new read would find none either."""
        if repo:
            commit, covered = await cls.read_head_commit(repo)
            return {"repo": repo, "commit": commit, "covered": covered}

    @classmethod
    async def read_head_commit(cls, repo: str) -> tuple[str, bool]:
        """The head commit of the default branch of ``repo``, as GitHub answers it now, and
        whether the GitHub App covers the repository. A repository that GitHub does not
        find, or that holds no commit, raises ``FatalError``: a new read would find none
        either. Any other failure raises ``GitHubUnavailableError``."""
        failure = f"Druks could not read the head commit of the repository '{repo}'"
        try:
            return await Github.get_head_commit(repo)
        except RepositoryNotFoundError as error:
            raise FatalError(str(error)) from error
        except RequestFailed as error:
            status = error.response.status_code
            # GitHub's answer for a repository with no commit.
            if status == 409:
                raise FatalError(
                    f"The repository '{repo}' is empty. Push a first commit to it, then start "
                    "the workflow again."
                ) from error
            raise GitHubUnavailableError(
                f"{failure}: GitHub answered with the status {status}. Start the workflow again "
                "later."
            ) from error
        except RequestError as error:
            raise GitHubUnavailableError(
                f"{failure}: GitHub did not answer. Start the workflow again later."
            ) from error

    @property
    def repo(self) -> str:
        return self.pin["repo"]

    @property
    def ref(self) -> None:
        return

    @property
    def commit(self) -> str:
        return self.pin["commit"]

    @classmethod
    async def get_secrets(cls, subject) -> list[SandboxSecret]:
        workflow = druks.workflows.current_workflow.get()
        pin = workflow.pin
        if not workflow.github_sign_in and not pin["covered"]:
            if workflow.github_access == "write":
                raise FatalError(
                    f"The GitHub App does not cover the repository '{pin['repo']}'. "
                    "Install the App on the repository or remove 'github.write'."
                )
            return []
        return [
            await cls.github.get_sandbox_secret(
                (pin["repo"],), access=workflow.github_access, sign_in_id=workflow.github_sign_in
            )
        ]

    async def clone(self) -> None:
        if self.github_sign_in:
            # Git copies the co-author hook from the box when it clones the repository.
            connection = await Connection.get_or_none(self.github_sign_in)
            await self.github.prepare_sandbox(self.host, connection)
        try:
            if self.pin["covered"] and not self.github_sign_in:
                await super().clone()
            else:
                # Only a clone as the App can retry with a new App token.
                await checkout.ensure(
                    self.host,
                    repo_url=f"https://github.com/{self.repo}",
                    ref=None,
                    target_path=self.repo_path,
                    commit=self.commit,
                )
        except CommitNotFoundError as error:
            raise self._get_commit_gone_error() from error

    async def prepare(self) -> None:
        if self.pin["covered"] and not self.github_sign_in:
            await super().prepare()
        else:
            await self.clone()

    async def prepare_folder(self) -> None:
        try:
            await super().prepare_folder()
        except CommitNotFoundError as error:
            raise self._get_commit_gone_error() from error

    def _get_commit_gone_error(self) -> FatalError:
        return FatalError(
            f"The commit {self.commit} that the workflow uses is no longer in the "
            f"repository '{self.repo}', for example after a force push. Start the "
            "workflow again."
        )


class StepRunner:
    """One step of a workflow of a file, and how a run does it. What the step does chooses
    the class, as ``get_class`` says. One object does the step in each run, so it
    holds what the files say, and nothing of a run: each method takes the ``run``.

    The body of the run calls ``do``. ``do`` calls the checkpoints of the step, which
    ``list_checkpoints`` lists, each one through ``get_checkpoint``. DBOS keeps the answer
    of a checkpoint with pickle, so a checkpoint answers plain JSON.

    A step first reads ``{"record": ..., "workflow": ..., "now": ...}``: the row of the
    run, the values of the run and the time of the read. Each checkpoint reads them
    again, so the templates that one checkpoint fills read the same time.

    Each class gets the same arguments and takes what it needs. ``records`` and
    ``instructions`` are those of the file of the workflow, by name, and ``manifests`` holds
    the files of the installation. ``givers`` gives a type to an output with only a name, as
    ``ManifestSet.list_typed_values`` says. ``readable_names`` holds the names that the step
    can read under ``workflow``."""

    # Whether the step is finished when a person stops the run at it.
    is_finished_by_stop: ClassVar[bool] = False
    # The model of an answer that the step gives. A run that continues on this file brings such
    # answers.
    answer_model: type[pydantic.BaseModel] = ManifestOutput

    @staticmethod
    def get_class(
        workflow_step: spec.WorkflowStep, manifests: spec.ManifestSet
    ) -> "type[StepRunner]":
        """The one place that tells what runs a step. A step with ``uses`` on a Step file does what
        that file does."""
        if step_file := manifests.steps.get(workflow_step.uses):
            return ScriptStep if step_file.run else AgentStep
        if workflow_step.for_each:
            return ForEachStep
        return RUNNERS[workflow_step.way]

    @classmethod
    def make_all(
        cls,
        workflow: spec.AppWorkflow | spec.Workflow,
        givers: list[spec.Entry],
        *,
        records: dict[str, spec.Record],
        instructions: dict[str, spec.Instruction],
        manifests: spec.ManifestSet,
    ) -> "dict[str, StepRunner]":
        """The runner of each step of ``workflow``, in their order, by the name of the step.
        ``records`` and ``instructions`` are those of the file of the workflow, by name, and
        ``manifests`` holds the files of the installation."""
        readable_names = manifests.list_readable_names(workflow, instructions)
        return {
            workflow_step.name: cls.get_class(workflow_step, manifests)(
                workflow_step,
                workflow,
                records=records,
                instructions=instructions,
                manifests=manifests,
                givers=givers,
                readable_names=names,
            )
            # The last set holds what the workflow has after its last step.
            for workflow_step, names in zip(workflow.steps, readable_names, strict=False)
        }

    def __init__(
        self,
        workflow_step: spec.WorkflowStep,
        workflow: spec.AppWorkflow | spec.Workflow,
        *,
        records: dict[str, spec.Record],
        instructions: dict[str, spec.Instruction],
        manifests: spec.ManifestSet,
        givers: list[spec.Entry],
        readable_names: set[str],
    ) -> None:
        self.step = workflow_step
        self.records = records
        self.readable_names = readable_names
        self.record = records[workflow.record] if workflow.record else None
        # The fields of the record that have a column, and those that list rows.
        self.columns = []
        self.lists = {}
        # The key of the record behind each link, by the name of the link.
        self.link_keys = {}
        if self.record:
            self.columns = self.record.list_column_fields(records)
            self.lists = {
                field.name: field for field in self.record.fields if field.lists_rows(records)
            }
            self.link_keys = self.record.get_link_keys(records)

    def name_checkpoint(self, part: str) -> str:
        """The name of the checkpoint ``part`` of the step, without the kind of the workflow.
        The checkpoint that does the work of a step has the name of the step, and its
        part is empty."""
        return f"step.{self.step.name}.{part}" if part else f"step.{self.step.name}"

    def list_checkpoints(self) -> dict[str, Callable]:
        """The method of each checkpoint of the step, by its part."""
        return {"announce": self.fill_announcement} if self.step.announce else {}

    def declare(self) -> dict[str, Callable]:
        """The checkpoints of the step as attributes of the class of its workflow. Workflow
        makes each ``@step`` of the class a checkpoint named after its attribute. A name
        with a dot is no Python name, so it never hides a method of Workflow."""
        return {
            # ``step`` marks the function that it gets, and Python marks no bound method.
            self.name_checkpoint(part): step(functools.partial(method))
            for part, method in self.list_checkpoints().items()
        }

    def get_checkpoint(self, run: "ManifestWorkflow", part: str = "") -> Callable:
        """The checkpoint ``part`` of the step in ``run``. Only the body calls it."""
        return getattr(run, self.name_checkpoint(part))

    def describe(self, run: "ManifestWorkflow") -> str:
        """The step and its workflow, as an error names them."""
        return f"The step '{self.step.name}' of the workflow '{run.kind}'"

    async def do(self, run: "ManifestWorkflow", values: dict, fallbacks: dict) -> dict | None:
        """Do the step in the body of ``run`` with ``values``, the values of the run. Give
        what ``write`` answers, or None for a step that the run skips.

        ``fallbacks`` holds each name that the step gave before a request for changes, with
        the input of that name, or None. The run takes that value for a name that the new
        answer leaves out."""
        raise NotImplementedError

    async def try_sample(self, run: "ManifestWorkflow", sample: dict) -> dict:
        """What ``try_step`` of the workflow gives for the step on ``sample``, with nothing
        saved. A check has nobody who answers a step that waits for a person, so this raises
        ``StepAsksPersonError``. ``OutputStep`` tries each other step."""
        raise exceptions.StepAsksPersonError(f"{run.manifest.name}.{self.step.name}")

    async def read_given(self, run: "ManifestWorkflow", values: dict) -> dict:
        given = {"record": None, "workflow": values, "now": TemplateTime.now(UTC)}
        if self.record:
            async with step_session() as session:
                row = await run.subject
                given["record"] = await type(row).read_fields(session, row.id)
        return given

    async def get_skip_reason(self, given: dict) -> str | None:
        """Why the run skips the step, and None for a step that runs: a value that
        ``needs`` names is empty, as ``is_empty_need`` says, or ``when`` is false.
        A need names a value of the run, or else, when the run has none, a field of the
        record, also through one link, such as ``product.profile``."""
        for need in self.step.needs:
            # Each run has the facts that Druks gives, so a need that names one is never
            # empty.
            if need.split(".")[0] not in constants.FACTS and python_types.is_empty_need(
                read_value(need, given, self.link_keys)
            ):
                return f"one of its needs is empty: {', '.join(self.step.needs)}"
        if self.step.when and not await self.is_true("when", self.step.when, given):
            return "'when' is false"

    async def is_true(self, key: str, text: str, given: dict) -> bool:
        template = get_template_from_text(text, is_typed=True)
        try:
            value = await template.render_async(**given)
            return pydantic.TypeAdapter(bool).validate_python(value)
        except TEMPLATE_ERRORS as error:
            raise FatalError(
                f"The step '{self.step.name}' cannot read '{key}' as a boolean: {error}. "
                "Write a template that gives true or false."
            ) from error

    async def fill_announcement(self, run: "ManifestWorkflow", values: dict) -> str:
        """The checkpoint ``announce``: the sentence of ``announce``, or the label of the
        step when Druks cannot fill it."""
        given = await self.read_given(run, values)
        template = get_template_from_text(self.step.announce)
        try:
            return await template.render_async(**given)
        except TEMPLATE_ERRORS as error:
            # The step did its work, so a sentence that Druks cannot fill stops nothing.
            logger.warning(
                "The step '%s' of the workflow '%s' cannot fill 'announce': %s. Correct the "
                "template.",
                self.step.name,
                run.kind,
                error,
            )
            return self.step.get_label()

    async def write(
        self,
        run: "ManifestWorkflow",
        checked_answers: list[pydantic.BaseModel],
        *,
        fallbacks: dict,
        original: dict | None = None,
        approval: dict | None = None,
    ) -> dict:
        """Save ``checked_answers`` on the row, and ``approval`` by the name of its field.
        Druks writes each answer named like a column of the record to that field, unless it
        gives what ``original``, the record that the step read, holds. A link gives what the
        step read when it gives the key of the row that the step read. An answer named like
        a ``many`` field that lists a record saves the rows of that field, as
        ``RecordRow.save_rows`` says.

        Give the outputs of the step as ``answer``, what the feed line of the step names as
        ``written``, and what ``list_change_starts`` of the run gives for the change as
        ``starts``. A name of ``fallbacks`` that the answers leave out, or give as null, is
        one of ``left_out``. Its field of the row becomes empty, but never the key."""
        failure = self.describe(run)
        answer = {}
        fields = dict(approval or {})
        listed_rows = {}
        column_names = {field.name for field in self.columns}
        for checked in checked_answers:
            # An optional output that the step leaves out changes no field.
            answer |= checked.model_dump(mode="json", exclude_unset=True)
            given = checked.model_dump(exclude_unset=True)
            fields |= {name: value for name, value in given.items() if name in column_names}
            for name, rows in given.items():
                # An empty list is an answer: it removes the rows of a record with no key.
                # ast-grep-ignore: rule-2
                if name in self.lists and rows is not None:
                    listed_rows[name] = rows
        # The answer after a request for changes replaces the earlier one in full, and a null
        # leaves an earlier name out. False, 0 and an empty list are answers.
        # ast-grep-ignore: rule-2
        left_out = [name for name in fallbacks if answer.get(name) is None]
        answer = {name: value for name, value in answer.items() if name not in left_out}
        fields = {name: value for name, value in fields.items() if name not in left_out}
        # A row always has its key.
        fields |= {
            field.name: None for field in self.columns if field.name in left_out and not field.key
        }
        listed_rows |= {name: [] for name in left_out if name in self.lists}
        if original:
            # A link gives the key of a row, and the step read the fields of that row.
            as_read = original | {
                name: original[name][key] for name, key in self.link_keys.items() if original[name]
            }
            fields = {name: value for name, value in fields.items() if value != as_read[name]}
        written = []
        starts = []

        if fields or listed_rows:
            # One transaction, so a row that Druks refuses leaves each field and each
            # row of the step as it was.
            async with step_session() as session:
                row = await run.subject
                changed = Changes()

                if fields:
                    changed = await type(row).write_fields(session, row.id, fields, failure=failure)
                    names = changed.get((self.record.name, row.id), set())
                    written = [name for name in fields if f"{self.record.name}.{name}" in names]
                for name, rows in listed_rows.items():
                    original_rows = []
                    if original:
                        original_rows = original[name]
                    counts = await type(row).save_rows(
                        session,
                        row.id,
                        self.lists[name],
                        rows,
                        original=original_rows,
                        changed=changed,
                        failure=failure,
                    )
                    if any(counts.values()):
                        saved = ", ".join(
                            f"{count} {change}" for change, count in counts.items() if count
                        )
                        written.append(f"{name} ({saved})")
                starts = await run.list_change_starts(session, changed)
        return {"answer": answer, "left_out": left_out, "written": written, "starts": starts}

    async def save_answer(self, run: "ManifestWorkflow", *args) -> dict:
        """Call the checkpoint ``write`` with ``args`` in the body, and then do what its answer
        asks for, as ``finish_write`` says."""
        result = await self.get_checkpoint(run, "write")(*args)
        await self.finish_write(run, result)
        return result

    async def finish_write(self, run: "ManifestWorkflow", result: dict) -> None:
        """Record a feed line with what ``result``, the answer of ``write``, wrote, and start
        what it lists."""
        if result["written"]:
            summary = f"{self.step.name}: {', '.join(result['written'])}"
            if person := result.get("by"):
                summary += f" by {person}"
            await run._announce("fields.written", {"summary": summary}, is_feed_only=True)
        await run.start_listed(result["starts"])


class AskStep(StepRunner):
    """A step with ``ask``, where the run waits for a person, with the controls ``continue``
    and ``stop``. Its checkpoint ``read`` gives what the step read, and under
    ``accounts`` the names of the accounts of each service that the shown values name, by
    the slug of the service.

    The ask holds what ``get_asked`` gives for the values that the step names. It holds
    each text that the person can edit apart, with the name, the label, the type and the
    longest length of its field. Such a text is a ``text`` or a ``markdown`` field with
    ``editable`` and no ``choices``, that the approval of the step covers. The ask of a
    step with ``approves`` also holds each value that the approval covers, as
    ``Record.get_covered_values`` gives it. When a person approves, the method
    ``list_changed_fields`` of the workflow compares these values with the row. The
    checkpoint ``write`` of such a step saves the approval after Approve, with each text
    that the person changed. With ``requestChanges``, the ask also has the control
    ``request_changes``, with a note."""

    is_finished_by_stop = True

    def __init__(
        self,
        workflow_step: spec.WorkflowStep,
        workflow: spec.AppWorkflow | spec.Workflow,
        *,
        givers: list[spec.Entry],
        **declared,
    ) -> None:
        super().__init__(workflow_step, workflow, givers=givers, **declared)
        self.workflow = workflow
        self.givers = givers
        self.approval_field = None
        self.editable_fields = {}
        if workflow_step.approves:
            self.approval_field = self.record.fields_by_name[workflow_step.approves]
            fields = self.record.get_editable_fields(self.approval_field)
            self.editable_fields = {
                name: fields[name] for name in workflow_step.ask if name in fields
            }
        # Each other name that the step shows, with the part that gives its type.
        self.shown_entries = [
            (name, workflow.find_asked(name, self.records, givers))
            for name in workflow_step.ask
            if name not in self.editable_fields
        ]
        # The fields whose accounts the shell draws, as ``spec.Field`` says.
        self.previewed_fields = [
            field
            for field in (self.record.fields if self.record else [])
            if field.preview and field.name in workflow_step.ask
        ]
        # The answer is each text that the person changed.
        self.edits_model = python_types.create_model(
            f"{workflow_step.name}_answer",
            {
                name: (python_types.value_type(field, self.records), None)
                for name, field in self.editable_fields.items()
            },
            ManifestOutput,
        )
        self.answer_model = self.edits_model

    def list_checkpoints(self) -> dict[str, Callable]:
        checkpoints = super().list_checkpoints() | {"read": self.read}
        if self.step.approves:
            checkpoints["write"] = self.write_approval
        return checkpoints

    async def do(self, run: "ManifestWorkflow", values: dict, fallbacks: dict) -> dict | None:
        """Ask the person. The answer holds ``answers``: one text for each question, in the
        order of the questions, and an empty text for a question with no answer. After
        Approve, ``edited`` holds each value of the run whose text the person changed.

        ``StepStoppedError`` after ``stop``, and ``ChangesRequestedError`` after
        ``request_changes``. ``NothingToAskError`` when each value that the step names is
        empty: the run asks nobody."""
        given = await self.get_checkpoint(run, "read")(values)
        if not given:
            return
        shown = {name: read_value(name, given, self.link_keys) for name in self.step.ask}
        questions, request = self.make_request(given, shown)
        gate = AskReply
        if self.step.request_changes:
            gate = druks.workflows.AskReplyWithNote
        reply = await gate.wait(input_request=request)
        if reply.action == "request_changes":
            raise exceptions.ChangesRequestedError(reply.answered_by, reply.note)
        if reply.action == "stop":
            raise exceptions.StepStoppedError(reply.answered_by)
        # The person answers only the questions that they choose.
        answers = [reply.answers.get(str(number), "") for number in range(len(questions))]
        result = {"answer": {"answers": answers}}
        if self.step.approves:
            covered = self.record.get_covered_values(self.approval_field, shown | reply.edits)
            approved = await self.save_answer(
                run, {"by": reply.answered_by, "values": covered}, reply.edits
            )
            # Only an input or an earlier output also has a value in the workflow.
            # An edited text stays the answer of the step that wrote it.
            result["edited"] = {
                name: text for name, text in approved["answer"].items() if name in values
            }
        return result

    def make_request(self, given: dict, shown: dict) -> tuple[list[str], dict]:
        """The questions of the step, and the request of its gate. ``given`` is what the step
        read, and ``shown`` is the value of each name of ``ask``."""
        # A run that parked before a checkpoint kept the names has none, and shows the IDs.
        accounts = given.get("accounts", {})
        questions, blocks = get_asked(self.shown_entries, shown, self.records, accounts)
        editable_texts = [
            {
                "name": name,
                "label": field.get_label(),
                "type": field.type,
                "max_length": field.max_length or field.get_type(self.records).max_length,
                "value": shown[name],
            }
            for name, field in self.editable_fields.items()
            if not python_types.is_empty(shown[name])
        ]
        if not (questions or blocks or editable_texts):
            raise exceptions.NothingToAskError(self.step.name)
        fields = self.list_fields(shown)
        texts = {
            name: shown[name]
            for name, entry in self.shown_entries
            if entry.type == "text" and not entry.choices
        }
        request = {
            "presentation": "in_app",
            "label": given.get("message") or self.get_heading(fields, questions, texts),
            "step": self.step.name,
            "fields": fields,
            # The question of an approval reads Approve and Reject.
            "approves": self.step.approves,
            # Run.get_ask gives the last document of the run to an ask that names none.
            "artifact_id": None,
            "questions": [
                {"id": str(number), "prompt": question, "options": []}
                for number, question in enumerate(questions)
            ],
        }
        if blocks:
            request["context"] = blocks
        if editable_texts:
            request["editable_texts"] = editable_texts
        if self.step.approves:
            # Approve compares them with the row, as ``list_changed_fields`` says.
            request["covered_values"] = self.record.get_covered_values(self.approval_field, shown)
        if preview := self.make_preview(given, shown, accounts):
            request["preview"] = preview
        return questions, request

    def list_fields(self, shown: dict) -> list[dict]:
        """The label and the form of each value that the question shows. ``shown`` is empty for
        a question from before Druks kept them, and the values are then unknown."""
        fields = []
        naming_field = self.record.naming_field if self.record else None
        for name in self.step.ask:
            entry = self.workflow.find_asked(name, self.records, self.givers)
            if not entry:
                continue
            form = entry.get_asked_form(self.records)
            field = {"name": name, "label": entry.get_label(), "form": form}
            if naming_field and name == naming_field.name:
                field["title"] = True
            if name in {previewed.name for previewed in self.previewed_fields}:
                field["preview"] = True
            if name in shown and python_types.is_empty(shown[name]):
                field["missing"] = True
            elif form == "questions":
                if name in shown:
                    field["count"] = sum(bool(text) for text in shown[name])
                if entry.help:
                    field["help"] = entry.help
            elif form == "file" and name in shown:
                field["file"] = ui.FileSummary.model_validate(shown[name]).model_dump(by_alias=True)
            elif form == "rows" and entry.type in self.records:
                field["plural"] = self.records[entry.type].get_label_plural()
            fields.append(field)
        return fields

    def get_heading(self, fields: list[dict], prompts: list[str], texts: dict[str, str]) -> str:
        """What the question says for a step with no ``message``. ``fields`` is what
        ``list_fields`` gave, and ``texts`` holds the shown texts by their names."""
        if len(prompts) == 1:
            return prompts[0]
        short = [
            (field["label"], text)
            for field in fields
            if not field.get("title")
            and (text := texts.get(field["name"]))
            and len(text) <= 120
            and "\n" not in text
        ]
        if not prompts and len(short) == 1:
            [(label, text)] = short
            return text if text.endswith("?") else f"{label}: “{text}”"
        if prompts and all(prompt.endswith("?") for prompt in prompts):
            return f"Answer {len(prompts)} questions"
        name = self.step.get_label()
        if len(name.split()) >= 3 and name != self.workflow.get_label():
            return name
        if self.step.approves:
            return f"Approve this {self.record.get_label()}?"
        lists = [field["label"] for field in fields if field["form"] == "questions"]
        if prompts and lists:
            return f"Your note on each of the {spec.join_labels(lists)}"
        labels = [field["label"] for field in fields]
        if not labels:
            labels = [spec.make_label(name.split(".")[-1]) for name in self.step.ask]
        return f"Check the {spec.join_labels(labels)}"

    def make_preview(self, given: dict, shown: dict, accounts: dict) -> dict | None:
        """What the shell draws: each account of a field with ``preview``. A drawing shows the
        first field of each input that has a value. None when no such field has a value."""
        drawn_accounts = []
        drawn_values = {}
        for field in self.previewed_fields:
            picked = shown[field.name]
            if not python_types.is_empty(picked):
                fields = {}
                for part, names in field.preview.items():
                    candidates = {name: read_value(name, given, self.link_keys) for name in names}
                    filled = [name for name in names if not python_types.is_empty(candidates[name])]
                    if filled:
                        fields[part] = filled[0]
                        drawn_values[filled[0]] = candidates[filled[0]]
                account_names = accounts.get(field.type, {})
                drawn_accounts += [
                    {
                        "service": field.type,
                        "account": account_names.get(account) or "Account removed",
                        "fields": fields,
                    }
                    for account in field.list_items(picked)
                ]
        if not drawn_accounts:
            return
        # The drawings show these values, so the context beside them holds only the other
        # values of the question.
        details = [each for each in self.shown_entries if each[0] not in drawn_values]
        _, context = get_asked(details, shown, self.records, accounts)
        for field in self.columns:
            if field.name in drawn_values:
                field_type = field.get_type(self.records)
                drawn_values[field.name] = field_type.get_drawn_value(drawn_values[field.name])
        return to_jsonable_python(
            {"accounts": drawn_accounts, "values": drawn_values, "context": context},
            by_alias=True,
        )

    async def read(self, run: "ManifestWorkflow", values: dict) -> dict | None:
        """The checkpoint ``read``: what the step read, or None for a step that the run
        skips."""
        given = await self.read_given(run, values)
        if await self.get_skip_reason(given):
            return
        if self.step.message:
            given["message"] = await render_text(self.step.message, **given)
        # The types of the shown values, and of the fields of each table of rows among them.
        shown_types = set()
        for _, entry in self.shown_entries:
            record = self.records.get(entry.type)
            fields = record.stored_fields if record else entry.fields
            shown_types |= {entry.type, *(field.type for field in fields)}
        # The names of an install can change while the run waits for its answer, so the
        # checkpoint keeps the names that the question shows.
        services = registry.service_registry.list_granted_account_services()
        async with step_session():
            given["accounts"] = {
                slug: await services[slug].list_granted_accounts()
                for slug in sorted(shown_types & set(services))
            }
        return given

    async def write_approval(
        self, run: "ManifestWorkflow", approval: dict, edits: dict[str, str]
    ) -> dict:
        """The checkpoint ``write``: save ``approval``, the person and the values that they
        saw, and ``edits``, each text that the person changed in the question."""
        checked = self.edits_model.model_validate(edits)
        if not approval["by"]:
            raise FatalError(
                f"{self.describe(run)} has no approver. Answer the question as a signed-in user."
            )
        signed = approval | {"at": datetime.now(UTC).isoformat()}
        result = await self.write(
            run, [checked], fallbacks={}, approval={self.step.approves: signed}
        )
        if edits:
            result["by"] = approval["by"]
        return result


class UsedFile:
    """The Step file or the Workflow file that ``uses`` of a step names, as the step gives it
    its inputs. The file reads only its inputs: an input takes the value of the run with its
    name, or else the field of the record. No value, an empty text and an empty list are no
    value: the input then takes its ``default``, and an input that is required fails the
    run. So does a value that does not fit its input."""

    def __init__(self, file: spec.Step | spec.Workflow, workflow_step: spec.WorkflowStep) -> None:
        self.file = file
        input_types = {}
        for entry in file.inputs:
            # Each item of ``forEach`` is the value of this input.
            if entry.name in workflow_step.for_each:
                continue
            input_type = python_types.value_type(entry, {})
            if entry.is_required and not entry.has_default:
                input_types[entry.name] = (input_type, ...)
            else:
                input_types[entry.name] = (input_type | None, entry.default)
        self.input_names = list(input_types)
        self.inputs_model = python_types.create_model(
            f"{workflow_step.name}_inputs", input_types, schemas.ManifestInput
        )

    def fill_inputs(self, given: dict, link_names: Container[str], *, failure: str) -> dict:
        """What the file reads in place of ``given``, what its step read: no record, and the
        inputs of the file with the facts that Druks gives. An error starts with
        ``failure``."""
        inputs = {name: read_value(name, given, link_names) for name in self.input_names}
        try:
            checked = self.inputs_model.model_validate(
                # False and 0 are values.
                {name: value for name, value in inputs.items() if value not in (None, "", [])}
            )
        except pydantic.ValidationError as error:
            raise FatalError(
                f"{failure} did not get the inputs of the {self.file.kind} file "
                f"'{self.file.name}': {python_types.get_reasons(error)}. Give each of these "
                "inputs a value that fits, in a field of the record or in an earlier step."
            ) from error
        facts = {name: given["workflow"][name] for name in constants.FACTS}
        return {
            "record": None,
            "workflow": facts | checked.model_dump(mode="json"),
            "now": given["now"],
        }


class OutputStep(StepRunner):
    """A step that does its work with no question about it, and gives its outputs: its own,
    those of its instruction, and those of the file that it uses. Druks fills each output
    that has a ``value``, and the work of the step gives the others.

    A step with ``uses`` on a Step file runs as a step with the ``run`` or the ``prompt``,
    the ``access``, the ``secrets`` and the outputs of that file. ``holder`` is the part that
    holds them: the Step file, or else the step itself.

    A step with an ``actor`` acts as the user that the field of that name holds. It does
    nothing when the value is empty. Else the checkpoint ``actor`` finds the sign-in of that
    user to each service of ``access``, as ``find_user_sign_ins`` says, before each other
    checkpoint of the step. While the user has no sign-in that allows the app, the body
    waits on the gate ``ask``, which only that user answers, and then calls the checkpoint
    again. The box, or the client of a ``call``, gets the sign-ins that it found.

    After a request for changes, the run can skip a step that gave an answer before. The
    checkpoint ``left_out`` then empties what the step gave."""

    def __init__(
        self,
        workflow_step: spec.WorkflowStep,
        workflow: spec.AppWorkflow | spec.Workflow,
        *,
        instructions: dict[str, spec.Instruction],
        manifests: spec.ManifestSet,
        givers: list[spec.Entry],
        **declared,
    ) -> None:
        super().__init__(
            workflow_step,
            workflow,
            instructions=instructions,
            manifests=manifests,
            givers=givers,
            **declared,
        )
        used = manifests.find_used(workflow_step)
        self.used = UsedFile(used, workflow_step) if used else None
        self.step_file = manifests.steps.get(workflow_step.uses)
        self.holder = self.step_file or workflow_step
        # The check lets ``access`` name only a service whose sign-in one value holds, or
        # each service that people sign in to for a step with an ``actor``. GitHub is the
        # exception: the repository of the workflow gives the box its token.
        if self.step_file:
            # The sign-in of a Step file is in one of its own inputs.
            entries = self.step_file.inputs
        else:
            entries = self.columns or workflow.inputs
        asked = self.holder.list_access_services()
        # The service of each value that can hold the sign-in of the step.
        self.sign_ins = {entry.name: entry.type for entry in entries if entry.type in asked}
        self.github_access = "write" if f"{Github.slug}.write" in self.holder.access else "read"
        # The template of each ``value`` output, with the part that gives its type.
        self.templates = {}
        self.file_outputs = set()
        filled_types = {}
        printed_types = {}
        for output in manifests.list_step_outputs(workflow_step, instructions):
            declaration = output.find_declaration(givers)
            if declaration.holds_one("file"):
                self.file_outputs.add(output.name)
            if output.value:
                self.templates[output.name] = (output.value, declaration)
                filled_types[output.name] = self.type_output(output, declaration)
            else:
                printed_types[output.name] = self.type_output(output, declaration)
        self.filled_model = python_types.create_model(
            f"{workflow_step.name}_values", filled_types, ManifestOutput
        )
        # The outputs that the work of the step gives.
        self.printed_names = list(printed_types)
        self.printed_model = python_types.create_model(
            f"{workflow_step.name}_answer", printed_types, ManifestOutput
        )
        self.answer_model = python_types.create_model(
            f"{workflow_step.name}_answers", printed_types | filled_types, ManifestOutput
        )

    def type_output(self, output: spec.Output, declaration: spec.Entry) -> tuple:
        """The type and the default of ``output`` in the model of an answer. ``declaration`` is
        the part that gives its type."""
        python_type = python_types.value_type(
            declaration, self.records, is_answer=True, is_partial=True
        )
        if output.optional:
            return python_type | None, None
        return python_type, ...

    def list_checkpoints(self) -> dict[str, Callable]:
        checkpoints = super().list_checkpoints() | {"left_out": self.write_left_out}
        if self.step.actor:
            checkpoints["actor"] = self.read_actor
        return checkpoints

    async def do(self, run: "ManifestWorkflow", values: dict, fallbacks: dict) -> dict | None:
        """``StepStoppedError`` when the user of ``actor`` stops the run."""
        acting = None
        if self.step.actor:
            acting = await self.wait_for_sign_ins(run, values)
        result = None
        if acting or not self.step.actor:
            result = await self.work(run, values, fallbacks, acting)
        if not result and fallbacks:
            emptied = await self.get_checkpoint(run, "left_out")(fallbacks)
            await self.finish_write(run, emptied)
        return result

    async def work(
        self, run: "ManifestWorkflow", values: dict, fallbacks: dict, acting: dict | None
    ) -> dict | None:
        """Call the checkpoints of the work of the step in the body, and give what ``write``
        answers, or None for a skipped step. ``acting`` is what the checkpoint ``actor``
        found."""
        raise NotImplementedError

    async def try_sample(self, run: "ManifestWorkflow", sample: dict) -> dict:
        given = run.read_sample(sample, self.step.name)
        if reason := await self.get_skip_reason(given):
            return {"skipped": reason}
        shaped = await self.shape(run, given)
        if self.holder.run and (repository := run.find_repository()):
            root, name = repository
            run.work_at(await PinnedWorkspace.read_pin(given[root].get(name)))
        return await self.try_answer(run, shaped)

    async def try_answer(self, run: "ManifestWorkflow", given: dict) -> dict:
        """What ``try_sample`` gives for the step, which read ``given`` and is not skipped."""
        raise NotImplementedError

    async def wait_for_sign_ins(self, run: "ManifestWorkflow", values: dict) -> dict | None:
        """The sign-ins of the user of ``actor``, after that user has one to each service. None
        for a step that the run skips."""
        while True:
            acting = await self.get_checkpoint(run, "actor")(values)
            if not acting or "sign_ins" in acting:
                return acting
            reply = await AskReply.wait(
                input_request={
                    "presentation": "in_app",
                    "label": self.step.get_label(),
                    # Run.get_ask gives the last document of the run to an ask that
                    # names none.
                    "artifact_id": None,
                    "context": [
                        ui.Markdown(acting["notice"]),
                        ui.Link(
                            "Open your sign-ins in Settings",
                            url=constants.SIGN_INS_URL.format(slug=acting["service"]),
                        ),
                    ],
                    "approver": acting["username"],
                    # ``continue_waiting_runs`` finds the run by the service.
                    "sign_in": acting["service"],
                }
            )
            if reply.action == "stop":
                raise exceptions.StepStoppedError(reply.answered_by)

    async def read_actor(self, run: "ManifestWorkflow", values: dict) -> dict | None:
        """The checkpoint ``actor``."""
        given = await self.read_given(run, values)
        if not await self.get_skip_reason(given):
            async with step_session() as session:
                username = read_value(self.step.actor, given, self.link_keys)
                return await self.find_user_sign_ins(session, run, username=username)

    async def find_user_sign_ins(
        self, session: AsyncSession, run: "ManifestWorkflow", *, username: str
    ) -> dict:
        """The sign-ins that the step acts with as the user ``username`` in ``run``: for each
        service of its ``access``, the one sign-in of that user on which the user allows the
        app of the run. Druks takes no other sign-in. Give the username as the account
        spells it, and the id of each sign-in by the slug of its service as ``sign_ins``.

        When the user allows the app on no sign-in to a service, give that service as
        ``service`` and what the user must do as ``notice``, in place of ``sign_ins``.

        ``FatalError`` when no user has the username, when the user cannot use the app, when
        the user allows the app on more than one sign-in to a service, and when the user
        revoked the sign-in that allows the app after the run started."""
        failure = f"{self.describe(run)} did not run"
        app = registry.get_app(run.app)
        try:
            account = await UserType.get_user(session, app, self.step.actor, username)
        except exceptions.RowRefusedError as error:
            raise FatalError(f"{failure}: {error}") from error
        sign_ins = {}
        owned = await VaultSecret.list_owned_by(session, account.id)
        started_at = (await session.get(Run, run.workflow_id)).created_at
        for slug in sorted(self.step.list_access_services()):
            service = run.get_service(slug).service
            if not await service.has_sign_in(session):
                reason = NO_SIGN_IN_CLIENT.format(title=service.title)
                raise FatalError(f"{failure}: {reason}")
            connections = [
                Connection(service, row) for row in owned if row.audience == Audience.service(slug)
            ]
            # A revoked sign-in keeps its list of apps.
            allowed = [connection for connection in connections if app.name in connection.row.apps]
            live = [connection for connection in allowed if connection.row.is_live]
            if len(live) > 1:
                logins = " and ".join(sorted(str(connection) for connection in live))
                raise FatalError(
                    f"{failure}. {account.username} allows the app '{app.name}' on more than one "
                    f"sign-in to {service.title}: {logins}. Allow the app on one of them in "
                    "Settings, then start the workflow again."
                )
            # A sign-in that was revoked before the run started is no sign-in, and the run
            # waits for a new one.
            if any(connection.row.revoked_at > started_at for connection in allowed if not live):
                raise FatalError(
                    f"{failure}. The sign-in to {slug} of {account.username} is revoked. Connect "
                    "it again in Settings, then start the workflow again."
                )
            if not live:
                if any(connection.row.is_live for connection in connections):
                    fix = (
                        f"none of your sign-ins to {service.title} allows the app '{app.name}'. "
                        "Allow the app on one of them in Settings."
                    )
                else:
                    fix = (
                        f"you have no sign-in to {service.title}. Connect one in Settings, and "
                        f"allow the app '{app.name}' on it."
                    )
                return {
                    "username": account.username,
                    "service": slug,
                    "notice": (
                        f"{self.describe(run)} acts as you, and {fix} The workflow goes on when "
                        "you allow the app."
                    ),
                }
            sign_ins[slug] = live[0].id
        return {"username": account.username, "sign_ins": sign_ins}

    async def get_skip_reason(self, given: dict) -> str | None:
        if reason := await super().get_skip_reason(given):
            return reason
        # A step acts as nobody when its ``actor`` names no user.
        if self.step.actor and not read_value(self.step.actor, given, self.link_keys):
            return "'actor' names no user"

    async def read(
        self,
        run: "ManifestWorkflow",
        values: dict,
        acting: dict | None = None,
        *,
        is_first_try: bool = True,
    ) -> dict | None:
        """What the step reads, as ``shape`` gives it, or None for a step that the run skips.
        Only the first try of ``repeat`` can skip the step."""
        given = await self.read_given(run, values)
        if not (is_first_try and await self.get_skip_reason(given)):
            return await self.shape(run, given, acting)

    async def shape(self, run: "ManifestWorkflow", given: dict, acting: dict | None = None) -> dict:
        """``given``, the row and the values of the run, as the work of the step reads them: a
        file that ``uses`` names reads only its inputs. ``FatalError`` when the step cannot
        act with a sign-in."""
        if self.used:
            given = self.used.fill_inputs(given, self.link_keys, failure=self.describe(run))
        if held := self.get_held(given, acting):
            await self.check_sign_ins(run, held, acting)
        return given

    def get_held(self, given: dict, acting: dict | None) -> dict[str, str]:
        """The id of the sign-in that the step acts with at each service, by its slug: those
        of the user of ``actor``, or else those that the row or the inputs of ``given``
        hold."""
        if self.step.actor:
            return acting["sign_ins"].copy()
        # A Step file and a workflow on a sign-in read no record, and their input holds
        # the sign-in.
        values = given["record"] or given["workflow"]
        return {slug: values[name] for name, slug in self.sign_ins.items()}

    async def check_sign_ins(
        self, run: "ManifestWorkflow", held: dict[str, str], acting: dict | None
    ) -> None:
        """``FatalError`` when the step cannot act with a sign-in of ``held``. A sign-in can
        change while a run waits, so each checkpoint reads it again before it uses it."""
        actor = self.step.actor
        owner = acting["username"] if actor else "this row"
        async with step_session() as session:
            for slug, sign_in in held.items():
                handle = run.get_service(slug)
                if not await handle.service.has_sign_in(session):
                    reason = NO_SIGN_IN_CLIENT.format(title=handle.service.title)
                    raise FatalError(f"{self.describe(run)} did not run: {reason}")
                connection = await handle.get(sign_in)
                failure = f"{self.describe(run)} did not run. The sign-in to {slug} of {owner}"
                if not connection:
                    raise FatalError(
                        f"{failure} is revoked. Connect it again in Settings, then start "
                        "the workflow again."
                    )
                if actor and run.app not in connection.row.apps:
                    raise FatalError(
                        f"{failure} allows the app '{run.app}' no more. Allow the app "
                        "on it in Settings, then start the workflow again."
                    )
                if not actor and connection.account_id != run.account_id:
                    raise FatalError(
                        f"{failure} belongs to another person. Only the person who "
                        "signed in runs a workflow with their sign-in."
                    )
                client = handle.service.Authentication.get_client()
                missing = sorted(
                    entry
                    for entry in self.holder.access
                    if entry.startswith(f"{slug}.")
                    and not set(client.get_scopes([entry])) <= set(connection.scopes or [])
                )
                if missing:
                    raise FatalError(
                        f"{failure} does not grant {', '.join(missing)}. Connect "
                        "it again in Settings, then start the workflow again."
                    )

    async def get_secrets(
        self, run: "ManifestWorkflow", given: dict, acting: dict | None
    ) -> tuple[ServiceField | SandboxSecret, ...]:
        """What the box of the step gets, as ``get_box_secrets`` gives it, and the GitHub
        token of the step. A workflow in a repository tells its workspace the level and
        the sign-in of the step, and the workspace gives the token. A workflow with no
        repository gets the token of the sign-in here."""
        held = self.get_held(given, acting)
        sign_in = held.pop(Github.slug, None)
        secrets = await get_box_secrets(self.holder, held)
        if run.workspace_class is PinnedWorkspace:
            run.github_access = self.github_access
            run.github_sign_in = sign_in
        elif sign_in:
            secrets += (await self.get_github_secret(run, sign_in),)
        return secrets

    async def get_github_secret(self, run: "ManifestWorkflow", sign_in_id: str) -> SandboxSecret:
        try:
            return await Github.get_sandbox_secret(access=self.github_access, sign_in_id=sign_in_id)
        except GitHubOwnerUnknownError as error:
            raise FatalError(str(error)) from error

    async def fill(self, run: "ManifestWorkflow", given: dict) -> list[pydantic.BaseModel]:
        """The answer with each ``value`` output, filled from ``given``, or no answer when the
        step has no such output. In a list of maps, each map is one row, and the step fills
        each template with the type of its field. An empty value fills nothing, as an output
        or a field that a script leaves out."""
        failure = self.describe(run)
        filled = {}
        for name, (template, declaration) in self.templates.items():
            try:
                if type(template) is list:
                    fields = {
                        field.name: field for field in self.records[declaration.type].stored_fields
                    }
                    value = [await fill_row(row, fields, given) for row in template]
                else:
                    value = await get_template_from_text(
                        template, is_typed=declaration.takes_typed_value
                    ).render_async(**given)
            except TEMPLATE_ERRORS as error:
                raise FatalError(
                    f"{failure} did not fill its output '{name}': {error}. Correct the "
                    "'value' of the output."
                ) from error
            if has_value(value):
                filled[name] = value
        try:
            return [self.filled_model.model_validate(filled)] if self.templates else []
        except pydantic.ValidationError as error:
            raise FatalError(
                f"{failure} filled a value that does not fit its output: "
                f"{python_types.get_reasons(error)}. Correct the 'value' of the output, or "
                "its type."
            ) from error

    async def write_left_out(self, run: "ManifestWorkflow", fallbacks: dict) -> dict:
        """The checkpoint ``left_out``: empty what the step gave before a request for
        changes."""
        return await self.write(run, [], fallbacks=fallbacks)


class AnswerStep(OutputStep):
    """A step whose work is one checkpoint, ``step.<name>``, in which ``answer`` gives the
    outputs. This class is a step with only ``value`` outputs. The checkpoint ``write``
    takes the answers and saves them, so a write that runs again saves the answers that the
    work gave, and does no work. ``step.<name>`` gives the record that it read with its
    answers, so such a write compares with the same record.

    With ``repeat``, each try has its own checkpoints, and the body waits between tries
    with no box. The write reads ``until`` after it saves the answer, with the ``now`` of
    the write. A check with a sample reads ``until`` after one try and does not wait."""

    def list_checkpoints(self) -> dict[str, Callable]:
        return super().list_checkpoints() | {"": self.run_once, "write": self.write_answers}

    async def work(
        self, run: "ManifestWorkflow", values: dict, fallbacks: dict, acting: dict | None
    ) -> dict | None:
        repeat = self.step.repeat
        tries = repeat.times if repeat else 1
        answer = {}

        for attempt in range(1, tries + 1):
            ran = await self.get_checkpoint(run)(values, acting, is_first_try=attempt == 1)

            if not ran:
                return
            result = await self.save_answer(run, ran, values, fallbacks)
            answer |= result["answer"]

            if not repeat or result["is_ready"]:
                return result | {"answer": answer}
            if attempt == tries:
                raise FatalError(
                    f"The step '{self.step.name}' did not meet its condition after "
                    f"{attempt} tries. Check '{repeat.until}'."
                )
            values = values | fallbacks | result["answer"]
            # The first try replaced the earlier answer.
            fallbacks = {}
            await run.sleep(
                repeat.every, label=f"Waiting for try {attempt + 1} of {self.step.name}"
            )

    async def run_once(
        self, run: "ManifestWorkflow", values: dict, acting: dict | None, *, is_first_try: bool
    ) -> dict | None:
        """The checkpoint ``step.<name>``: one try of the work, or None for a step that the run
        skips."""
        given = await self.read(run, values, acting, is_first_try=is_first_try)
        if given:
            return await self.do_work(run, given, acting)

    async def do_work(self, run: "ManifestWorkflow", given: dict, acting: dict | None) -> dict:
        """What the checkpoint ``step.<name>`` gives to ``write``."""
        answers = await self.answer(run, given, acting)
        return {
            "record": given["record"],
            "answers": [checked.model_dump(mode="json", exclude_unset=True) for checked in answers],
        }

    async def answer(
        self, run: "ManifestWorkflow", given: dict, acting: dict | None = None
    ) -> list[pydantic.BaseModel]:
        """The outputs of the step: one answer with the ``value`` outputs, and then one with
        the others, each one only when the step has such outputs."""
        return await self.fill(run, given)

    async def write_answers(
        self, run: "ManifestWorkflow", ran: dict, values: dict, fallbacks: dict
    ) -> dict:
        """The checkpoint ``write``: save ``ran``, what ``step.<name>`` gave."""
        # The models of what ``answer`` gives, in its order.
        models = [
            *([self.filled_model] if self.templates else []),
            *([self.printed_model] if self.printed_names else []),
        ]
        checked_answers = [
            model.model_validate(dumped)
            for model, dumped in zip(models, ran["answers"], strict=True)
        ]
        result = await self.write(run, checked_answers, fallbacks=fallbacks, original=ran["record"])

        if repeat := self.step.repeat:
            given = await self.read_given(run, values | fallbacks | result["answer"])
            result["is_ready"] = await self.is_true("until", repeat.until, given)
        return result

    async def try_answer(self, run: "ManifestWorkflow", given: dict) -> dict:
        answers = {}
        for checked in await self.answer(run, given):
            answers |= checked.model_dump(mode="json", exclude_unset=True)
        if repeat := self.step.repeat:
            given["workflow"] |= answers
            if self.record:
                column_names = {field.name for field in self.columns}
                fields = {name: value for name, value in answers.items() if name in column_names}
                given["record"] = given["record"] | fields
            await self.is_true("until", repeat.until, given)
        return {"answer": answers}


class ScriptStep(AnswerStep):
    """A step with ``run``, or with ``uses`` on a Step file with a ``run``. After the ``value``
    outputs, it runs the script in a box of its own. The box gets the file of each
    ``file`` field that ``needs`` names, also through one link, and the field gives its
    ``path`` there. The script reads what the step read as JSON on stdin, and prints one
    JSON object with the outputs that have no ``value``. A ``file`` output that gives a path
    in the box is a new file, which Druks stores before it releases the box."""

    async def answer(
        self, run: "ManifestWorkflow", given: dict, acting: dict | None = None
    ) -> list[pydantic.BaseModel]:
        checked_answers = await super().answer(run, given, acting)
        failure = self.describe(run)
        command = [constants.COMMANDS[self.holder.shell or "bash"], "-c", self.holder.run]
        secrets = await self.get_secrets(run, given, acting)
        async with run._open_box(secrets, phase=self.step.get_label()) as workspace:
            staged = await self.stage(given, workspace)
            completed = await workspace.exec(
                command, timeout=EXEC_TIMEOUT_SECONDS, stdin=to_json(staged).decode()
            )
            stderr = completed.stderr[-constants.STDERR_END :]
            stderr_end = f" The end of its stderr:\n{stderr}" if stderr else ""
            if completed.returncode:
                raise FatalError(
                    f"{failure} exited with the code {completed.returncode}.{stderr_end}"
                )
            if self.printed_names:
                new_files = []
                try:
                    printed = self.printed_model.model_validate_json(
                        completed.stdout, context={"workspace_files": new_files}
                    )
                except pydantic.ValidationError as error:
                    raise FatalError(
                        f"{failure} printed an answer that does not fit its outputs: "
                        f"{python_types.get_reasons(error)}. Print one JSON object with the "
                        "outputs of the step, and write each other line to "
                        f"stderr.{stderr_end}"
                    ) from error
                if new_files:
                    # A script names a file from the directory that it ran in.
                    for file in new_files:
                        file.path = posixpath.join(workspace.working_directory, file.path)
                    # The files are on the box, so Druks stores them before it goes.
                    try:
                        async with step_session() as session:
                            await workspace.host.save_files(session, new_files, app=run.app)
                    except SandboxDownloadError as error:
                        raise FatalError(
                            f"{failure} printed a file that Druks cannot store: {error}. "
                            "Print the path of a file that the script wrote in its box."
                            f"{stderr_end}"
                        ) from error
                checked_answers.append(printed)
        return checked_answers

    async def stage(self, given: dict, workspace: Workspace) -> dict:
        """What the script reads on stdin: the record and the values of ``given``, with the
        ``path`` of each file that ``needs`` names, which this puts in the box."""
        staged = copy.deepcopy({"record": given["record"], "workflow": given["workflow"]})
        # The files of one script are in a folder of their own.
        folder = uuid7_str()
        for need in self.step.needs:
            path = need.split(".")
            field = self.record and self.record.find_field(path, self.records)
            if not field or not field.holds_one("file"):
                continue
            value = staged["record"]
            for part in path:
                # A Step file reads no record, and a link can name no row.
                value = (value or {}).get(part)
            if value:
                value["path"] = await File(id=value["id"], name=value["name"]).upload(
                    workspace.host, folder
                )
        return staged


class CallStep(AnswerStep):
    """A step with ``call``. After the ``value`` outputs, it fills each argument of ``with``
    and checks its type. It then calls the method of the client of the service, with no
    box. The client acts with the sign-in that the step gets for its ``access``, or with the
    card when the step has no ``access``. A file argument gives the client the stored file.

    For an object, each output takes the key that ``from`` names or its own name. A dot in
    ``from`` can select a key inside an object. When the client gives a file, Druks stores
    it in the same checkpoint and each file output takes its id. A call with no answer
    writes nothing.

    If the service refuses the call, the run fails with its reason. Each other error fails
    the run and says that the service may have done the call. With ``once``, Druks records
    the title of the service in a DBOS event before the call. Only a step with no saved
    answer reads the event. A retry starts at the failed step, so DBOS copies no event from
    that step to the new run."""

    async def run_once(
        self, run: "ManifestWorkflow", values: dict, acting: dict | None, *, is_first_try: bool
    ) -> dict | None:
        if self.step.once:
            title = await engine.get_event(run.workflow_id, self.name_checkpoint("started"))

            if title:
                raise self.get_unanswered_error(run, title)
        return await super().run_once(run, values, acting, is_first_try=is_first_try)

    async def answer(
        self, run: "ManifestWorkflow", given: dict, acting: dict | None = None
    ) -> list[pydantic.BaseModel]:
        checked_answers = await super().answer(run, given, acting)
        failure = self.describe(run)
        slug, _, method = self.step.call.partition(".")
        service = registry.service_registry.get(slug)
        if not service:
            raise FatalError(f"{failure} did not run: {service_errors.ServiceDisabledError(slug)}")
        client_type = inspect.signature(service.get_client, eval_str=True).return_annotation
        signature = inspect.signature(getattr(client_type, method), eval_str=True)
        arguments, file_ids = await self.fill_arguments(given, signature, failure=failure)
        try:
            async with step_session() as session:
                for name, file_id in file_ids.items():
                    arguments[name] = await FileType.get_file(
                        session, registry.get_app(run.app), name, file_id
                    )
                if self.step.access:
                    # ``shape`` checked the sign-in in this checkpoint.
                    connection = await Connection.get_or_none(self.get_held(given, acting)[slug])
                    client = await service.get_client(connection)
                else:
                    client = await service.get_client()
        except exceptions.RowRefusedError as error:
            raise FatalError(f"{failure} did not run. {error}") from error
        except (
            service_errors.ServiceNotConnectedError,
            service_errors.OauthRefreshError,
        ) as error:
            raise FatalError(f"{failure} did not run: {error}") from error
        called = f"{failure} called {self.step.call}"

        if self.step.once and engine.get_workflow_id():
            await engine.set_event(self.name_checkpoint("started"), service.title)
        try:
            service_answer = await getattr(client, method)(**arguments)
            if self.file_outputs and service_answer:
                file = service_answer

                async with step_session() as session:
                    if file.id:
                        file = await FileType.get_file(
                            session, registry.get_app(run.app), method, file.id
                        )
                    else:
                        file.name = posixpath.basename(file.name)
                        await file.save(app=run.app)
                service_answer = dict.fromkeys(self.file_outputs, file)
        except (FileError, service_errors.OauthRefreshError) as error:
            raise FatalError(f"{called}. {error}") from error
        except client.error as error:
            raise FatalError(f"{called}, and {service.title} refused it: {error}") from error
        except Exception as error:
            raise self.get_unanswered_error(run, service.title, error) from error
        if signature.return_annotation in (None, NoneType):
            return checked_answers
        if not service_answer:
            given_arguments = to_json(arguments, fallback=str).decode()
            raise FatalError(
                f"{called} with {given_arguments}, and {service.title} "
                "has nothing for it, for example because a person deleted it."
            )
        if self.printed_names:
            try:
                checked_answers.append(
                    self.printed_model.model_validate(self.pick_outputs(service_answer))
                )
            except pydantic.ValidationError as error:
                raise FatalError(
                    f"{called}, and its answer does not fit the outputs of the step: "
                    f"{python_types.get_reasons(error)}. Check the key and type of each output. "
                    "If the answer can omit a key, set 'optional' to true for that output."
                ) from error
        return checked_answers

    async def fill_arguments(
        self, given: dict, signature: inspect.Signature, *, failure: str
    ) -> tuple[dict, dict[str, str]]:
        """Each argument of ``with``, filled from ``given`` and checked against ``signature``,
        the one of the call, and the id of each file among them. An error starts with
        ``failure``."""
        arguments = {}
        file_ids = {}

        for name, value in self.step.arguments.items():
            annotation = signature.parameters[name].annotation
            try:
                filled = await fill_argument(value, given, annotation=annotation)
            except TEMPLATE_ERRORS as error:
                raise FatalError(
                    f"{failure} did not fill its 'with': {error}. Correct 'with'."
                ) from error
            arguments[name] = filled
            if annotation is inspect.Parameter.empty:
                continue
            is_file = annotation in (File, File | None)
            expected = annotation

            if is_file:
                expected = StoredFile if annotation is File else StoredFile | None
            try:
                checked = pydantic.TypeAdapter(expected).validate_python(filled, strict=True)
            except pydantic.ValidationError as error:
                raise FatalError(
                    f"{failure} gave {filled!r} for '{name}'. {self.step.call} takes "
                    f"{inspect.formatannotation(annotation)} for this argument. Correct 'with'."
                ) from error
            if is_file and checked:
                file_ids[name] = checked.id
        return arguments, file_ids

    def pick_outputs(self, service_answer: dict) -> dict:
        """The value of each output that ``service_answer`` holds, by the name of the output."""
        values = {}
        for output in self.step.outputs:
            if output.value:
                continue
            source = output.source or output.name
            if source in service_answer:
                values[output.name] = service_answer[source]
            elif "." in source:
                parent, _, key = source.partition(".")
                nested = service_answer.get(parent)

                # The answer of a service is data of the service.
                # ast-grep-ignore: rule-3
                if isinstance(nested, dict) and key in nested:
                    values[output.name] = nested[key]
        return values

    def get_unanswered_error(
        self, run: "ManifestWorkflow", title: str, error: Exception | None = None
    ) -> FatalError:
        # A transport error can include the credential in a header.
        cause = f": {type(error).__name__}" if error else ""
        return FatalError(
            f"{self.describe(run)} called {self.step.call}, and Druks got no answer of {title} "
            f"that it could read{cause}. {title} may have done what the step asked. Look in "
            f"{title} before you start the workflow again, because it repeats the call."
        )


class FailStep(AnswerStep):
    """A step with ``fail``, which ends the run with the text of its template as the reason."""

    async def answer(
        self, run: "ManifestWorkflow", given: dict, acting: dict | None = None
    ) -> list[pydantic.BaseModel]:
        template = get_template_from_text(self.step.fail)
        try:
            reason = await template.render_async(**given)
        except TEMPLATE_ERRORS as error:
            raise FatalError(
                f"{self.describe(run)} cannot fill 'fail': {error}. Correct the template."
            ) from error
        raise FatalError(reason)


class RemoveStep(AnswerStep):
    """A step with ``remove``. ``step.<name>`` reads ``where`` once for each row in the list and
    keeps the keys of the rows that match, and ``write`` removes those rows by key. A check
    gives the matching rows of the sample as ``removed`` and removes no row."""

    def __init__(
        self,
        workflow_step: spec.WorkflowStep,
        workflow: spec.AppWorkflow | spec.Workflow,
        **declared,
    ) -> None:
        super().__init__(workflow_step, workflow, **declared)
        self.listed = self.records[self.lists[workflow_step.remove].type]
        self.key_name = self.listed.key_field.name

    async def do_work(self, run: "ManifestWorkflow", given: dict, acting: dict | None) -> dict:
        rows = await self.list_matching_rows(given)
        return {"keys": [row[self.key_name] for row in rows]}

    async def list_matching_rows(self, given: dict) -> list[dict]:
        where = self.step.where
        # A sample can leave the list out.
        rows = given["record"].get(self.step.remove) or []
        return [row for row in rows if await self.is_true("where", where, given | {"row": row})]

    async def write_answers(
        self, run: "ManifestWorkflow", ran: dict, values: dict, fallbacks: dict
    ) -> dict:
        model = type(run).subject.get_model(self.listed.name)
        table = model.__table__
        owner_link = table.c[self.record.link_column]
        written = []
        starts = []

        async with step_session() as session:
            row = await run.subject
            query = select(model).where(
                owner_link == row.id, table.c[self.key_name].in_(ran["keys"])
            )

            if rows := (await session.scalars(query)).all():
                count = await model.remove_rows(session, rows)
                written = [f"{self.step.remove} ({count} removed)"]
                changed = Changes()
                changed.add(self.record, row.id, [self.step.remove])
                starts = await run.list_change_starts(session, changed)
        return {"answer": {}, "written": written, "starts": starts}

    async def try_answer(self, run: "ManifestWorkflow", given: dict) -> dict:
        return {"answer": {"removed": await self.list_matching_rows(given)}}


class AgentStep(OutputStep):
    """A step that an agent answers: one with ``instruction``, the instruction of the file that
    it names, or with ``uses`` on a Step file with a ``prompt``. The checkpoint ``read``
    gives what the step read, for the prompt. The body then calls the instruction, because a
    call inside a ``@step`` does not wait for quota. The checkpoint ``write`` takes what the
    step read and the answer of the agent. Druks fills each ``value`` output after the
    answer, so its template reads the answer as ``workflow.<name>``."""

    def list_checkpoints(self) -> dict[str, Callable]:
        return super().list_checkpoints() | {
            "read": self.read,
            "write": self.write_agent_answer,
            "github": super().get_github_secret,
        }

    async def work(
        self, run: "ManifestWorkflow", values: dict, fallbacks: dict, acting: dict | None
    ) -> dict | None:
        given = await self.get_checkpoint(run, "read")(values, acting)
        if given:
            agent_answer = await self.get_instruction(run)(
                agent_id=run.agent_id,
                step=self.step.name,
                secrets=await self.get_secrets(run, given, acting),
                agent_services=self.step.services,
                **given,
            )
            return await self.save_answer(run, given, agent_answer, fallbacks)

    def get_instruction(self, run: "ManifestWorkflow") -> druks.workflows.Instruction:
        # The instruction of a Step file has the name of the file.
        if self.step_file:
            return run.instructions[self.step_file.name]
        return run.instructions[f"{run.get_file_name()}.{self.step.instruction}"]

    async def get_github_secret(self, run: "ManifestWorkflow", sign_in_id: str) -> SandboxSecret:
        # GitHub can name the owner of the token. The body calls the agent, so a checkpoint
        # keeps the answer, and a replay of a step that finished asks GitHub nothing.
        return await self.get_checkpoint(run, "github")(sign_in_id)

    async def write_agent_answer(
        self, run: "ManifestWorkflow", given: dict, agent_answer: dict, fallbacks: dict
    ) -> dict:
        """The checkpoint ``write``: save ``agent_answer``. An output that the agent answers
        with a null is an output that the step leaves out, but a null empties a ``file``
        field."""
        # The contract of an agent has no default, so the agent answers an optional
        # output that it leaves out with a null. False, 0 and an empty list are answers.
        # A null of a file empties the field.
        answered = {
            name: value
            for name, value in agent_answer.items()
            # ast-grep-ignore: rule-2
            if value is not None or (name in self.file_outputs and name not in fallbacks)
        }
        # The template of a ``value`` output reads the new answer in place of the earlier one.
        replaced = {name: value for name, value in fallbacks.items() if name in agent_answer}
        given = {**given, "workflow": given["workflow"] | replaced | answered}
        checked = [self.printed_model.model_validate(answered), *await self.fill(run, given)]
        return await self.write(run, checked, fallbacks=fallbacks, original=given["record"])

    async def try_answer(self, run: "ManifestWorkflow", given: dict) -> dict:
        instruction = self.get_instruction(run)
        context = await run.get_prompt_context(**given)
        template = await instruction.get_prompt_template(context)
        return {
            "prompt": await template.render_async(**context, workspace=NoBox()),
            "outputs": instruction.contract.model_json_schema(),
        }


class CalledStep(OutputStep):
    """A step with ``uses`` on a Workflow file. The body starts the workflow of the file, as a
    run of its own for the account of the caller, and waits for it. The checkpoint ``read``
    gives the start in a list, as ``Start.as_dict`` gives it, after ``Start.check``. The
    checkpoint ``write`` takes the outputs that the run of the file returned. The step fails
    the run when the workflow of the file does not start, fails or is stopped. It reads no
    record, so Druks writes each of its answers."""

    def list_checkpoints(self) -> dict[str, Callable]:
        return super().list_checkpoints() | {
            "read": self.read_starts,
            "write": self.write_called_outputs,
        }

    async def work(
        self, run: "ManifestWorkflow", values: dict, fallbacks: dict, acting: dict | None
    ) -> dict | None:
        listed = await self.get_checkpoint(run, "read")(values)
        # An empty list gives an empty list for each output. A skipped step gives nothing.
        # ast-grep-ignore: rule-2
        if listed is None:
            return
        called_outputs = await self.run_listed(run, listed)
        return await self.save_answer(run, called_outputs, fallbacks)

    async def read_starts(self, run: "ManifestWorkflow", values: dict) -> list[dict] | None:
        """The checkpoint ``read``."""
        given = await self.read_given(run, values)
        if not await self.get_skip_reason(given):
            return await self.list_starts(run, given)

    async def list_starts(self, run: "ManifestWorkflow", given: dict) -> list[dict]:
        inputs = await self.get_called_inputs(run, given)
        return await self.check_starts([await self.make_start(run, inputs)])

    async def get_called_inputs(self, run: "ManifestWorkflow", given: dict) -> dict:
        """The inputs that the step gives to the workflow of the file."""
        shaped = await self.shape(run, given)
        return {name: shaped["workflow"][name] for name in self.used.input_names}

    async def make_start(self, run: "ManifestWorkflow", inputs: dict) -> Start:
        definitions = await starts.get_definitions(run._release_id)
        with registry.pin(definitions):
            return Start(definitions.get_workflow(self.used.file.name), inputs=inputs)

    async def check_starts(self, starts: list[Start]) -> list[dict]:
        """Each of ``starts`` after ``Start.check``, for a checkpoint to keep."""
        async with step_session() as session:
            for start in starts:
                await start.check(session)
        return [start.as_dict() for start in starts]

    async def run_listed(self, run: "ManifestWorkflow", listed: list[dict]) -> dict:
        """Start each of ``listed`` in the body, wait for it, and give the outputs of the file,
        by name."""
        [start] = await Start.run_listed(listed, is_called=True)
        return await self.get_called_result(run, start)

    async def get_called_result(self, run: "ManifestWorkflow", start: Start) -> dict:
        """What the run of ``start`` returned, after it ended."""
        failure = self.describe(run)
        called_run = f"the workflow '{self.used.file.name}'"
        if start.is_refused:
            raise FatalError(f"{failure} did not start {called_run}: {start.reason}")
        called = await engine.retrieve_workflow(start.run_id, existing_workflow=False)
        try:
            return await called.get_result()
        except dbos_error.DBOSUnexpectedStepError:
            raise
        except dbos_error.DBOSAwaitedWorkflowCancelledError as error:
            raise FatalError(
                f"{failure} did not finish, because {called_run} was stopped before it "
                "finished. Retry this workflow to start that workflow again."
            ) from error
        except Exception as error:
            # The wait raises the error of the called run, of any class.
            raise FatalError(
                f"{failure} did not finish, because {called_run} failed: {error}"
            ) from error

    async def write_called_outputs(
        self, run: "ManifestWorkflow", called_outputs: dict, fallbacks: dict
    ) -> dict:
        """The checkpoint ``write``."""
        try:
            checked = self.printed_model.model_validate(called_outputs)
        except pydantic.ValidationError as error:
            # A run returns only the outputs that its steps gave.
            raise FatalError(
                f"{self.describe(run)} did not get the outputs of the Workflow file "
                f"'{self.used.file.name}': {python_types.get_reasons(error)}. Make each of "
                "these outputs optional in the Workflow file, or give it a value in a step that "
                "neither 'needs' nor 'when' skips."
            ) from error
        return await self.write(run, [checked], fallbacks=fallbacks)

    async def try_answer(self, run: "ManifestWorkflow", given: dict) -> dict:
        raise exceptions.StepCheckError(
            f"The step '{self.step.name}' calls the Workflow file '{self.used.file.name}', "
            "and a check starts no workflow. Name a step of that file."
        )


class ForEachStep(CalledStep):
    """A step with ``forEach``. The checkpoint ``read`` gives one start for each item of the
    list, with the item as the input that ``forEach`` names. The checkpoint ``for_each``
    checks the starts of one pass, and the body starts them all before it waits for the
    first. The checkpoint ``write`` takes one list for each output of the file, in the order
    of the items. An output with ``many`` gives a list in each called run, and the step
    joins these lists.

    The step fails the run after each called run has ended, when one of them did not start,
    failed or was stopped. A retry starts only those again, as ``Run.retry`` says."""

    def __init__(
        self,
        workflow_step: spec.WorkflowStep,
        workflow: spec.AppWorkflow | spec.Workflow,
        *,
        manifests: spec.ManifestSet,
        **declared,
    ) -> None:
        called = manifests.workflows[workflow_step.uses]
        # The file gives the type of each output of one called workflow. The workflow of the
        # step gives the type of the list.
        declared["givers"] = manifests.list_typed_outputs(called)
        # The outputs with ``many``, each with whether it is optional.
        self.joined_outputs = {}
        super().__init__(workflow_step, workflow, manifests=manifests, **declared)
        [(self.item_name, self.expression)] = workflow_step.for_each.items()

    def type_output(self, output: spec.Output, declaration: spec.Entry) -> tuple:
        if declaration.many:
            self.joined_outputs[output.name] = output.optional
            # 'maxItems' limits the list of one called workflow, not the joined list.
            declaration = declaration.model_copy(update={"max_items": None})
            return super().type_output(output, declaration)[0], ...
        return list[super().type_output(output, declaration)[0]], ...

    def list_checkpoints(self) -> dict[str, Callable]:
        return super().list_checkpoints() | {"for_each": self.check_pass}

    async def list_starts(self, run: "ManifestWorkflow", given: dict) -> list[dict]:
        items = await self.list_items(run, given)
        if not items:
            return []
        inputs = await self.get_called_inputs(run, given)
        starts = [await self.make_start(run, inputs | {self.item_name: item}) for item in items]
        return [start.as_dict() for start in starts]

    async def list_items(self, run: "ManifestWorkflow", given: dict) -> list:
        try:
            template = get_template_from_text(self.expression, is_typed=True)
            value = await template.render_async(**given)
            # A step that 'when' or 'needs' skipped gives no value at all.
            # ast-grep-ignore: rule-2 -- An empty list is a value: it starts no workflow.
            if value is None or jinja2.is_undefined(value):
                raise FatalError(
                    f"{self.describe(run)} has no list for 'forEach', because "
                    f"{self.expression} has no value. Give it a value, or name it in the "
                    "'needs' of the step, so that the step does not run without it."
                )
            return pydantic.TypeAdapter(list).validate_python(value, strict=True)
        except TEMPLATE_ERRORS as error:
            raise FatalError(
                f"{self.describe(run)} cannot read the '{self.item_name}' of 'forEach' as a "
                f"list: {python_types.get_line(error)}. Write a template that gives a list."
            ) from error

    async def check_pass(self, run: "ManifestWorkflow", listed: list[dict]) -> dict:
        """The checkpoint ``for_each``: each start of ``listed`` after ``Start.check``, in
        ``starts``, and the id of this run in ``caller``."""
        starts = [await Start.from_dict(held) for held in listed]
        return {"caller": run.workflow_id, "starts": await self.check_starts(starts)}

    async def run_listed(self, run: "ManifestWorkflow", listed: list[dict]) -> dict:
        # One pass checks and starts each item that has no run. The first pass takes all
        # the items. A retry forks this run after the starts, and the fork repeats them
        # from their checkpoints. ``Run.retry`` gave a new run to each run that did not
        # finish. A start that Druks refused has no run to replace, so Druks refuses it
        # again. The checkpoint of a pass holds the id of the run that made it. So the fork
        # knows that the pass is not its own, and it makes one more pass for the refused
        # starts.
        starts = {}
        pending_indexes = list(range(len(listed)))
        while pending_indexes:
            checked = await self.get_checkpoint(run, "for_each")(
                [listed[index] for index in pending_indexes]
            )
            passed = await Start.run_listed(checked["starts"], is_called=True)
            starts |= zip(pending_indexes, passed, strict=True)
            if checked["caller"] == run.workflow_id:
                break
            pending_indexes = [index for index in pending_indexes if starts[index].is_refused]

        # The waits go in the order of the list, also after a failure, so the step fails
        # only after each called run has ended.
        failures = []
        results = []
        for start in starts.values():
            try:
                results.append(await self.get_called_result(run, start))
            except FatalError as error:
                item = start.inputs[self.item_name]
                failures.append(f"{self.item_name} {item!r}: {error}")
        if failures:
            raise FatalError("\n".join(failures))
        return {name: self.join(name, results) for name in self.printed_names}

    async def get_called_result(self, run: "ManifestWorkflow", start: Start) -> dict:
        try:
            return await super().get_called_result(run, start)
        except dbos_error.DBOSUnexpectedStepError as error:
            if error.inputs[0] == run.workflow_id:
                raise
            raise FatalError(
                f"{self.describe(run)} met a changed step in the workflow "
                f"'{self.used.file.name}'. {error}"
            ) from error

    def join(self, name: str, results: list[dict]) -> list | None:
        """The output ``name`` of each of ``results``, what the called runs returned, in one
        list."""
        values = [result.get(name) for result in results]
        if name not in self.joined_outputs:
            return values
        if self.joined_outputs[name] or None not in values:
            return [item for value in values for item in value or []]
        # A called workflow did not give a list that is not optional. The save refuses the
        # missing value, as it does with no 'forEach'.
        return None


# The class of a step, by what the step does. ``uses`` is here a Workflow file.
RUNNERS = {
    "run": ScriptStep,
    "instruction": AgentStep,
    "ask": AskStep,
    "uses": CalledStep,
    "call": CallStep,
    "fail": FailStep,
    "remove": RemoveStep,
    "value": AnswerStep,
}


async def check_step(
    manifests: dict[Path, spec.Manifest], name: str, sample: dict, username: str
) -> dict:
    """Run the step ``name``, ``<workflow>.<step>``, of a workflow of ``manifests``, the
    files that ``druks check manifest --step`` checked, on ``sample`` as the person
    ``username``, and return what ``try_step`` gives. The process has loaded the
    installation with these files. ``StepCheckError`` when the files have no such step,
    when the step is an ``ask`` step, or when the install has no such person."""
    workflows = {
        workflow.name: (kind, workflow)
        for manifest in manifests.values()
        for kind, workflow in manifest.list_workflows().items()
    }
    names = [
        f"{workflow_name}.{workflow_step.name}"
        for workflow_name, (_, workflow) in workflows.items()
        for workflow_step in workflow.steps
    ]
    if name not in names:
        raise exceptions.StepCheckError(
            f"'{name}' names no step of the files. Name one of these steps: "
            f"{', '.join(names) or 'none'}."
        )
    workflow_name, _, step_name = name.partition(".")
    kind, workflow = workflows[workflow_name]
    workflow_step = next(entry for entry in workflow.steps if entry.name == step_name)
    if workflow_step.ask:
        raise exceptions.StepAsksPersonError(name)
    if workflow_step.actor:
        raise exceptions.StepCheckError(
            f"The step '{name}' acts as a user, and a check holds the sign-in of no other "
            "person. Name a step with no 'actor'."
        )
    async with step_session() as session:
        account = await Account.get_for_username(session, username)
    if not account:
        raise exceptions.StepCheckError(
            f"No person of the install has the username '{username}'. Give the username of "
            "a person who can run the workflow."
        )
    instance = registry.get_workflow(kind)()
    instance.account = account
    instance.account_id = account.id
    token = druks.workflows.current_workflow.set(instance)
    try:
        async with autocommit_session():
            return await instance.try_step(step_name, sample)
    finally:
        druks.workflows.current_workflow.reset(token)


async def continue_waiting_runs(name: str, /, **published) -> None:
    """Continue each run that waits at a step with an ``actor`` for the person of
    ``oauth.apps_changed`` to let its app run on a sign-in to the service of the event,
    when the sign-in now lists that app. The run then reads the sign-ins again, as when
    the person answers its question with Continue."""
    async with bound_session() as session:
        account = await session.get(Account, published["account_id"])
        runs = await session.scalars(
            select(Run).where(
                Run.state == RunState.PARKED.value,
                Run.input_gate == AskReply.name,
                Run.input_request["approver"].as_string() == account.username,
                Run.input_request["sign_in"].as_string() == published["provider"],
            )
        )
        for run in runs:
            workflow = await Catalog.for_run(session, run)
            if workflow and workflow.app in published["apps"]:
                # A round that the person answered at the same moment goes on already.
                await run.resume(action="continue", answered_by=account.username)


signal("oauth.apps_changed").connect(continue_waiting_runs, weak=False)


async def get_box_secrets(
    holder: spec.WorkflowStep | spec.Step, held: dict[str, str]
) -> tuple[ServiceField | SandboxSecret, ...]:
    """What the box of a step gets: each name of the ``secrets`` of ``holder``, and the
    sign-in to each service of its ``access``. A name such as ``cloudflare.api_token`` is
    that field of the card of the service. ``slack.access_token`` is the token of the app
    that the service installed. ``held`` gives the id of the sign-in to each service, by
    its slug: the box gets that sign-in under the slug of the service, as chat gives a
    sign-in, with a token for the scopes that ``access`` names. ``ServiceDisabledError``
    when druks.toml turns the service off, and ``ServiceNotConnectedError`` when the
    service has no installed app."""
    secrets = []
    for name in holder.secrets:
        slug, _, field = name.partition(".")
        service = registry.service_registry.get(slug)
        if not service:
            raise service_errors.ServiceDisabledError(slug)
        if field in vars(service.fields):
            secrets.append(getattr(service.fields, field))
        else:
            # The check lets a name that is no field of the card name only this token.
            async with step_session():
                grant = await service.get_grant()
                if not grant:
                    raise service_errors.ServiceNotConnectedError(slug)
                host = await service.get_host()
            secrets.append(SandboxSecret(name=f"{slug}_{field}", secret_id=grant.id, host=host))
    for slug, sign_in in held.items():
        service = registry.service_registry.get(slug)
        if not service:
            raise service_errors.ServiceDisabledError(slug)
        async with step_session():
            host = await service.get_host()
        secrets.append(
            SandboxSecret(
                name=slug,
                secret_id=sign_in,
                resources=service.Authentication.get_client().get_scopes(
                    entry for entry in holder.access if entry.startswith(f"{slug}.")
                ),
                host=host,
            )
        )
    return tuple(secrets)


def has_value(value) -> bool:
    """A missing value, a null and an empty text fill no output or field."""
    return not jinja2.is_undefined(value) and value not in (None, "")


async def fill_row(row: spec.RowValue, fields: dict[str, spec.Field], given: dict) -> dict:
    """Fill one row of a listed record. Leave out each field that its template does not fill."""
    filled = {}

    for name, value in row.items():
        if type(value) is str:
            template = get_template_from_text(value, is_typed=fields[name].takes_typed_value)
            value = await template.render_async(**given)
        if has_value(value):
            filled[name] = value
    return filled


async def fill_argument(value, given: dict, *, annotation=inspect.Parameter.empty):
    """Fill one argument of ``with``. Only the whole argument has the annotation of the
    client. A template inside a list or an object always gives text."""
    match value:
        case str():
            is_typed = annotation not in (inspect.Parameter.empty, str, str | None)
            return await get_template_from_text(value, is_typed=is_typed).render_async(**given)
        case dict():
            return {name: await fill_argument(inner, given) for name, inner in value.items()}
        case list():
            return [await fill_argument(inner, given) for inner in value]
    return value


def read_value(name: str, given: dict, link_names: Container[str]):
    """The value that ``name`` of a ``needs`` or an ``ask`` names in ``given``, what a
    step read. It is a value of the run, or else, when the run has none, a field of the
    record, also through one link, such as ``product.profile``."""
    path = name.split(".")
    values = given["workflow"]
    # An optional input that the start left out is None in the run, and a name can be a
    # field of the record that is no value of the run. A link input holds the key of a
    # row, so a name through a link reads the record.
    is_through_link = len(path) > 1 and path[0] in link_names
    # ast-grep-ignore: rule-2
    is_in_run = values.get(path[0]) is not None and not is_through_link
    value = values if is_in_run else given["record"]
    for part in path:
        value = value.get(part) if type(value) is dict else None
    return value


def get_asked(
    asked: list[tuple[str, spec.Entry]],
    shown: dict,
    records: dict[str, spec.Record],
    accounts: dict[str, dict[str, str]],
) -> tuple[list[str], list[ui.Block]]:
    """The questions and the context of an ``ask`` step, from ``shown``, what the step
    read. ``asked`` holds each name of ``ask`` with the part that gives its type.
    ``accounts`` holds the names of the accounts of each service that lists accounts, by
    the slug of the service: a value typed with one shows the name of its account. Each
    item of a ``many`` text is one question. Text, Markdown, files and tables each
    have a block. A title field comes first and replaces the key in a table.
    Other values in sequence share a list of facts. An empty value gives nothing."""
    # Each reader of the question sees the same words, so they name one timezone.
    clock = Clock(ZoneInfo("UTC"))
    questions = []
    blocks = []
    fact_list = None
    for name, declaration in asked:
        value = shown[name]
        if python_types.is_empty(value):
            continue
        form = declaration.get_asked_form(records)
        if declaration.choices:
            labels = [spec.choice_label(each) for each in declaration.list_items(value) if each]
            value = labels if declaration.many else labels[0]
        if form:
            fact_list = None
        if form == "questions":
            # A ``forEach`` step gives null for a call that left the output out.
            questions += [question for question in value if question]
        elif form == "rows":
            listed = records.get(declaration.type)
            fields = [
                field
                for field in (listed.stored_fields if listed else declaration.fields)
                if not field.many and not field.links_to_row(records)
            ]
            if listed and (title := listed.title_field):
                fields = [title, *(field for field in fields if not field.key and not field.title)]
                if key := listed.key_field:
                    value = [
                        {**row, title.name: row.get(title.name) or str(row[key.name])}
                        for row in value
                    ]
            columns = [ValueCells(field, clock, records, accounts) for field in fields]
            table_rows = [
                ui.TableRow([cells.get_value_cell(row.get(cells.field.name)) for cells in columns])
                for row in value
            ]
            columns = [ui.TableColumn(field.get_label()) for field in fields]
            blocks.append(ui.Table(columns=columns, rows=table_rows))
        elif form:
            blocks.append(declaration.get_type(records).get_block(value))
        else:
            if not fact_list:
                fact_list = ui.Facts()
                blocks.append(fact_list)
            cells = ValueCells(declaration, clock, records, accounts)
            fact_list.facts.append(ui.Fact(declaration.get_label(), cells.get_value_cell(value)))
    return questions, blocks


async def start_on_event(name: str, /, **published) -> None:
    """Save the rows of the event ``name``, and then start each workflow of the files
    that names the event in ``onEvent``, as ``EventDelivery`` lists them. It gets every signal,
    so it reads at each one what the files of the current release name.

    Druks drops an event of a kind in ``DROPPED_EVENTS``: it saves no row and starts no
    workflow.

    The signal of a webhook is delivered in one session, so the rows stay and the runs
    start only when it commits. A watcher publishes in the body of its run. There the
    rows are one checkpoint, as ``starts.run_recorded`` says, and DBOS records each start
    as a child of the run, so a replay saves no row and starts no run again. So that a replay
    finds the same checkpoints, the files of the release of the run say whether it has them."""
    if EventDelivery.is_dropped(published):
        return
    definitions = registry.get_definitions()
    run = druks.workflows.current_workflow.get(None)
    if run and not engine.is_in_step():
        definitions = await starts.get_definitions(run._release_id)
    if not definitions.takes(name):
        return
    listed = await run_recorded(
        f"{name}.rows", lambda session: EventDelivery.take(session, name, published)
    )
    await Start.run_for_trigger(listed, f"The event {name}")


every_signal.connect(start_on_event, weak=False)
