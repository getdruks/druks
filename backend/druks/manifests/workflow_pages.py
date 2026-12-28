import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pydantic
from croniter import CroniterBadDateError, croniter
from dbos import DBOS
from sqlalchemy import distinct, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry, ui
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.apps.schemas import Operation
from druks.durable import Run
from druks.durable.dbos_state import workflow_status
from druks.durable.enums import RunState
from druks.durable.models import AgentCall
from druks.exceptions import ObjectNotFound
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.user_settings.models import SettingsOverride
from druks.workflows import Workflow

from . import actions, events, folder, pages, schemas, spec, workflow_map


async def list_files(account: Account) -> list[dict]:
    """Each file of ``folder.list_files`` for an admin, and for another account each workflow
    that it can start."""
    if account.is_admin:
        return await asyncio.to_thread(folder.list_files)
    return [
        {"file": None, "workflow": manifest, "state": "loaded"}
        for _, manifest in actions.list_workflow_files()
    ]


def list_names_with_page(account: Account) -> set[str]:
    """The name of each workflow that this process runs and whose page ``account`` can
    open."""
    return {
        workflow.kind
        for workflow in registry.workflow_registry.all()
        if workflow.manifest and (account.is_admin or workflow.manifest.runs.on_demand)
    }


async def list_files_to_fix(session: AsyncSession, account: Account) -> list[dict]:
    """Each file of the folder that an admin has to look at: an invalid file with its
    problems, and the file of a watcher whose event nothing takes."""
    manifests, problems = await asyncio.to_thread(folder.read_folder)
    identities = await asyncio.to_thread(folder.get_identities, problems)
    files = [
        {
            "file": file,
            "kind": kind,
            "title": spec.make_label(name or file.removesuffix(".yaml")),
            "problems": problems[file],
        }
        for file, (kind, name) in identities.items()
    ]
    if any(
        part.kind == "Watcher" and not Path(file).is_absolute() for file, part in manifests.items()
    ):
        parts = await workflow_map.get_workflow_map(session, account)
        files.extend(
            {"file": part.file, "kind": "Watcher", "title": part.title, "problems": []}
            for part in parts.values()
            # A file with a problem is in the list already.
            if part.is_idle and not part.problems
        )
    return [{**file, "at": folder.get_changed_at(file["file"])} for file in files]


# The runs that a workflow's page lists at once.
RUNS_PAGE = 10


async def list_rows(
    session: AsyncSession, account: Account, files: list[dict]
) -> list[schemas.WorkflowRow]:
    """The row of each of ``files`` that names a workflow, with the ``RUNS_PAGE`` newest runs
    that ``account`` may see. A workflow that Druks does not run yet has the schedule of its
    file."""
    manifests = [file["workflow"] for file in files]
    names = [manifest.name for manifest in manifests]
    runs = await Run.list_latest_for_workflows(session, names, account, limit=RUNS_PAGE)
    reconnects = await list_reconnects(session, account, manifests, runs)
    waiting = await session.execute(
        select(Run.kind, Run.id)
        .where(Run.kind.in_(names), Run.needs_answer_from(account))
        .order_by(Run.created_at)
    )
    # A later row of a kind replaces an earlier one, so each kind keeps its newest question.
    questions = dict(waiting.all())
    agents = {agent.slug: agent.name for agent in await Agent.list_for_account(session, account)}
    rows = []
    for file in files:
        manifest = file["workflow"]
        loaded = registry.get_workflow(manifest.name)
        if source := manifest.agent_source:
            agent = f"From {source}"
        else:
            agent = agents.get(manifest.agent, manifest.agent)
        schedule = manifest.runs.on_schedule
        is_paused = False
        if loaded and loaded.every:
            schedule = await loaded.get_schedule(session)
            is_paused = not await loaded.has_enabled_schedule(session)
        rows.append(
            schemas.WorkflowRow.model_validate(
                {
                    "file": file["file"],
                    "state": file["state"],
                    "manifest": manifest.model_dump(by_alias=True, exclude_defaults=True),
                    "schedule": schedule,
                    "is_paused": is_paused,
                    "agent": agent,
                    "reconnect": reconnects.get(manifest.name),
                    "runs": runs.get(manifest.name, []),
                    "question": questions.get(manifest.name),
                }
            )
        )
    return rows


async def list_reconnects(
    session: AsyncSession,
    account: Account,
    manifests: list[spec.Workflow],
    runs: dict[str, list[Run]],
) -> dict[str, dict[str, str]]:
    """The service that ``account`` signs in to again, by the name of the workflow, when the
    newest run of the workflow is of ``account``, failed, and took a revoked sign-in."""
    failed = {
        name: newest.id
        for name, [newest, *_] in runs.items()
        if newest.state == RunState.FAILED and newest.account_id == account.id
    }
    started = await Run.list_inputs(list(failed.values()))
    revoked = {
        secret.id: secret.audience_name
        for secret in await VaultSecret.list_owned_by(session, account.id)
        if not secret.is_live
    }
    titles = {service.slug: service.title for service in registry.service_registry.declared()}
    reconnects = {}
    for manifest in manifests:
        given = started.get(failed.get(manifest.name)) or {}
        for entry in manifest.inputs:
            if entry.type in titles and revoked.get(given.get(entry.name)) == entry.type:
                reconnects.setdefault(
                    manifest.name, {"slug": entry.type, "title": titles[entry.type]}
                )
    return reconnects


async def get_file(account: Account, name: str) -> dict:
    """The file of ``list_files`` that names the workflow ``name``."""
    for file in await list_files(account):
        if file["workflow"].name == name:
            return file
    raise ObjectNotFound("workflow", {"name": name})


async def list_runs_before(
    session: AsyncSession, account: Account, name: str, before: str, limit: int
) -> list[Run]:
    """Up to ``limit`` runs of the workflow ``name`` that ``account`` may see and that came
    before the run ``before``, newest first, in the order of ``list_rows``."""
    cursor = await session.get(Run, before)
    if not cursor or cursor.kind != name:
        raise ObjectNotFound("run", {"id": before})
    runs = await session.scalars(
        select(Run)
        .where(
            Run.kind == name,
            Run.is_visible_to(account),
            tuple_(Run.created_at, Run.id) < (cursor.created_at, cursor.id),
        )
        .order_by(Run.created_at.desc(), Run.id.desc())
        .limit(limit)
    )
    return list(runs)


async def describe_runs(
    session: AsyncSession, manifest: spec.Workflow, runs: list[schemas.WorkflowRun]
) -> dict:
    """What the page shows of each of ``runs`` beside its state, by the id of the run: its
    first input, its result, its current step, and its cost."""
    run_ids = [run.id for run in runs]
    given = {}
    if manifest.inputs:
        started = await Run.list_inputs(run_ids)
        # The run of a schedule starts with no input.
        given = {run_id: values for run_id, values in started.items() if values}
    return {
        "inputs": list_first_inputs(manifest, given),
        "results": await list_results(manifest, runs),
        "current_steps": await list_current_steps(manifest, runs),
        "costs": await AgentCall.list_costs(session, run_ids),
    }


async def get_runs(
    session: AsyncSession, account: Account, name: str, before: str
) -> schemas.WorkflowRunPage:
    """The page of the runs of the workflow ``name`` that came before the run ``before``."""
    manifest = (await get_file(account, name))["workflow"]
    found = await list_runs_before(session, account, name, before, RUNS_PAGE + 1)
    runs = [schemas.WorkflowRun.model_validate(run) for run in found[:RUNS_PAGE]]
    return schemas.WorkflowRunPage(
        runs=runs,
        **await describe_runs(session, manifest, runs),
        next_cursor=runs[-1].id if len(found) > RUNS_PAGE else None,
    )


async def get_workflow(
    session: AsyncSession, account: Account, name: str
) -> schemas.WorkflowDetail:
    """The workflow ``name`` of ``list_files``."""
    file = await get_file(account, name)
    manifest = file["workflow"]
    is_loaded = bool(registry.get_workflow(name))
    [row] = await list_rows(session, account, [file])
    start = None
    operations = []
    if is_loaded and manifest.runs.on_demand:
        [card] = await pages.get_workflow_cards(module=None, workflows=[manifest], records={})
        start = ui.Page("Start it", blocks=card.blocks)
        operations = [
            Operation(
                id=actions.get_start_operation(manifest),
                method="POST",
                path=f"/api/workflows/{name}/start",
            )
        ]
    titles = {service.slug: service.title for service in registry.service_registry.declared()}
    own_runs = await Run.list_latest_started_by(session, [name], account)
    last_inputs = None
    if manifest.inputs and (last_run := own_runs.get(name)):
        started = await Run.list_inputs([last_run.id])
        # The run of a schedule starts with no input.
        if values := started.get(last_run.id):
            last_inputs = await get_form_values(manifest, values, account)
    next_cursor = None
    if len(row.runs) == RUNS_PAGE:
        older = await list_runs_before(session, account, name, row.runs[-1].id, 1)
        next_cursor = row.runs[-1].id if older else None
    changed_at = None
    if file["file"]:
        changed_at = folder.get_changed_at(file["file"])
    next_runs = []
    # Druks runs no schedule of a file that it has not loaded.
    if row.schedule and is_loaded and not row.is_paused:
        next_runs = list_next_runs(row.schedule)
    return schemas.WorkflowDetail(
        **dict(row),
        **await get_week(session, account, name),
        start=start,
        operations=operations,
        sign_ins={
            entry.type: titles[entry.type] for entry in manifest.inputs if entry.type in titles
        },
        last_inputs=last_inputs,
        **await describe_runs(session, manifest, row.runs),
        next_cursor=next_cursor,
        step_files=await asyncio.to_thread(folder.list_step_files, manifest),
        changed_at=changed_at,
        next_runs=next_runs,
        timezone=get_settings().timezone,
    )


def list_next_runs(schedule: str, limit: int = 3) -> list[datetime]:
    """The next times of the cron ``schedule``, or none for a date that never comes."""
    now = datetime.now(ZoneInfo(get_settings().timezone))
    times = croniter(schedule, now, second_at_beginning=True)
    with contextlib.suppress(CroniterBadDateError):
        return [times.get_next(datetime) for _ in range(limit)]
    return []


async def list_latest_polls(
    session: AsyncSession, names: list[str]
) -> dict[str, schemas.WatcherPoll]:
    """The result of each watcher across the sign-ins of the two newest ticks that have
    a result: a failure on one sign-in stays until a poll on that sign-in succeeds. Two
    ticks, because the other polls of the newest one can still run. A tick that polled
    nothing counts for none. A sign-in that the watcher polls no more has no part in it.
    The admin gets no sign-in and no workflow id."""
    tick = workflow_status.alias()
    polls = (
        select(
            Run.kind,
            Run.id,
            Run.created_at,
            (Run.state == RunState.FAILED).label("is_failed"),
            Run.failure,
            Run.failure_code,
            Run.updated_at.label("updated_at"),
            workflow_status.c.attributes["subject_id"].as_string().label("subject"),
            func.dense_rank()
            .over(
                partition_by=Run.kind,
                order_by=(tick.c.created_at.desc(), tick.c.workflow_uuid.desc()),
            )
            .label("tick"),
        )
        .join(workflow_status, workflow_status.c.workflow_uuid == Run.id)
        .join(tick, tick.c.workflow_uuid == workflow_status.c.parent_workflow_id)
        .where(Run.kind.in_(names), Run.state.in_((RunState.FINISHED, RunState.FAILED)))
        .subquery()
    )
    latest = (
        select(polls)
        .where(polls.c.tick <= 2)
        .distinct(polls.c.kind, polls.c.subject)
        .order_by(polls.c.kind, polls.c.subject, polls.c.created_at.desc(), polls.c.id.desc())
        .subquery()
    )
    poll = latest.c
    results = (
        select(latest)
        .distinct(poll.kind)
        .order_by(poll.kind, poll.is_failed.desc(), poll.updated_at.desc(), poll.id.desc())
    )
    return {
        row.kind: schemas.WatcherPoll.model_validate(row) for row in await session.execute(results)
    }


async def list_watchers(
    session: AsyncSession, manifests: dict[str, spec.Manifest]
) -> list[schemas.WatcherRow]:
    """Each watcher of ``manifests``, and each watcher that Druks polls until its next
    start although ``manifests`` has it no more, so that an admin can pause it."""
    installed = events.list_events(manifests).items()
    targets = workflow_map.list_event_targets(manifests)
    loaded = {
        workflow.kind: workflow for workflow in registry.workflow_registry.all() if workflow.watcher
    }
    names = {choice.watcher.name for _, choice in installed if choice.watcher}
    removed = {name: workflow.watcher for name, workflow in loaded.items() if name not in names}
    polled = [
        (event, choice)
        for event, choice in [*installed, *events.list_events(removed).items()]
        if choice.watcher
    ]
    polls = await list_latest_polls(session, list(loaded))
    keys = [
        f"workflow:{name}:{field}" for name in loaded for field in ("schedule", "schedule_enabled")
    ]
    settings = await session.execute(
        select(SettingsOverride, Account.username)
        .outerjoin(Account, Account.id == SettingsOverride.updated_by_account_id)
        .where(SettingsOverride.key.in_(keys))
    )
    authors = {setting: username for setting, username in settings}
    overrides = {setting.key: setting for setting in authors}

    rows = []
    for event, choice in polled:
        name = choice.watcher.name
        row = {
            "name": name,
            "file": choice.watcher.file,
            "state": "new",
            "label": choice.label or event,
            "service": choice.service,
            "schedule": choice.schedule,
            "targets": targets.get(event, []),
            "latest_poll": polls.get(name),
        }
        if workflow := loaded.get(name):
            row["state"] = "loaded"
            row["schedule"] = await workflow.get_schedule(session, overrides=overrides)
            if await workflow.has_enabled_schedule(session, overrides=overrides):
                row["next_poll_at"] = next(iter(list_next_runs(row["schedule"], limit=1)), None)
            else:
                pause = overrides[f"workflow:{name}:schedule_enabled"]
                row["is_paused"] = True
                row["paused_by"] = authors[pause]
                row["paused_at"] = pause.updated_at
        if name in removed:
            row["state"] = "removed"
            row["file"] = None
        rows.append(schemas.WatcherRow.model_validate(row))
    return rows


async def get_week(session: AsyncSession, account: Account, name: str) -> dict[str, int | float]:
    """The runs of the last 7 days that ``account`` may see: how many, what they cost, and
    how many people they are of."""
    week = await session.execute(
        select(
            func.count(distinct(Run.id)).label("week_runs"),
            func.coalesce(func.sum(AgentCall.cost_usd), 0.0).label("week_cost"),
            func.count(distinct(Run.account_id)).label("week_people"),
        )
        .select_from(Run)
        .outerjoin(AgentCall, AgentCall.run_id == Run.id)
        .where(
            Run.kind == name,
            Run.created_at >= datetime.now(UTC) - timedelta(days=7),
            Run.is_visible_to(account),
        )
    )
    return dict(week.mappings().one())


def list_first_inputs(
    manifest: spec.Workflow, given: dict[str, dict]
) -> dict[str, pydantic.JsonValue]:
    """The value of the first input of each run of ``given``, by the id of the run. An input
    with ``fields`` and a sign-in, whose value is a vault id, name no run."""
    services = {service.slug for service in registry.service_registry.declared()}
    return {
        run_id: values[first.name]
        for first in manifest.inputs[:1]
        if not first.fields and first.type not in services
        for run_id, values in given.items()
        if first.name in values
    }


async def get_form_values(
    manifest: spec.Workflow, given: dict, account: Account
) -> dict[str, pydantic.JsonValue]:
    """The inputs ``given`` of a run as the form that starts the workflow takes them. The form
    takes the login of a sign-in, and the run holds its vault id."""
    services = {service.slug: service for service in registry.service_registry.declared()}
    values = {entry.name: given.get(entry.name) for entry in manifest.inputs}
    for entry in manifest.inputs:
        if entry.type in services:
            connections = await services[entry.type].list_for_account(account)
            logins = {connection.id: connection.login or None for connection in connections}
            values[entry.name] = logins.get(values[entry.name])
    return values


def first_line(text: str) -> str | None:
    return text.strip().partition("\n")[0].lstrip("# ").strip("*` ") or None


def list_text_outputs(manifest: spec.Workflow) -> list[str]:
    typed = {
        output.name: output
        for holder in [*manifest.steps, *manifest.instructions, manifest]
        for output in holder.outputs
        if output.is_typed
    }
    return [
        output.name
        for output in manifest.outputs
        if output.name in typed
        and typed[output.name].type in ("text", "markdown")
        and not typed[output.name].many
    ]


async def list_results(manifest: spec.Workflow, runs: list[schemas.WorkflowRun]) -> dict[str, str]:
    """The first line of the first text output of each finished run, by the id of the run."""
    names = list_text_outputs(manifest)
    finished = [run.id for run in runs if run.state == RunState.FINISHED]
    results = {}
    if names and finished:
        for run_id, output in (await Run.list_outputs(finished)).items():
            texts = [output[name].strip() for name in names if output.get(name)]
            if texts and (line := first_line(texts[0])):
                results[run_id] = line
    return results


async def list_texts(workflow: type[Workflow], run_id: str) -> dict[str, str]:
    """The text answers of the steps of a run of ``workflow``, a workflow of a manifest file,
    by name, as ``spec.list_text_answers`` names them. After a request for changes, a text
    that the new answer of its step leaves out is none of them."""
    names = workflow.text_answers
    answers = {}
    if names and workflow._box_file:
        # A checkpoint of the apps box holds the operation, with its name in the box.
        for checkpoint in await DBOS.list_workflow_steps_async(run_id):
            match checkpoint["output"]:
                case {
                    "op": "step",
                    "name": str(name),
                    "result": {"answer": dict(answer)} as write,
                } if name.endswith((".write", ".left_out")):
                    answers |= dict.fromkeys(write.get("left_out", [])) | answer
    elif names:
        writes = {
            f"{workflow.kind}.step.{step.name}.{part}"
            for step in workflow.manifest.steps
            for part in ("write", "left_out")
        }
        # DBOS lists the checkpoints in the order of the run.
        for checkpoint in await DBOS.list_workflow_steps_async(run_id):
            if checkpoint["function_name"] in writes and checkpoint["output"]:
                # A write of a ``remove`` step or of an older run holds no ``left_out``.
                left_out = checkpoint["output"].get("left_out", [])
                answers |= dict.fromkeys(left_out) | checkpoint["output"]["answer"]
    return {name: answers[name] for name in names if answers.get(name)}


async def list_current_steps(
    manifest: spec.Workflow, runs: list[schemas.WorkflowRun]
) -> dict[str, str]:
    """The step that each running run is at, by the id of the run, when its checkpoints say
    so. An agent or another workflow answers a step between the checkpoints ``read`` and
    ``write``, so a ``read`` with no ``write`` after it is the step of the run. A step with
    a script has no checkpoint before its end, so a run in such a step has no entry."""
    current_steps = {}
    for run in runs:
        if run.state == RunState.RUNNING:
            checkpoints = await DBOS.list_workflow_steps_async(run.id)
            # The last place of each checkpoint, because a step runs again after a request
            # for changes. The read of a step that ``needs`` skip gives nothing.
            last_places = {
                checkpoint["function_name"]: place
                for place, checkpoint in enumerate(checkpoints, 1)
                if checkpoint["output"] or checkpoint["function_name"].endswith(".write")
            }
            for step in manifest.steps:
                checkpoint = f"{manifest.name}.step.{step.name}"
                last_read = last_places.get(f"{checkpoint}.read", 0)
                is_open = last_read > last_places.get(f"{checkpoint}.write", 0)
                # An ``ask`` step has no write, and its run is parked, not running.
                if is_open and not step.ask:
                    current_steps[run.id] = step.name
    return current_steps
