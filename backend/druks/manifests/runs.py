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
    services = (await Catalog.current(session)).services
    values = {entry.name: given.get(entry.name) for entry in inputs}
    # A run holds the vault id of a sign-in, and the form that starts it takes the login.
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
    """By the id of the run, the first line of the first text that it gave. ``names`` are the
    outputs that hold a text. A run that is not finished or gave none has no entry."""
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
    # The time of the first checkpoint of the step, in milliseconds.
    started_at: int
    # "finished" or "skipped". None for a step that the run did not end.
    end: str | None = None
    # Each value that the step wrote.
    gave: dict = field(default_factory=dict)
    # What each try of a ``repeat`` step gave.
    tries: list[dict] = field(default_factory=list)
    # The id of each run that a ``uses`` step started. A retry copies the checkpoints with
    # the runs that it uses now, so the ids are those of the run itself.
    runs: list[str] = field(default_factory=list)
    # Each start of ``forEach`` that Druks refused.
    refused: list[dict] = field(default_factory=list)

    def add_checkpoint(self, part: str, checkpoint: RowMapping) -> None:
        """``part`` is what follows the name of the step in the name of ``checkpoint``."""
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
    """``checkpoints`` are those of one run, in their order."""

    def __init__(
        self, kind: str, steps: Sequence[spec.WorkflowStep], checkpoints: Sequence[RowMapping]
    ) -> None:
        self.prefix = f"{kind}.step."
        self.steps = steps
        self.checkpoints = checkpoints

    @cached_property
    def began(self) -> dict[str, BegunStep]:
        """By the name of the step. A step that ``steps`` does not name has no entry."""
        by_name = {step.name: step for step in self.steps}
        names = list(by_name)
        began = {}
        current_name = None
        for checkpoint in self.checkpoints:
            function_name = checkpoint["function_name"]
            if function_name.startswith(self.prefix):
                name, _, part = function_name.removeprefix(self.prefix).partition(".")
                if name in by_name:
                    current_name = name
                    began.setdefault(name, BegunStep(checkpoint["started_at_epoch_ms"]))
                    began[name].add_checkpoint(part, checkpoint)
                continue
            # Each other checkpoint tells only of the step that the run is at.
            step = by_name.get(current_name)
            if not step:
                continue
            begun = began[current_name]
            if function_name == "changes.requested" and step.request_changes in names:
                # The run does these steps again, so what they did before does not count.
                for name in names[names.index(step.request_changes) :]:
                    began.pop(name, None)
                current_name = None
            elif function_name == "run.running" and step.ask:
                # An ``ask`` step with no approval has no checkpoint after the answer. The
                # run that goes on ends the step.
                begun.end = "finished"
            elif function_name == step.uses and not begun.end and checkpoint["child_workflow_id"]:
                # DBOS names the checkpoint of a start after the workflow that it starts. A
                # start after the end of the step is one that its write listed, not a call.
                begun.runs.append(checkpoint["child_workflow_id"])
        return began

    @property
    def step_at(self) -> str | None:
        """None when the run ended each step."""
        open_names = [
            step.name
            for step in self.steps
            if step.name not in self.began or not self.began[step.name].end
        ]
        began_names = [name for name in open_names if name in self.began]
        return next(iter(began_names or open_names), None)


class RunSteps(RunHistory):
    """It shows no value that a step gave to a hidden field of the record."""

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
        writes = {
            f"{self.prefix}{step.name}.{part}"
            for step in self.steps
            for part in ("write", "left_out")
        }
        answers = {}
        for checkpoint in self.checkpoints:
            if checkpoint["function_name"] in writes and checkpoint["output"]:
                # A write of a ``remove`` step holds no ``left_out``.
                left_out = checkpoint["output"].get("left_out", [])
                # A new answer of a step also takes away the texts that it leaves out.
                answers |= dict.fromkeys(left_out) | checkpoint["output"]["answer"]
        answers = self.drop_hidden(answers)
        return {name: answers[name] for name in self.workflow.text_answers if answers.get(name)}

    async def get_context(self, account: Account) -> dict:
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
        """By the name of the step that asked, each answer that ``account`` can see."""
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
        """By the name of the step that made the call."""
        own = [
            checkpoint
            for checkpoint in self.checkpoints
            if checkpoint["function_name"].startswith(self.prefix)
        ]
        # The time of a call has no part of a second, so compare whole seconds. A call in the
        # second in which the next step starts then goes to that step.
        times = [checkpoint["started_at_epoch_ms"] // 1000 for checkpoint in own]
        calls = defaultdict(list)
        for call in self.run.agent_calls:
            # A call goes to the step whose checkpoint started last before it.
            place = bisect.bisect_right(times, call.created_at.timestamp())
            if not place:
                continue
            checkpoint = own[place - 1]
            name = checkpoint["function_name"].removeprefix(self.prefix).partition(".")[0]
            begun = self.began.get(name)
            # After a request for changes, an earlier call of the step does not count.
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
        """A run that a step started gives its id and its state only when ``account`` can see
        it."""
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
            # The version of the run can have had other steps.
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
                # The item is a value of ``run``, so it stays also for a run that the account
                # cannot see.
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
    """The runs of a Workflow file that ``account`` may see."""

    def __init__(self, session: AsyncSession, account: Account, manifest: spec.Workflow) -> None:
        self.session = session
        self.account = account
        self.manifest = manifest

    async def list_before(self, cursor: Run | schemas.WorkflowRun, limit: int) -> list[Run]:
        """Newest first."""
        is_visible = Run.is_visible_to(self.account, await Catalog.current(self.session))
        # The order of ``Run.list_latest_for_workflows``, which gives the first page.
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
        """``ObjectNotFound`` when ``before`` is no run of this workflow."""
        cursor = await self.session.get(Run, before)
        if not cursor or cursor.kind != self.manifest.name:
            raise ObjectNotFound("run", {"id": before})
        # One more than a page tells whether a next page exists.
        found = await self.list_before(cursor, RUNS_PAGE + 1)
        runs = [schemas.WorkflowRun.model_validate(run) for run in found[:RUNS_PAGE]]
        return schemas.WorkflowRunPage(
            runs=runs,
            **await self.get_details(runs),
            next_cursor=runs[-1].id if len(found) > RUNS_PAGE else None,
        )

    async def get_details(self, runs: Sequence[schemas.WorkflowRun]) -> dict:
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
        """By the id of the run."""
        first = next(iter(self.manifest.inputs), None)
        # Neither rows of ``fields`` nor an id, such as that of a file or a sign-in, names a
        # run to a person. ``web`` knows the type of a service only from the catalog.
        if not first or first.fields or first.type in catalog.services or first.get_type().is_id:
            return {}
        inputs = {}
        for run_id, values in given.items():
            if first.name in values:
                value = values[first.name]
                if value and first.choices and not first.many:
                    value = spec.choice_label(value)
                inputs[run_id] = value
        return inputs

    async def list_current_steps(self, runs: Sequence[schemas.WorkflowRun]) -> dict[str, str]:
        """By the id of each running run. A run that ended each step has no entry."""
        current_steps = {}
        for run in runs:
            if run.state == RunState.RUNNING:
                checkpoints = await StepResult.list_checkpoints(self.session, run.id)
                history = RunHistory(self.manifest.name, self.manifest.steps, checkpoints)
                if name := history.step_at:
                    current_steps[run.id] = name
        return current_steps

    async def get_week(self) -> dict[str, int | float]:
        is_visible = Run.is_visible_to(self.account, await Catalog.current(self.session))
        # The join gives a row for each agent call, so each count is of distinct values.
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
        """None when the account started no run itself, or when the newest such run got no
        input."""
        inputs = self.manifest.inputs
        kind = self.manifest.name
        if not inputs:
            return
        own_runs = await Run.list_latest_started_by(self.session, [kind], self.account)
        last_run = own_runs.get(kind)
        if not last_run:
            return
        if last_run.input:
            return await get_form_values(self.session, inputs, last_run.input, self.account)
