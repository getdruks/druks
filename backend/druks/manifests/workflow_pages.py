import bisect
import contextlib
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pydantic
from croniter import CroniterBadDateError, croniter
from dbos import DBOS, StepInfo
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

from . import actions, constants, pages, schemas, spec, workflow_map
from .enums import FileState
from .folder import ManifestFile


async def list_files(account: Account) -> list[ManifestFile]:
    """Each Workflow file that an admin can see: each one that Druks can read, and each
    workflow that this process runs. For another account, each workflow that it can start,
    with no file."""
    if account.is_admin:
        files = await ManifestFile.check_all()
        return [file for file in files if file.kind == "Workflow" and file.shown_manifest]
    return [
        ManifestFile(
            kind=manifest.kind, name=manifest.name, loaded=manifest, state=FileState.LOADED
        )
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


async def list_files_to_fix(session: AsyncSession, account: Account) -> list[ManifestFile]:
    """Each file of the folder that an admin has to look at: a file with a problem, and the
    file of a watcher whose event nothing takes."""
    files = await ManifestFile.check_all()
    idle = set()
    if any(file.kind == "Watcher" and file.file_name for file in files):
        parts = await workflow_map.get_workflow_map(session, account)
        idle = {part.file for part in parts.values() if part.is_idle}
    to_fix = [
        file for file in files if file.file_name and (file.problems or file.file_name in idle)
    ]
    return to_fix + await Agent.list_files_to_fix(session)


# The runs that a workflow's page lists at once.
RUNS_PAGE = 10


async def list_rows(
    session: AsyncSession, account: Account, files: list[ManifestFile]
) -> list[schemas.WorkflowRow]:
    """The row of each of ``files``, with the ``RUNS_PAGE`` newest runs that ``account`` may
    see. A workflow that Druks does not run yet has the schedule of its file."""
    manifests = [file.shown_manifest for file in files]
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
    agents = {
        agent.slug: spec.without_group(agent.name)
        for agent in await Agent.list_for_account(session, account)
    }
    rows = []
    for file in files:
        manifest = file.shown_manifest
        loaded = registry.get_workflow(manifest.name)
        if source := manifest.agent_source_label:
            agent = f"From {source}"
        else:
            agent = agents.get(manifest.agent) or (
                spec.make_label(manifest.agent) if manifest.agent else None
            )
        schedule = manifest.runs.on_schedule
        is_paused = False
        if loaded and loaded.every:
            schedule = await loaded.get_schedule(session)
            is_paused = not await loaded.has_enabled_schedule(session)
        rows.append(
            schemas.WorkflowRow.model_validate(
                {
                    "file": file.file_name,
                    "state": file.state,
                    "problems": file.problems,
                    "manifest": manifest.model_dump(by_alias=True, exclude_defaults=True),
                    "schedule": schedule,
                    "is_paused": is_paused,
                    "agent": agent,
                    "agent_missing": bool(
                        manifest.agent
                        and not manifest.agent_source_label
                        and manifest.agent not in agents
                    ),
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
    services = registry.service_registry.list_sign_in_services()
    reconnects = {}
    for manifest in manifests:
        given = started.get(failed.get(manifest.name)) or {}
        for entry in manifest.inputs:
            if entry.type in services and revoked.get(given.get(entry.name)) == entry.type:
                reconnects.setdefault(
                    manifest.name, {"slug": entry.type, "title": services[entry.type].title}
                )
    return reconnects


async def get_file(account: Account, name: str) -> ManifestFile:
    """The file of ``list_files`` that names the workflow ``name``. When two files name it,
    the one with a problem, because that is the file to change."""
    files = [file for file in await list_files(account) if file.name == name]
    if not files:
        raise ObjectNotFound("workflow", {"name": name})
    return next((file for file in files if file.problems), files[0])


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


async def get_run_details(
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
        "results": await list_results(manifest, runs, manifest.instructions),
        "current_steps": await list_current_steps(manifest, runs),
        "costs": await AgentCall.list_costs(session, run_ids),
    }


async def get_runs(
    session: AsyncSession, account: Account, name: str, before: str
) -> schemas.WorkflowRunPage:
    """The page of the runs of the workflow ``name`` that came before the run ``before``."""
    manifest = (await get_file(account, name)).shown_manifest
    found = await list_runs_before(session, account, name, before, RUNS_PAGE + 1)
    runs = [schemas.WorkflowRun.model_validate(run) for run in found[:RUNS_PAGE]]
    return schemas.WorkflowRunPage(
        runs=runs,
        **await get_run_details(session, manifest, runs),
        next_cursor=runs[-1].id if len(found) > RUNS_PAGE else None,
    )


async def get_workflow(
    session: AsyncSession, account: Account, name: str
) -> schemas.WorkflowDetail:
    """The workflow ``name`` of ``list_files``."""
    file = await get_file(account, name)
    manifest = file.shown_manifest
    [row] = await list_rows(session, account, [file])
    start = None
    operations = []
    sign_in_services = registry.service_registry.list_sign_in_services()
    if file.loaded and manifest.runs.on_demand:
        # A Workflow file has no app, so it has no module and no records.
        entries = actions.list_start_entries(manifest, records={})
        if pages.holds_rows_in_a_row(entries, {}):
            block = ui.Text("Start it from Chat. A form cannot hold its inputs.")
        else:
            fields = [
                await pages.get_form_field(
                    module=None, entry=entry, records={}, services=sign_in_services
                )
                for entry in entries
            ]
            action = ui.Action(
                label=manifest.get_start_label(), operation=actions.get_start_operation(manifest)
            )
            block = ui.Form(fields=fields, action=action)
        start = ui.Page(manifest.get_label(), blocks=[block])
        operations = [
            Operation(
                id=actions.get_start_operation(manifest),
                method="POST",
                path=f"/api/workflows/{name}/start",
            )
        ]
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
    next_runs = []
    # Druks runs no schedule of a file that it has not loaded.
    if row.schedule and file.loaded and not row.is_paused:
        next_runs = list_next_runs(row.schedule)
    questions = await session.scalars(
        select(Run.id)
        .where(Run.kind == name, Run.needs_answer_from(account))
        .order_by(Run.created_at.desc(), Run.id.desc())
    )
    return schemas.WorkflowDetail(
        questions=list(questions),
        run_count=await session.scalar(
            select(func.count())
            .select_from(Run)
            .where(Run.kind == name, Run.is_visible_to(account))
        ),
        **dict(row),
        **await get_week(session, account, name),
        start=start,
        operations=operations,
        sign_ins={
            entry.type: sign_in_services[entry.type].title
            for entry in manifest.inputs
            if entry.type in sign_in_services
        },
        last_inputs=last_inputs,
        **await get_run_details(session, manifest, row.runs),
        next_cursor=next_cursor,
        step_files=await file.list_step_files(),
        changed_at=file.changed_at,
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


async def list_watchers(session: AsyncSession) -> list[schemas.WatcherRow]:
    """Each watcher of the folder and of the services, and each watcher that Druks polls until
    its next start although it has no file now, so that an admin can pause it."""
    files = await ManifestFile.check_all()
    targets = workflow_map.list_event_targets(files)
    loaded = [file.name for file in files if file.kind == "Watcher" and file.loaded]
    polls = await list_latest_polls(session, loaded)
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
    services = {service.slug: service for service in registry.service_registry.declared()}

    rows = []
    for file in files:
        # The file says what the watcher polls after the next start. A file that Druks cannot
        # read says nothing, so its row shows the watcher that Druks polls now.
        manifest = file.manifest or file.loaded
        if not manifest or manifest.kind != "Watcher":
            continue
        event = manifest.emits.name
        service = services.get(manifest.watches)
        row = {
            "name": file.name,
            "file": file.file_name,
            "state": file.state,
            "problems": file.problems,
            "label": manifest.emits.label or event,
            "service": service.title if service else spec.make_label(manifest.watches),
            "schedule": manifest.runs.on_schedule,
            "targets": targets.get(event, []),
            "latest_poll": polls.get(file.name),
        }
        if file.loaded:
            workflow = registry.get_workflow(file.name)
            row["schedule"] = await workflow.get_schedule(session, overrides=overrides)
            if await workflow.has_enabled_schedule(session, overrides=overrides):
                row["next_poll_at"] = next(iter(list_next_runs(row["schedule"], limit=1)), None)
            else:
                pause = overrides[f"workflow:{file.name}:schedule_enabled"]
                row["is_paused"] = True
                row["paused_by"] = authors[pause]
                row["paused_at"] = pause.updated_at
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
    with ``fields``, a sign-in, whose value is a vault id, and an account at a provider,
    whose value is its ID, name no run."""
    services = {service.slug for service in registry.service_registry.declared()}
    return {
        run_id: spec.choice_label(values[first.name])
        if first.choices and not first.many and values[first.name]
        else values[first.name]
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
    services = registry.service_registry.list_sign_in_services()
    values = {entry.name: given.get(entry.name) for entry in manifest.inputs}
    for entry in manifest.inputs:
        if entry.type in services:
            connections = await services[entry.type].list_for_account(account)
            logins = {connection.id: connection.login or None for connection in connections}
            values[entry.name] = logins.get(values[entry.name])
    return values


async def get_run_context(
    session: AsyncSession, workflow: type[Workflow], run: Run, account: Account
) -> dict:
    """Show declared inputs and only answers visible to this reader."""
    manifest = workflow.manifest
    inputs = {}
    if manifest.inputs and (given := (await Run.list_inputs([run.id])).get(run.id)):
        inputs = await get_form_values(manifest, given, account)
    answers = {}
    if any(step.ask for step in manifest.steps):
        history = Run.select_answers(account, [run.kind], before=None, limit=None)
        for event in await session.execute(history.where(Run.id == run.id)):
            ask = event.ask
            step = pages.question_step(manifest, ask)
            if not step:
                continue
            replies = event.answers or {}
            answers.setdefault(step.name, []).append(
                {
                    "label": ask.get("label"),
                    "items": [
                        [item["prompt"], replies.get(item["id"])]
                        for item in ask.get("questions", [])
                    ],
                    "action": event.action,
                    "approval": bool(ask.get("approves")),
                    "note": event.note,
                    "username": event.username,
                    "time": event.done_at,
                }
            )
    entries = [*workflow.givers, *manifest.inputs]
    return {
        "inputs": inputs,
        "can_start": not workflow.app and manifest.runs.on_demand,
        "labels": {entry.name: entry.get_label() for entry in entries},
        "choices": {
            entry.name: {choice: spec.choice_label(choice) for choice in entry.choices}
            for entry in entries
            if entry.choices
        },
        "conditions": {step.name: step.when for step in manifest.steps if step.when},
        "answers": answers,
    }


def first_line(text: str) -> str | None:
    return text.strip().partition("\n")[0].lstrip("# ").strip("*` ") or None


def list_text_outputs(
    manifest: spec.WorkflowPart, instructions: list[spec.Instruction]
) -> list[str]:
    typed = {
        output.name: output
        for holder in [*manifest.steps, *instructions, manifest]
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


async def list_results(
    manifest: spec.WorkflowPart,
    runs: list[schemas.WorkflowRun] | list[Run],
    instructions: list[spec.Instruction],
) -> dict[str, str]:
    """The first line of the first text output of each finished run, by the id of the run."""
    names = list_text_outputs(manifest, instructions)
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
    that the new answer of its step leaves out is none of them. A text that fills a hidden
    field of the record is none of them either."""
    names = workflow.text_answers
    record = workflow.records.get(workflow.manifest.record)
    answers = {}
    if names:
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
    if record:
        answers = record.drop_hidden_fields(answers, workflow.records)
    return {name: answers[name] for name in names if answers.get(name)}


def read_steps(
    prefix: str, steps: list[spec.WorkflowStep], checkpoints: list[StepInfo]
) -> dict[str, dict]:
    """What ``checkpoints``, the checkpoints of a run in its order, say of each of ``steps``
    that the run began, by the name of the step. ``prefix`` starts the name of each
    checkpoint of a step. ``started_at`` is the time of the first checkpoint of the step, in
    milliseconds. ``end`` is "finished" or "skipped" for a step that ended, and None
    for a step that the run did not end. ``gave`` holds each value that the step wrote,
    and ``tries`` what each try of a ``repeat`` step gave. ``runs`` holds the id of each run
    that a ``uses`` step started, and ``refused`` each start of ``forEach`` that Druks
    refused. A retry copies the checkpoints with the runs that it uses now, so the ids are
    those of the run itself.

    After a request for changes, the run does the steps from the named step again. What
    these steps did before is none of it. A step that ``steps`` does not name has no entry."""
    by_name = {step.name: step for step in steps}
    names = list(by_name)
    began = {}
    current = None
    for checkpoint in checkpoints:
        function_name = checkpoint["function_name"]
        output = checkpoint["output"]
        step = by_name.get(current)
        if function_name == "changes.requested" and step and step.request_changes in names:
            for name in names[names.index(step.request_changes) :]:
                began.pop(name, None)
            current = None
        elif function_name == "run.running" and step and step.ask:
            # The run goes on after the answer of the person.
            began[current]["end"] = "finished"
        elif function_name.startswith(prefix):
            name, _, part = function_name.removeprefix(prefix).partition(".")
            if name in by_name:
                current = name
                facts = began.setdefault(
                    name,
                    {
                        "started_at": checkpoint["started_at_epoch_ms"],
                        "end": None,
                        "gave": {},
                        "tries": [],
                        "runs": [],
                        "refused": [],
                    },
                )
                # A step with a script has no checkpoint before its end. Each other step
                # starts with a read, which gives nothing for a step that 'needs', 'when'
                # or 'actor' skip. An empty list of 'forEach' is a read that ran.
                # ast-grep-ignore: rule-2
                if part in ("", "read", "actor") and output is None and not checkpoint["error"]:
                    facts["end"] = "skipped"
                elif part == "write" and output:
                    facts["gave"] |= output["answer"]
                    if "is_ready" in output:
                        facts["tries"].append(output["answer"])
                    # A 'repeat' step goes on until its condition holds.
                    if output.get("is_ready", True):
                        facts["end"] = "finished"
                elif part == "for_each" and output:
                    # The last pass holds the starts that Druks still refuses.
                    facts["refused"] = [start for start in output["starts"] if "reason" in start]
        elif (
            step
            and function_name == step.uses
            and checkpoint["child_workflow_id"]
            and not began[current]["end"]
        ):
            # DBOS names the checkpoint of a start after the workflow that it starts.
            began[current]["runs"].append(checkpoint["child_workflow_id"])
    return began


def find_step_at(steps: list[spec.WorkflowStep], began: dict[str, dict]) -> str | None:
    """The name of the step that a run is at, from ``began``, which ``read_steps`` gave: the
    step that the run began and did not end, or else the first step that it did not begin.
    None when the run ended each step."""
    open_names = [step.name for step in steps if not began.get(step.name, {}).get("end")]
    return next((name for name in open_names if name in began), next(iter(open_names), None))


async def list_current_steps(
    manifest: spec.Workflow, runs: list[schemas.WorkflowRun]
) -> dict[str, str]:
    """The step that each running run is at, by the id of the run. A run that ended each
    step has no entry."""
    current_steps = {}
    for run in runs:
        if run.state == RunState.RUNNING:
            began = read_steps(
                f"{manifest.name}.step.",
                manifest.steps,
                await DBOS.list_workflow_steps_async(run.id),
            )
            if name := find_step_at(manifest.steps, began):
                current_steps[run.id] = name
    return current_steps


async def list_steps(
    session: AsyncSession, workflow: type[Workflow], run: Run, account: Account
) -> list[schemas.RunStep]:
    """The steps of ``run``, a run of ``workflow``, a workflow of a manifest file, in the
    order of the file. The checkpoints of the run say what each step did, as ``read_steps``
    reads them. Each step that the run ended is finished or skipped. The step that the run
    is at takes its state from the state of the run. Each other step is not reached. The
    step where a run failed holds the failure of the run.

    ``run`` holds its agent calls. A call goes to the step whose checkpoint started last
    before the call. The time of a call has no part of a second, so a call that starts in
    the second in which the next step starts goes to that step. After a request for changes,
    a call that a step made before the run does it again is none of its calls. A run that a
    step started gives its id and its state only when ``account`` can see it. The item of
    ``forEach`` is a value of ``run``, so it stays. No step shows what it gave to a hidden
    field of the record."""
    record = workflow.records.get(workflow.manifest.record)
    prefix = f"{workflow.kind}.step."
    checkpoints = await DBOS.list_workflow_steps_async(run.id)
    began = read_steps(prefix, workflow.manifest.steps, checkpoints)
    own = [
        checkpoint for checkpoint in checkpoints if checkpoint["function_name"].startswith(prefix)
    ]
    times = [checkpoint["started_at_epoch_ms"] // 1000 for checkpoint in own]
    calls = {}
    for call in run.agent_calls:
        if place := bisect.bisect_right(times, call.created_at.timestamp()):
            checkpoint = own[place - 1]
            name = checkpoint["function_name"].removeprefix(prefix).partition(".")[0]
            if name in began and checkpoint["started_at_epoch_ms"] >= began[name]["started_at"]:
                calls.setdefault(name, []).append(call.id)
    started = [run_id for facts in began.values() for run_id in facts["runs"]]
    states = {}
    if started:
        visible = await session.execute(
            select(Run.id, Run.state).where(Run.id.in_(started), Run.is_visible_to(account))
        )
        states = dict(visible.all())
    # A run whose DBOS row is deleted has no input.
    given = await Run.list_inputs(started)
    step_at = find_step_at(workflow.manifest.steps, began)
    listed = []
    for step in workflow.manifest.steps:
        facts = began.get(step.name)
        state = "not_reached"
        if facts and facts["end"]:
            state = facts["end"]
        elif step.name == step_at:
            states_at_step = constants.BEGUN_STEP_STATES if facts else constants.STEP_STATES
            state = states_at_step.get(run.state, state)
        shown = {}
        if facts:
            item_name = next(iter(step.for_each), None)
            gave, tries = facts["gave"], facts["tries"]
            if record:
                gave = record.drop_hidden_fields(gave, workflow.records)
                tries = [record.drop_hidden_fields(each, workflow.records) for each in tries]
            shown = {
                "gave": gave,
                "tries": tries,
                "runs": [
                    schemas.StartedRun(
                        item=given.get(run_id, {}).get(item_name),
                        run=run_id if run_id in states else None,
                        state=states.get(run_id),
                    )
                    for run_id in facts["runs"]
                ]
                + [
                    schemas.StartedRun(item=start["inputs"].get(item_name), reason=start["reason"])
                    for start in facts["refused"]
                ],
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
