"""The Workflows page, the page of a workflow, and the Watchers page."""

import contextlib
from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry, ui
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.apps.schemas import Operation
from druks.durable import Run
from druks.durable.dbos_state import workflow_status
from druks.durable.enums import RunState
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.user_settings.models import SettingsOverride

from . import actions, check, schemas, spec
from .enums import FileState
from .exceptions import ManifestError

# ast-grep-ignore: R21 -- ``files`` is the name of the files of a folder here.
from .files import ManifestFile, UntypedFile, WatcherFile, WorkflowFile
from .folder import ManifestFolder
from .forms import FormFields
from .runs import RUNS_PAGE, WorkflowRuns
from .workflow_map import WorkflowMap


async def list_files_to_fix(session: AsyncSession, account: Account) -> list[ManifestFile]:
    """Each file of the folder that an admin has to look at: a file with a problem, and the
    file of a watcher whose event nothing takes."""
    folder = await ManifestFolder.check_all()
    idle = set()
    if any(file.file_name for file in folder.list_files(WatcherFile)):
        parts = await WorkflowMap(folder).list_parts(session, account)
        idle = {part.file for part in parts.values() if part.is_idle}
    to_fix = [
        file
        for file in folder.files
        if file.file_name and (file.refusals or file.file_name in idle)
    ]
    return to_fix + await Agent.list_files_to_fix(session)


async def check_file(text: str, file_name: str | None) -> schemas.WorkflowCheck:
    """What the editor shows of ``text``, as the text of the file ``file_name`` or of a new
    file."""
    file = await ManifestFolder.get(file_name) if file_name else UntypedFile()
    folder = await ManifestFolder.read(follows_links=True, beside=file)
    try:
        checked = await folder.check_text(file, text)
    except ManifestError as error:
        problems = ManifestFile(text=text).locate(error.refusals)
        return schemas.WorkflowCheck.model_validate(
            {"problems": problems, "manifest": None, "step_files": []}
        )
    manifests = spec.ManifestSet({checked.path: checked.manifest})
    return schemas.WorkflowCheck.model_validate(
        {
            "problems": [],
            "manifest": checked.manifest.model_dump(by_alias=True, exclude_defaults=True),
            "step_files": checked.list_step_files(folder.step_names),
            "timezone": get_settings().timezone,
            "replaced_watchers": [
                watcher.name
                for watcher in check.read_service_watchers(spec.ManifestSet())
                if watcher.is_replaced_in(manifests)
            ],
        }
    )


def list_next_runs(schedule: str, limit: int = 3) -> list[datetime]:
    """The next times of the cron ``schedule``, or none for a date that never comes."""
    now = datetime.now(ZoneInfo(get_settings().timezone))
    times = croniter(schedule, now, second_at_beginning=True)
    with contextlib.suppress(CroniterBadDateError):
        return [times.get_next(datetime) for _ in range(limit)]
    return []


class WorkflowReads:
    """The Workflow files as ``account`` sees them. The Workflows page, the page of a workflow
    and the Inbox ask the same questions here."""

    def __init__(self, session: AsyncSession, account: Account) -> None:
        self.session = session
        self.account = account

    @property
    def names_with_page(self) -> set[str]:
        """The name of each workflow that this process runs and whose page the account can
        open."""
        return {
            workflow.kind
            for workflow in registry.workflow_registry.all()
            if workflow.manifest and (self.account.is_admin or workflow.manifest.runs.on_demand)
        }

    async def read_folder(self) -> ManifestFolder:
        """The files that the account can see: for an admin, those of
        ``ManifestFolder.check_all``. For another account, each workflow that it can start,
        with no file."""
        if self.account.is_admin:
            return await ManifestFolder.check_all()
        return ManifestFolder(
            [
                WorkflowFile(name=manifest.name, loaded=manifest, state=FileState.LOADED)
                for _, manifest in actions.list_workflow_files()
            ]
        )

    async def list_rows(self, files: Sequence[WorkflowFile]) -> list[schemas.WorkflowRow]:
        """The row of each of ``files``, with the ``RUNS_PAGE`` newest runs that the account
        may see. A workflow that Druks does not run yet has the schedule of its file."""
        session = self.session
        manifests = [file.shown_manifest for file in files]
        names = [manifest.name for manifest in manifests]
        runs = await Run.list_latest_for_workflows(session, names, self.account, limit=RUNS_PAGE)
        reconnects = await self.list_reconnects(manifests, runs)
        waiting = await session.execute(
            select(Run.kind, Run.id)
            .where(Run.kind.in_(names), Run.needs_answer_from(self.account))
            .order_by(Run.created_at)
        )
        # A later row of a kind replaces an earlier one, so each kind keeps its newest
        # question.
        questions = dict(waiting.all())
        agents = {
            agent.slug: agent.name for agent in await Agent.list_for_account(session, self.account)
        }
        rows = []
        for file in files:
            manifest = file.shown_manifest
            loaded = registry.get_workflow(manifest.name)
            source = manifest.agent_source_label
            agent = None
            if source:
                agent = f"From {source}"
            elif manifest.agent:
                agent = agents.get(manifest.agent, spec.make_label(manifest.agent))
            is_agent_missing = manifest.agent not in agents and not source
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
                        "agent_missing": bool(manifest.agent) and is_agent_missing,
                        "reconnect": reconnects.get(manifest.name),
                        "runs": runs.get(manifest.name, []),
                        "question": questions.get(manifest.name),
                    }
                )
            )
        return rows

    async def list_reconnects(
        self, manifests: Sequence[spec.Workflow], runs: dict[str, list[Run]]
    ) -> dict[str, dict[str, str]]:
        """The service that the account signs in to again, by the name of the workflow, when
        the newest run of the workflow is of the account, failed, and took a revoked
        sign-in."""
        failed = {
            name: newest.id
            for name, [newest, *_] in runs.items()
            if newest.state == RunState.FAILED and newest.account_id == self.account.id
        }
        started = await Run.list_inputs(list(failed.values()))
        revoked = {
            secret.id: secret.audience_name
            for secret in await VaultSecret.list_owned_by(self.session, self.account.id)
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


class WorkflowPage(WorkflowReads):
    """The page of the workflow ``name`` of a Workflow file, as ``account`` sees it."""

    def __init__(self, session: AsyncSession, account: Account, name: str) -> None:
        super().__init__(session, account)
        self.name = name

    async def read_runs(self, before: str) -> schemas.WorkflowRunPage:
        """The page of the runs of the workflow that came before the run ``before``."""
        # What this process runs says it with no read of the folder.
        if self.name in self.names_with_page:
            manifest = registry.workflow_registry.get(self.name).manifest
        else:
            manifest = (await self.read_folder()).get_workflow(self.name).shown_manifest
        return await WorkflowRuns(self.session, self.account, manifest).get_page(before)

    async def read(self) -> schemas.WorkflowDetail:
        folder = await self.read_folder()
        file = folder.get_workflow(self.name)
        manifest = file.shown_manifest
        [row] = await self.list_rows([file])
        start = None
        operations = []
        if file.loaded and manifest.runs.on_demand:
            start = await self.get_start_page(manifest)
            operations = [
                Operation(
                    id=actions.get_start_operation(manifest),
                    method="POST",
                    path=f"/api/workflows/{self.name}/start",
                )
            ]
        runs = WorkflowRuns(self.session, self.account, manifest)
        last_inputs = await runs.get_last_inputs()
        next_cursor = None
        if len(row.runs) == RUNS_PAGE and await runs.list_before(row.runs[-1], 1):
            next_cursor = row.runs[-1].id
        next_runs = []
        # Druks runs no schedule of a file that it has not loaded.
        if row.schedule and file.loaded and not row.is_paused:
            next_runs = list_next_runs(row.schedule)
        if not self.account.is_admin:
            # Its folder has no Step file.
            folder = await ManifestFolder.read(follows_links=False)
        services = registry.service_registry.list_sign_in_services()
        questions = await self.session.scalars(
            select(Run.id)
            .where(Run.kind == self.name, Run.needs_answer_from(self.account))
            .order_by(Run.created_at.desc(), Run.id.desc())
        )
        run_count = (
            select(func.count())
            .select_from(Run)
            .where(Run.kind == self.name, Run.is_visible_to(self.account))
        )
        return schemas.WorkflowDetail(
            questions=list(questions),
            run_count=await self.session.scalar(run_count),
            **dict(row),
            **await runs.get_week(),
            start=start,
            operations=operations,
            sign_ins={
                entry.type: services[entry.type].title
                for entry in manifest.inputs
                if entry.type in services
            },
            last_inputs=last_inputs,
            **await runs.get_details(row.runs),
            next_cursor=next_cursor,
            step_files=file.list_step_files(folder.step_names),
            changed_at=file.changed_at,
            next_runs=next_runs,
            timezone=get_settings().timezone,
        )

    async def get_start_page(self, manifest: spec.Workflow) -> ui.Page:
        """The form that starts the workflow. A Workflow file has no app, so it has no
        records."""
        entries = actions.list_start_entries(manifest, records={})
        if any(entry.holds_rows_in_a_row(records={}) for entry in entries):
            block = ui.Text("Start it from Chat. A form cannot hold its inputs.")
        else:
            action = ui.Action(
                label=manifest.get_start_label(), operation=actions.get_start_operation(manifest)
            )
            fields = await FormFields(self.session, self.account).list_fields(entries)
            block = ui.Form(fields=fields, action=action)
        return ui.Page(manifest.get_label(), blocks=[block])


class WatcherReads:
    """What the Watchers page shows of the watchers of ``folder``, the one of
    ``ManifestFolder.check_all``."""

    def __init__(self, session: AsyncSession, folder: ManifestFolder) -> None:
        self.session = session
        self.folder = folder

    async def list_rows(self) -> list[schemas.WatcherRow]:
        """Each watcher of the folder and of the services, and each watcher that Druks polls
        until its next start although it has no file now, so that an admin can pause it."""
        targets = WorkflowMap(self.folder).list_event_targets()
        watchers = [file for file in self.folder.list_files(WatcherFile) if file.next_manifest]
        loaded = [file.name for file in watchers if file.loaded]
        polls = await self.read_latest_polls(loaded)
        authors = await self.read_schedule_overrides(loaded)
        services = {service.slug: service for service in registry.service_registry.declared()}
        rows = []
        for file in watchers:
            manifest = file.next_manifest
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
                row |= await self.get_schedule_facts(file.name, authors)
            rows.append(schemas.WatcherRow.model_validate(row))
        return rows

    async def get_schedule_facts(
        self, name: str, authors: dict[SettingsOverride, str | None]
    ) -> dict:
        """When Druks polls the loaded watcher ``name`` next, or who paused it. ``authors`` is
        what ``read_schedule_overrides`` gave."""
        overrides = {setting.key: setting for setting in authors}
        workflow = registry.get_workflow(name)
        schedule = await workflow.get_schedule(self.session, overrides=overrides)
        if await workflow.has_enabled_schedule(self.session, overrides=overrides):
            next_poll_at = next(iter(list_next_runs(schedule, limit=1)), None)
            return {"schedule": schedule, "next_poll_at": next_poll_at}
        pause = overrides[f"workflow:{name}:schedule_enabled"]
        return {
            "schedule": schedule,
            "is_paused": True,
            "paused_by": authors[pause],
            "paused_at": pause.updated_at,
        }

    async def read_schedule_overrides(self, names: list[str]) -> dict[SettingsOverride, str | None]:
        """Each override of the schedule or of the pause of one of ``names``, with the username
        of the account that set it."""
        keys = [
            f"workflow:{name}:{field}"
            for name in names
            for field in ("schedule", "schedule_enabled")
        ]
        settings = await self.session.execute(
            select(SettingsOverride, Account.username)
            .outerjoin(Account, Account.id == SettingsOverride.updated_by_account_id)
            .where(SettingsOverride.key.in_(keys))
        )
        return {setting: username for setting, username in settings}

    async def read_latest_polls(self, names: list[str]) -> dict[str, schemas.WatcherPoll]:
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
        rows = await self.session.execute(results)
        return {row.kind: schemas.WatcherPoll.model_validate(row) for row in rows}
