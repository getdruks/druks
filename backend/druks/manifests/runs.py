"""What a page shows of the runs of a workflow of a manifest file."""

import bisect
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cached_property
from typing import Self

import pydantic
from sqlalchemy import RowMapping, distinct, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.catalog.records import WorkflowRecord
from druks.durable import Run
from druks.durable.enums import RunState
from druks.durable.models import AgentCall, StepResult
from druks.exceptions import ObjectNotFound
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret

from . import constants, schemas, spec

# The runs that a workflow's page lists at once.
RUNS_PAGE = 10


def first_line(text: str) -> str | None:
    return text.strip().partition("\n")[0].lstrip("# ").strip("*` ") or None


async def get_form_values(
    session: AsyncSession, inputs: Sequence[spec.Entry], given: dict, account: Account
) -> dict[str, pydantic.JsonValue]:
    """The values ``given`` of ``inputs`` as the form that starts the workflow takes them. The
    form takes the login of a sign-in, and the run holds its vault id."""
    services = (await Catalog.current(session)).services
    values = {entry.name: given.get(entry.name) for entry in inputs}
    for entry in inputs:
        if entry.type in services and services[entry.type].auth.has_sign_in:
            rows = await VaultSecret.list_account_connections(
                session, Audience.service(entry.type), account.id
            )
            logins = {
                row.id: services[entry.type].auth.get_login(row.identity) or None for row in rows
            }
            values[entry.name] = logins.get(values[entry.name])
    return values


async def list_results(
    session: AsyncSession, names: Sequence[str], runs: Sequence[Run | schemas.WorkflowRun]
) -> dict[str, str]:
    """The first line of the first text that each finished run of ``runs`` gave, by the id of
    the run. ``names`` are its outputs that hold a text."""
    finished = [run.id for run in runs if run.state == RunState.FINISHED]
    results = {}
    if names and finished:
        for run_id, output in (await Run.list_results(session, finished)).items():
            texts = [output[name].strip() for name in names if output.get(name)]
            if texts and (line := first_line(texts[0])):
                results[run_id] = line
    return results


@dataclass
class BegunStep:
    """What the checkpoints of a run say of a step that the run began. ``started_at`` is the
    time of the first checkpoint of the step, in milliseconds. ``end`` is "finished" or
    "skipped" for a step that ended, and None for a step that the run did not end. ``gave``
    holds each value that the step wrote, and ``tries`` what each try of a ``repeat`` step
    gave. ``runs`` holds the id of each run that a ``uses`` step started, and ``refused`` each
    start of ``forEach`` that Druks refused. A retry copies the checkpoints with the runs that
    it uses now, so the ids are those of the run itself."""

    started_at: int
    end: str | None = None
    gave: dict = field(default_factory=dict)
    tries: list[dict] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    refused: list[dict] = field(default_factory=list)

    def add_checkpoint(self, part: str, checkpoint: RowMapping) -> None:
        """Take in ``checkpoint``, whose name ends in ``part`` after the name of the step."""
        output = checkpoint["output"]
        # A step with a script has no checkpoint before its end. Each other step
        # starts with a read, which gives nothing for a step that 'needs', 'when'
        # or 'actor' skip. An empty list of 'forEach' is a read that ran.
        if part in ("", "read", "actor") and checkpoint["is_empty"]:
            self.end = "skipped"
        elif part == "write" and output:
            self.gave |= output["answer"]
            if "is_ready" in output:
                self.tries.append(output["answer"])
            # A 'repeat' step goes on until its condition holds.
            if output.get("is_ready", True):
                self.end = "finished"
        elif part == "for_each" and output:
            # The last pass holds the starts that Druks still refuses.
            self.refused = [start for start in output["starts"] if "reason" in start]


class RunHistory:
    """The ``steps`` of one run, as ``checkpoints`` tell them, the checkpoints of the run in
    its order. ``kind`` is the kind of the run, which starts the name of each checkpoint of a
    step."""

    def __init__(
        self, kind: str, steps: Sequence[spec.WorkflowStep], checkpoints: Sequence[RowMapping]
    ) -> None:
        self.prefix = f"{kind}.step."
        self.steps = steps
        self.checkpoints = checkpoints

    @cached_property
    def began(self) -> dict[str, BegunStep]:
        """What the run did of each step that it began, by the name of the step.

        After a request for changes, the run does the steps from the named step again. What
        these steps did before is none of it. A step that ``steps`` does not name has no
        entry."""
        by_name = {step.name: step for step in self.steps}
        names = list(by_name)
        began = {}
        current = None
        for checkpoint in self.checkpoints:
            function_name = checkpoint["function_name"]
            step = by_name.get(current)
            if function_name == "changes.requested" and step and step.request_changes in names:
                for name in names[names.index(step.request_changes) :]:
                    began.pop(name, None)
                current = None
            elif function_name == "run.running" and step and step.ask:
                # The run goes on after the answer of the person.
                began[current].end = "finished"
            elif function_name.startswith(self.prefix):
                name, _, part = function_name.removeprefix(self.prefix).partition(".")
                if name in by_name:
                    current = name
                    began.setdefault(name, BegunStep(checkpoint["started_at_epoch_ms"]))
                    began[name].add_checkpoint(part, checkpoint)
            elif (
                step
                and function_name == step.uses
                and checkpoint["child_workflow_id"]
                and not began[current].end
            ):
                # DBOS names the checkpoint of a start after the workflow that it starts.
                began[current].runs.append(checkpoint["child_workflow_id"])
        return began

    @property
    def step_at(self) -> str | None:
        """The name of the step that the run is at: the step that the run began and did not
        end, or else the first step that it did not begin. None when the run ended each
        step."""
        open_names = [
            step.name
            for step in self.steps
            if step.name not in self.began or not self.began[step.name].end
        ]
        began_names = [name for name in open_names if name in self.began]
        return next(iter(began_names or open_names), None)


class RunSteps(RunHistory):
    """The steps of ``run``, a run of ``workflow``, a workflow of a manifest file, as the page
    of the run shows them. It shows no value that a step gave to a hidden field of the record.
    ``records`` holds the records of the app of the workflow, by name."""

    def __init__(
        self,
        session: AsyncSession,
        workflow: WorkflowRecord,
        run: Run,
        *,
        checkpoints: Sequence[RowMapping],
        records: dict[str, spec.Record],
    ) -> None:
        super().__init__(workflow.kind, workflow.manifest.steps, checkpoints)
        self.session = session
        self.workflow = workflow
        self.run = run
        self.records = records

    @classmethod
    async def read(cls, session: AsyncSession, workflow: WorkflowRecord, run: Run) -> Self:
        checkpoints = await StepResult.list_checkpoints(session, run.id)
        records = await Catalog.records_of_run(session, run)
        return cls(session, workflow, run, checkpoints=checkpoints, records=records)

    def drop_hidden(self, answer: dict) -> dict:
        if record := self.records.get(self.workflow.manifest.record):
            return record.drop_hidden_fields(answer, self.records)
        return answer

    def list_texts(self) -> dict[str, str]:
        """The text answers of the steps, by name, as ``ManifestSet.list_text_answers`` names
        them. After a request for changes, a text that the new answer of its step leaves out
        is none of them."""
        writes = {
            f"{self.prefix}{step.name}.{part}"
            for step in self.steps
            for part in ("write", "left_out")
        }
        answers = {}
        for checkpoint in self.checkpoints:
            if checkpoint["function_name"] in writes and checkpoint["output"]:
                # A write of a ``remove`` step or of an older run holds no ``left_out``.
                left_out = checkpoint["output"].get("left_out", [])
                answers |= dict.fromkeys(left_out) | checkpoint["output"]["answer"]
        answers = self.drop_hidden(answers)
        return {name: answers[name] for name in self.workflow.text_answers if answers.get(name)}

    async def get_context(self, account: Account) -> dict:
        """The inputs of the run, and what the page needs to name them and its steps."""
        workflow = self.workflow
        manifest = workflow.manifest
        entries = [*workflow.givers, *manifest.inputs]
        inputs = {}
        # The run of a schedule starts with no input.
        if manifest.inputs and self.run.input:
            inputs = await get_form_values(self.session, manifest.inputs, self.run.input, account)
        return {
            "inputs": inputs,
            "can_start": not workflow.app and manifest.runs.on_demand,
            "labels": {entry.name: entry.get_label() for entry in entries},
            "choices": {
                entry.name: {choice: spec.choice_label(choice) for choice in entry.choices}
                for entry in entries
                if entry.choices
            },
            "conditions": {step.name: step.when for step in self.steps if step.when},
            "answers": await self.list_answers(account),
        }

    async def list_answers(self, account: Account) -> dict[str, list[dict]]:
        """Each answer to a question of the run that ``account`` can see, by the name of the
        step that asked."""
        answers = defaultdict(list)
        if not any(step.ask for step in self.steps):
            return answers
        catalog = await Catalog.current(self.session)
        history = Run.select_answers(account, [self.workflow], catalog, before=None, limit=None)
        for event in await self.session.execute(history.where(Run.id == self.run.id)):
            ask = event.ask
            step = self.workflow.manifest.find_asked_step(ask)
            if not step:
                continue
            replies = event.answers or {}
            questions = ask.get("questions", [])
            answers[step.name].append(
                {
                    "label": ask.get("label"),
                    "items": [[item["prompt"], replies.get(item["id"])] for item in questions],
                    "action": event.action,
                    "approval": bool(ask.get("approves")),
                    "note": event.note,
                    "username": event.username,
                    "time": event.done_at,
                }
            )
        return answers

    def list_calls(self) -> dict[str, list]:
        """The ids of the agent calls that the run holds, by the name of the step that made
        them. A call goes to the step whose checkpoint started last before the call. The time of
        a call has no part of a second, so a call that starts in the second in which the next
        step starts goes to that step. After a request for changes, a call that a step made
        before the run does it again is none of its calls."""
        own = [
            checkpoint
            for checkpoint in self.checkpoints
            if checkpoint["function_name"].startswith(self.prefix)
        ]
        times = [checkpoint["started_at_epoch_ms"] // 1000 for checkpoint in own]
        calls = defaultdict(list)
        for call in self.run.agent_calls:
            if place := bisect.bisect_right(times, call.created_at.timestamp()):
                checkpoint = own[place - 1]
                name = checkpoint["function_name"].removeprefix(self.prefix).partition(".")[0]
                begun = self.began.get(name)
                if begun and checkpoint["started_at_epoch_ms"] >= begun.started_at:
                    calls[name].append(call.id)
        return calls

    async def has_its_version(self) -> bool:
        """Whether the workflow is the one of the file that the run started on. Else Druks does
        not have that version any more, and the workflow is the current one."""
        catalog = await Catalog.current(self.session)
        if release_id := self.run.release_id:
            return (await Catalog.of_run(self.session, self.run)).release_id == release_id
        # A run from before Druks kept the files. Its fingerprint says which file it started on.
        return await self.session.scalar(
            select(Run.has_its_files(catalog)).where(Run.id == self.run.id)
        )

    async def list_steps(self, account: Account) -> list[schemas.RunStep]:
        """Each step of the run in the order of the file. Each step that the run ended is
        finished or skipped. The step that the run is at takes its state from the state of the
        run. Each other step is not reached. The step where a run failed holds the failure of
        the run.

        A run that a step started gives its id and its state only when ``account`` can see it.
        The item of ``forEach`` is a value of the run, so it stays. Without the version of the
        file that the run started on, the run can have had other steps, so only the steps that
        it began are in the list."""
        session, run = self.session, self.run
        has_its_version = await self.has_its_version()
        calls = self.list_calls()
        started = [run_id for begun in self.began.values() for run_id in begun.runs]
        states = {}
        if started:
            is_visible = Run.is_visible_to(account, await Catalog.current(session))
            visible = await session.execute(
                select(Run.id, Run.state).where(Run.id.in_(started), is_visible)
            )
            states = dict(visible.all())
        # A run whose DBOS row is deleted has no input.
        given = await Run.list_inputs(session, started)
        step_at = self.step_at
        listed = []
        for step in self.steps:
            begun = self.began.get(step.name)
            if not begun and not has_its_version:
                continue
            state = "not_reached"
            if begun and begun.end:
                state = begun.end
            elif step.name == step_at:
                states_at_step = constants.BEGUN_STEP_STATES if begun else constants.STEP_STATES
                state = states_at_step.get(run.state, state)
            shown = {}
            if begun:
                item_name = next(iter(step.for_each), None)
                runs = [
                    schemas.StartedRun(
                        item=given.get(run_id, {}).get(item_name),
                        run=run_id if run_id in states else None,
                        state=states.get(run_id),
                    )
                    for run_id in begun.runs
                ]
                refused = [
                    schemas.StartedRun(item=start["inputs"].get(item_name), reason=start["reason"])
                    for start in begun.refused
                ]
                shown = {
                    "gave": self.drop_hidden(begun.gave),
                    "tries": [self.drop_hidden(each) for each in begun.tries],
                    "runs": runs + refused,
                }
            listed.append(
                schemas.RunStep(
                    name=step.name,
                    state=state,
                    error=run.failure_message if state == "failed" else None,
                    agent_calls=calls.get(step.name, []),
                    **shown,
                )
            )
        return listed


class WorkflowRuns:
    """The runs of the workflow of a Workflow file that ``account`` may see, as the page of the
    workflow shows them. ``manifest`` is what that page shows of the file."""

    def __init__(self, session: AsyncSession, account: Account, manifest: spec.Workflow) -> None:
        self.session = session
        self.account = account
        self.manifest = manifest

    async def list_before(self, cursor: Run | schemas.WorkflowRun, limit: int) -> list[Run]:
        """Up to ``limit`` runs that came before the run ``cursor``, newest first, in the order
        of ``Run.list_latest_for_workflows``."""
        is_visible = Run.is_visible_to(self.account, await Catalog.current(self.session))
        runs = await self.session.scalars(
            select(Run)
            .where(
                Run.kind == self.manifest.name,
                is_visible,
                tuple_(Run.created_at, Run.id) < (cursor.created_at, cursor.id),
            )
            .order_by(Run.created_at.desc(), Run.id.desc())
            .limit(limit)
        )
        return list(runs)

    async def get_page(self, before: str) -> schemas.WorkflowRunPage:
        """The page of the runs that came before the run ``before``."""
        cursor = await self.session.get(Run, before)
        if not cursor or cursor.kind != self.manifest.name:
            raise ObjectNotFound("run", {"id": before})
        found = await self.list_before(cursor, RUNS_PAGE + 1)
        runs = [schemas.WorkflowRun.model_validate(run) for run in found[:RUNS_PAGE]]
        return schemas.WorkflowRunPage(
            runs=runs,
            **await self.get_details(runs),
            next_cursor=runs[-1].id if len(found) > RUNS_PAGE else None,
        )

    async def get_details(self, runs: Sequence[schemas.WorkflowRun]) -> dict:
        """What the page shows of each of ``runs`` beside its state, by the id of the run: its
        first input, its result, its current step, and its cost."""
        run_ids = [run.id for run in runs]
        given = {}
        if self.manifest.inputs:
            started = await Run.list_inputs(self.session, run_ids)
            # The run of a schedule starts with no input.
            given = {run_id: values for run_id, values in started.items() if values}
        return {
            "inputs": self.list_first_inputs(given, await Catalog.current(self.session)),
            "results": await list_results(
                self.session, self.manifest.list_text_outputs(self.manifest.instructions), runs
            ),
            "current_steps": await self.list_current_steps(runs),
            "costs": await AgentCall.list_costs(self.session, run_ids),
        }

    def list_first_inputs(
        self, given: dict[str, dict], catalog: Catalog
    ) -> dict[str, pydantic.JsonValue]:
        """The value of the first input of each run of ``given``, by the id of the run. An input
        with ``fields``, a sign-in, whose value is a vault id, and an account at a provider,
        whose value is its ID, name no run."""
        inputs = {}
        for first in self.manifest.inputs[:1]:
            if first.fields or first.type in catalog.services:
                continue
            for run_id, values in given.items():
                if first.name in values:
                    value = values[first.name]
                    if value and first.choices and not first.many:
                        value = spec.choice_label(value)
                    inputs[run_id] = value
        return inputs

    async def list_current_steps(self, runs: Sequence[schemas.WorkflowRun]) -> dict[str, str]:
        """The step that each running run is at, by the id of the run. A run that ended each
        step has no entry."""
        current_steps = {}
        for run in runs:
            if run.state == RunState.RUNNING:
                checkpoints = await StepResult.list_checkpoints(self.session, run.id)
                history = RunHistory(self.manifest.name, self.manifest.steps, checkpoints)
                if name := history.step_at:
                    current_steps[run.id] = name
        return current_steps

    async def get_week(self) -> dict[str, int | float]:
        """The runs of the last 7 days: how many, what they cost, and how many people they
        are of."""
        is_visible = Run.is_visible_to(self.account, await Catalog.current(self.session))
        week = await self.session.execute(
            select(
                func.count(distinct(Run.id)).label("week_runs"),
                func.coalesce(func.sum(AgentCall.cost_usd), 0.0).label("week_cost"),
                func.count(distinct(Run.account_id)).label("week_people"),
            )
            .select_from(Run)
            .outerjoin(AgentCall, AgentCall.run_id == Run.id)
            .where(
                Run.kind == self.manifest.name,
                Run.created_at >= datetime.now(UTC) - timedelta(days=7),
                is_visible,
            )
        )
        return dict(week.mappings().one())

    async def get_last_inputs(self) -> dict[str, pydantic.JsonValue] | None:
        """The inputs of the newest run that the account started, as the form that starts the
        workflow takes them. None when no run of the account has an input."""
        inputs = self.manifest.inputs
        kind = self.manifest.name
        if not inputs:
            return
        own_runs = await Run.list_latest_started_by(self.session, [kind], self.account)
        last_run = own_runs.get(kind)
        if not last_run:
            return
        # The run of a schedule starts with no input.
        if not last_run.input:
            return
        return await get_form_values(self.session, inputs, last_run.input, self.account)
