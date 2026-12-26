import asyncio
import contextlib
from collections import Counter, defaultdict
from datetime import datetime
from itertools import groupby
from operator import attrgetter
from pathlib import Path
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime
from sqlalchemy import and_, case, func, null, or_, select, union_all

from druks import ui
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.schemas import (
    ClosedNotice,
    DashboardReminder,
    DashboardSchedule,
    DashboardSchedules,
    DashboardWaitingCounts,
    FileUpdate,
    FinishedUpdate,
    InboxAnswer,
    InboxChatQuestion,
    InboxDonePage,
    InboxItem,
    InboxNotice,
    InboxUpdate,
    InboxWorkflowQuestion,
    ScheduledRun,
    SkillUpdate,
    WorkflowUpdate,
)
from druks.chat.channels.base import Channel
from druks.chat.models import Conversation, Message, Reminder
from druks.durable.dbos_state import latest_invocations
from druks.durable.engine import trigger_schedule
from druks.durable.enums import RunState
from druks.durable.exceptions import ScheduleUnavailable
from druks.durable.models import AgentCall, Artifact, Run
from druks.harnesses.providers import provider_label
from druks.manifests import actions, folder, spec, workflow_map, workflow_pages
from druks.manifests.pages import get_rows_by_identity, list_page_count_queries, list_parent_links
from druks.notifications.constants import RUN_FINISHED_REASON
from druks.notifications.models import Notification
from druks.registry import get_workflow, iter_apps, workflow_registry
from druks.schedules.models import Schedule
from druks.schedules.schemas import ScheduleResponse
from druks.schedules.service import get_details
from druks.settings import get_settings
from druks.skills.constants import SYNC_FAILED_REASON
from druks.skills.models import SkillCollection
from druks.teams.dependencies import require_schedule_access

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/waiting", response_model=DashboardWaitingCounts)
async def get_waiting_counts(
    session: SessionDep,
    response: Response,
    account: Account = Depends(current_account),
) -> DashboardWaitingCounts:
    response.headers["Cache-Control"] = "no-store"
    owners = {workflow.kind: workflow.app for workflow in await account.list_usable_workflows()}
    current = Run.get_dashboard_runs(account, list(owners))
    owner = case(owners, value=current.c.kind) if owners else null()
    waiting = (
        select(owner.label("app"), current.c.subject_type, current.c.subject_id)
        .where(current.c.state == RunState.PARKED)
        .cte()
    )
    app_files = {
        app.name: app for app in iter_apps() if app.has_app_file and app.name in owners.values()
    }
    # Inbox counts every question for the caller, even on a row the caller cannot see.
    counts = [select(waiting.c.app, null().label("page"), func.count()).group_by(waiting.c.app)]
    # An App file gets its tile count from its pages. Each visible row counts once.
    for app in app_files.values():
        counts.extend(list_page_count_queries(app, waiting, account))
    question_count = (
        Message.select_open_questions(account.id)
        .order_by(None)
        .with_only_columns(func.count(Message.id))
    )
    notice_count = Notification.select_open_notices(account).with_only_columns(
        func.count(Notification.id)
    )
    personal = select(question_count.scalar_subquery() + notice_count.scalar_subquery())
    total = (await session.execute(personal)).scalar_one()
    by_app: Counter[str] = Counter()
    by_page: Counter[str] = Counter()

    for app_name, page, count in await session.execute(union_all(*counts)):
        if page:
            by_page[page] += count
            by_app[app_name] += count
        else:
            total += count
            if app_name and app_name not in app_files:
                by_app[app_name] += count

    return DashboardWaitingCounts(total=total, by_app=by_app, by_page=by_page)


@router.get("/inbox", response_model=list[InboxItem])
async def list_inbox_items(
    session: SessionDep,
    response: Response,
    account: Account = Depends(current_account),
) -> list[InboxItem]:
    response.headers["Cache-Control"] = "no-store"
    workflows = {workflow.kind: workflow for workflow in await account.list_usable_workflows()}
    current = Run.get_dashboard_runs(account, list(workflows))
    unread = Notification.get_unread_id(
        account,
        Notification.reason == "gate.parked",
        Notification.run_id == current.c.run_id,
        Notification.run_parked_at == current.c.input_requested_at,
    )
    waiting = (
        select(
            current.c.run_id,
            current.c.kind,
            current.c.input_requested_at,
            func.coalesce(current.c.request_label, "Review: " + Artifact.title, "Review").label(
                "question"
            ),
            current.c.subject_type,
            current.c.subject_id,
            current.c.subject_key,
            unread.label("unread_notification"),
        )
        .outerjoin(Artifact, Artifact.agent_call_id == current.c.latest_call_id)
        .where(current.c.state == RunState.PARKED)
        .order_by(current.c.run_id.desc())
    )
    by_app = defaultdict(list)
    for run in await session.execute(waiting):
        by_app[workflows[run.kind].app].append(run)

    app_files = {app.name: app for app in iter_apps() if app.has_app_file}
    items: list[InboxItem] = []
    for name, runs in by_app.items():
        app = app_files.get(name)
        rows = {}
        if app:
            identities = [(run.subject_type, run.subject_id) for run in runs if run.subject_id]
            rows = await get_rows_by_identity(app, identities, account)

        for run in runs:
            workflow = workflows[run.kind]
            title = run.subject_key
            subject_id = run.subject_id
            parents = []
            if app and subject_id:
                # The row can change or disappear while its workflow waits.
                if row := rows.get((run.subject_type, subject_id)):
                    title = row.key
                    parents = await list_parent_links(app, row)
                else:
                    title = None
                    subject_id = None
            items.append(
                InboxWorkflowQuestion.model_validate(
                    {
                        "run": run.run_id,
                        "app": name,
                        "asked_at": run.input_requested_at,
                        "unread_notification": run.unread_notification,
                        "title": title or workflow.get_label(),
                        "question": run.question,
                        "subject_type": run.subject_type if subject_id else None,
                        "subject_id": subject_id,
                        "subject_label": workflow.get_subject_label() if subject_id else None,
                        "parents": parents,
                    }
                )
            )

    chats = Message.select_open_questions(account.id).with_only_columns(
        Message.id,
        Message.conversation_id.label("conversation"),
        Message.created_at.label("asked_at"),
        Message.question["question"].as_string().label("title"),
    )
    items.extend(InboxChatQuestion.model_validate(row) for row in await session.execute(chats))
    notices = Notification.select_open_notices(account).with_only_columns(
        Notification.id,
        Notification.created_at.label("asked_at"),
        case((Notification.read_at.is_(None), Notification.id)).label("unread_notification"),
        Notification.reason,
        Notification.body,
        Notification.login_name,
        Notification.login_expires_at,
        Notification.profile_id,
    )
    items.extend(InboxNotice.model_validate(row) for row in await session.execute(notices))
    return sorted(items, key=attrgetter("asked_at"), reverse=True)


@router.get("/done", response_model=InboxDonePage)
async def list_done(
    session: SessionDep,
    response: Response,
    account: Account = Depends(current_account),
    before: AwareDatetime | None = None,
    before_id: str | None = None,
    limit: int = Query(30, ge=1, le=100),
) -> InboxDonePage:
    response.headers["Cache-Control"] = "no-store"
    if bool(before) != bool(before_id):
        raise HTTPException(422, "Send both the time and the id of the last item.")
    cursor = (before, before_id) if before and before_id else None
    workflows = {workflow.kind: workflow for workflow in await account.list_usable_workflows()}
    answers = Run.select_answers(account, list(workflows), cursor, limit + 1)
    notices = Notification.select_closed_notices(account, cursor, limit + 1)
    items: list[InboxAnswer | ClosedNotice] = [
        ClosedNotice.model_validate(row) for row in await session.execute(notices)
    ]
    by_app = defaultdict(list)
    for row in await session.execute(answers):
        by_app[workflows[row.kind].app].append(row)
    app_files = {app.name: app for app in iter_apps() if app.has_app_file}
    for name, answered in by_app.items():
        app = app_files.get(name)
        rows = {}
        if app:
            identities = [(row.subject_type, row.subject_id) for row in answered if row.subject_id]
            rows = await get_rows_by_identity(app, identities, account)
        for row in answered:
            workflow = workflows[row.kind]
            subject_id = row.subject_id
            parents = []
            if app and subject_id:
                # The row can disappear after the answer. The item keeps the name it had.
                if subject := rows.get((row.subject_type, subject_id)):
                    parents = await list_parent_links(app, subject)
                else:
                    subject_id = None
            ask = row.ask
            context = ask.get("context")
            # A saved question must not offer the actions of its context again.
            if context and (stack := ui.Stack.from_context(context)):
                context = stack.to_markdown()
            items.append(
                InboxAnswer.model_validate(
                    {
                        **row._asdict(),
                        "app": name,
                        "title": row.subject_key or workflow.get_label(),
                        "subject_type": row.subject_type if subject_id else None,
                        "subject_id": subject_id,
                        "subject_label": workflow.get_subject_label(),
                        "parents": parents,
                        "question": ask.get("label"),
                        "context": context or None,
                        "questions": ask.get("questions", []),
                        "editable_texts": ask.get("editable_texts", []),
                        "is_approval": bool(ask.get("approves")) or row.action == "approve",
                        "answers": row.answers or {},
                    }
                )
            )
    items.sort(key=attrgetter("done_at", "id"), reverse=True)
    return InboxDonePage.model_validate({"items": items[:limit], "has_more": len(items) > limit})


@router.get("/updates", response_model=list[InboxUpdate])
async def list_updates(
    session: SessionDep,
    response: Response,
    account: Account = Depends(current_account),
) -> list[InboxUpdate]:
    response.headers["Cache-Control"] = "no-store"
    workflows = {workflow.kind: workflow for workflow in await account.list_usable_workflows()}
    current = Run.get_dashboard_runs(account, list(workflows))
    # A later start of a workflow with no row replaces its failure, whoever started it.
    latest = (
        select(Run.id)
        .where(Run.kind == current.c.kind, Run.is_visible_to(account))
        .order_by(Run.created_at.desc(), Run.id.desc())
        .limit(1)
        .correlate(current)
        .scalar_subquery()
    )
    waiting = and_(current.c.state == RunState.RUNNING, Run.phase == "waiting_for_quota")
    failed = and_(
        current.c.state.in_((RunState.FAILED, RunState.ORPHANED)),
        or_(current.c.subject_id.is_not(None), current.c.run_id == latest),
    )
    reason = case((current.c.state == RunState.RUNNING, "run.quota_wait"), else_="run.failed")
    unread = Notification.get_unread_id(
        account,
        Notification.run_id == current.c.run_id,
        Notification.reason == reason,
    )
    statement = (
        select(
            Run,
            current.c.subject_type,
            current.c.subject_id,
            current.c.subject_key,
            AgentCall.model,
            AgentCall.last_error,
            AgentCall.finished_at,
            unread.label("unread_notification"),
        )
        .select_from(Run)
        .join(current, current.c.run_id == Run.id)
        .outerjoin(AgentCall, AgentCall.id == current.c.latest_call_id)
        .where(or_(waiting, failed))
    )
    updates = (await session.execute(statement)).all()
    retryable = await Run.list_retryable_ids(session, [row.Run for row in updates], account)
    pages = {workflow.kind for workflow, _ in actions.list_workflow_files()}
    if account.is_admin:
        pages.update(
            kind for kind, workflow in workflows.items() if not workflow.app and workflow.manifest
        )
    failures = {
        row.Run.kind: [row.Run]
        for row in updates
        if row.Run.kind in pages
        and row.Run.state == RunState.FAILED
        and row.Run.workflow.manifest.inputs
    }
    reconnects = {}
    if failures:
        reconnects = await workflow_pages.list_reconnects(
            session, account, [workflows[kind].manifest for kind in failures], failures
        )

    by_app = defaultdict(list)
    for row in updates:
        by_app[row.Run.app].append(row)
    app_files = {app.name: app for app in iter_apps() if app.has_app_file}
    items: list[InboxUpdate] = []
    for name, entries in by_app.items():
        app = app_files.get(name)
        rows = {}
        if app:
            identities = [(row.subject_type, row.subject_id) for row in entries if row.subject_id]
            rows = await get_rows_by_identity(app, identities, account)
        for run, subject_type, subject_id, title, model, last_error, finished_at, notice in entries:
            parents = []
            if app and subject_id:
                # The row can change or disappear after its workflow fails.
                if row := rows.get((subject_type, subject_id)):
                    title = row.key
                    parents = await list_parent_links(app, row)
                else:
                    title = None
                    subject_id = None
            provider = None
            if run.is_running and model:
                provider = await provider_label(session, model.partition("/")[0])
            items.append(
                WorkflowUpdate.model_validate(
                    {
                        "run": run.id,
                        "workflow": run.kind if run.kind in pages else None,
                        "started_at": run.created_at,
                        "started_by": run.started_by,
                        "app": name,
                        "title": title or run.label,
                        "subject_type": subject_type if subject_id else None,
                        "subject_id": subject_id,
                        "parents": parents,
                        "at": (finished_at or run.updated_at) if run.is_running else run.updated_at,
                        "unread_notification": notice,
                        "failure": None if run.is_running else run.failure or last_error,
                        "reconnect": reconnects.get(run.kind),
                        "can_retry": run.id in retryable,
                        "provider": provider,
                        "resumes_at": run.phase_ends_at if run.is_running else None,
                    }
                )
            )

    # Nothing else calls a person to the web chat of a workflow. The result thus stays
    # here until the person opens the chat.
    finished = (
        select(Notification.id, Notification.created_at, Run)
        .join(Run, Run.id == Notification.run_id)
        .join(Conversation, Conversation.id == Run.conversation_id)
        .where(
            Notification.account_id == account.id,
            Notification.reason == RUN_FINISHED_REASON,
            Notification.read_at.is_(None),
            Conversation.is_active,
        )
    )
    for notice, at, run in await session.execute(finished):
        items.append(
            FinishedUpdate.model_validate(
                {"id": notice, "conversation": run.conversation_id, "title": run.label, "at": at}
            )
        )

    if account.is_admin:
        manifests, problems = await asyncio.to_thread(folder.read_manifest_files)
        identities = await asyncio.to_thread(folder.get_identities, problems)
        files = [
            (file, kind, spec.make_label(name or file.removesuffix(".yaml")), problems[file])
            for file, (kind, name) in identities.items()
        ]
        if any(
            part.kind == "Watcher" and not Path(file).is_absolute()
            for file, part in manifests.items()
        ):
            parts = await workflow_map.get_workflow_map(session, account)
            files.extend(
                (part.file, "Watcher", part.title, []) for part in parts.values() if part.is_idle
            )
        for file, kind, title, messages in files:
            items.append(
                FileUpdate.model_validate(
                    {
                        "file": file,
                        "kind": kind,
                        "title": title,
                        "at": folder.get_changed_at(file),
                        "problems": messages,
                    }
                )
            )
        unread_sync = Notification.get_unread_id(
            account,
            Notification.reason == SYNC_FAILED_REASON,
            Notification.collection_id == SkillCollection.id,
        )
        collections = select(
            SkillCollection.id.label("collection"),
            SkillCollection.name.label("title"),
            SkillCollection.sync_failed_at.label("at"),
            SkillCollection.sync_failure,
            unread_sync.label("unread_notification"),
        ).where(SkillCollection.sync_failure.is_not(None))
        items.extend(SkillUpdate.model_validate(row) for row in await session.execute(collections))
    return sorted(items, key=attrgetter("at"), reverse=True)


@router.get("/schedules", response_model=DashboardSchedules)
async def list_current_schedules(
    request: Request,
    session: SessionDep,
    response: Response,
    account: Account = Depends(current_account),
) -> DashboardSchedules:
    """The configured cadence and the recorded invocations of each schedule, not the
    health of the scheduler. The poll of a watcher is not in the list."""
    response.headers["Cache-Control"] = "no-store"
    timezone = get_settings().timezone
    usable = [
        workflow for app in await account.list_usable_apps() for workflow in app.workflows.all()
    ]
    declared = [
        workflow
        for workflow in [*usable, *workflow_registry.all()]
        if workflow.every and "watcher" not in vars(workflow)
    ]
    schedules = await Schedule.list_for_account(session, account.id)
    rooms = await Channel.list_room_names([schedule.conversation for schedule in schedules])
    states = await Schedule.list_enabled(schedules)
    history = await session.execute(
        latest_invocations(
            [workflow.kind for workflow in declared]
            + [schedule.schedule_name for schedule in schedules],
            limit=8,
        )
    )
    runs = {
        name: [ScheduledRun.model_validate(row) for row in group]
        for name, group in groupby(history.all(), key=attrgetter("schedule_name"))
    }
    now = datetime.now(ZoneInfo(timezone))
    rows = []
    for workflow in declared:
        cron = await workflow.get_schedule(session)
        is_enabled = await workflow.has_enabled_schedule(session)
        next_run_at = None
        if cron and is_enabled:
            with contextlib.suppress(CroniterBadDateError):
                next_run_at = croniter(cron, now, second_at_beginning=True).get_next(datetime)
        rows.append(
            DashboardSchedule(
                app=workflow.app,
                kind=workflow.kind,
                cron=cron,
                default_cron=workflow.every,
                enabled=is_enabled,
                timezone=timezone,
                next_run_at=next_run_at,
                runs=runs.get(workflow.kind, []),
            )
        )
    return DashboardSchedules(
        rows=rows,
        schedules=[
            {
                **ScheduleResponse.model_validate(schedule).model_dump(),
                "agent": schedule.conversation.agent.name if schedule.conversation.agent else None,
                "channel": schedule.conversation.channel_title,
                "timezone": schedule.account.local_timezone,
                **get_details(schedule, account, request.app.state.tool_parameters),
                "room": rooms.get(schedule.conversation_id),
                "next_run_at": schedule.next_run_at if states[schedule.schedule_name] else None,
                "is_enabled": states[schedule.schedule_name],
                "runs": runs.get(schedule.schedule_name, []),
            }
            for schedule in schedules
        ],
        reminders=[
            DashboardReminder.model_validate(reminder)
            for reminder in await Reminder.list_for_account(session, account.id)
        ],
    )


@router.post(
    "/schedules/{kind}/run",
    status_code=202,
    dependencies=[Depends(require_schedule_access)],
)
async def run_schedule(kind: str) -> dict[str, str | None]:
    workflow = get_workflow(kind)
    if not workflow or not workflow.every:
        raise HTTPException(404, "The schedule does not exist. Select a declared schedule.")
    try:
        tick = await trigger_schedule(kind)
    except ScheduleUnavailable as error:
        raise HTTPException(503, str(error)) from error
    if workflow.dispatch:
        # dispatch() starts the runs. The tick is none of them.
        return {"run": None}
    return {"run": tick}
