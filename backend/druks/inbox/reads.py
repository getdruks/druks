from collections import Counter
from datetime import datetime

from sqlalchemy import Select, and_, case, func, null, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry, ui
from druks.accounts.models import Account
from druks.agents.enums import AgentKind
from druks.agents.models import Agent
from druks.app_server.inbox import read_page_counts, read_run_rows
from druks.browser.models import BrowserProfile
from druks.chat.enums import ConversationKind, ConversationSource
from druks.chat.models import Conversation, Message
from druks.chat.workflows import RunTask
from druks.durable.enums import RunState
from druks.durable.models import AgentCall, Artifact, Run
from druks.harnesses.providers import get_providers, provider_label
from druks.lessons.enums import LessonState
from druks.lessons.models import Lesson
from druks.manifests import pages, workflow_pages
from druks.notifications.models import Notification
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.skills.models import SkillCollection

from . import schemas


async def get_waiting_counts(session: AsyncSession, account: Account) -> schemas.WaitingCounts:
    owners = {workflow.kind: workflow.app for workflow in await account.list_usable_workflows()}
    current = Run.get_inbox_runs(account, list(owners))
    owner = case(owners, value=current.c.kind) if owners else null()
    waiting = (
        select(owner.label("app"), current.c.subject_type, current.c.subject_id)
        .where(current.c.state == RunState.PARKED)
        .cte()
    )
    app_files = {
        app.name: app
        for app in registry.iter_apps()
        if app.has_app_file and app.name in owners.values()
    }
    # Inbox counts every question for the caller, even on a row the caller cannot see.
    counts = [select(waiting.c.app, null().label("page"), func.count()).group_by(waiting.c.app)]
    app_servered = []
    # An App file gets its tile count from its pages. Each visible row counts once.
    for app in app_files.values():
        # The rows of an app of an app server are in another database.
        if app.app_server:
            app_servered.append(app)
            continue
        counts.extend(pages.list_page_count_queries(app, waiting, account))
    question_count = (
        Message.select_open_questions(account.id)
        .order_by(None)
        .with_only_columns(func.count(Message.id))
    )
    notice_count = Notification.select_open_notices(account).with_only_columns(
        func.count(Notification.id)
    )
    lesson_count = select_lesson_proposals(account).with_only_columns(func.count(Lesson.id))
    personal = select(
        question_count.scalar_subquery()
        + notice_count.scalar_subquery()
        + lesson_count.scalar_subquery()
    )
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

    if app_servered:
        subjects = {app.name: [] for app in app_servered}
        for app_name, subject_type, subject_id in await session.execute(
            select(waiting).where(waiting.c.app.in_(subjects))
        ):
            subjects[app_name].append({"subject_type": subject_type, "subject_id": subject_id})
        counted = await read_page_counts(session, app_servered, subjects, account)
        for app_name, page_counts in counted.items():
            by_page.update(page_counts)
            by_app[app_name] += sum(page_counts.values())

    return schemas.WaitingCounts(total=total, by_app=by_app, by_page=by_page)


async def list_workflow_questions(
    session: AsyncSession, account: Account
) -> list[schemas.InboxWorkflowQuestion]:
    current = Run.get_inbox_runs(account, await account.list_workflow_names())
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
            Conversation.id.label("conversation_id"),
        )
        .join(Run, Run.id == current.c.run_id)
        .outerjoin(Artifact, Artifact.agent_call_id == current.c.latest_call_id)
        # An approver can answer the question of a run whose chat is another person's.
        .outerjoin(
            Conversation,
            and_(
                Conversation.id == Run.conversation_id,
                Conversation.kind == ConversationKind.WORKFLOW,
                Conversation.source == ConversationSource.WEB,
                Conversation.is_active,
                Conversation.is_visible_to(account),
                Conversation.in_current_scope(),
            ),
        )
        .where(current.c.state == RunState.PARKED)
        .order_by(current.c.run_id.desc())
    )
    runs = (await session.execute(waiting)).all()
    app_server_rows = await read_run_rows(session, runs, account)
    subjects = await pages.list_subject_fields(runs, account, app_server_rows)
    questions = []
    for run, subject in zip(runs, subjects, strict=True):
        workflow = registry.get_workflow(run.kind)
        questions.append(
            schemas.InboxWorkflowQuestion.model_validate(
                {
                    **subject,
                    "run": run.run_id,
                    "app": workflow.app,
                    "asked_at": run.input_requested_at,
                    "app_changed_at": workflow.app
                    and registry.get_app(workflow.app).get_change_since(run.input_requested_at),
                    "unread_notification": run.unread_notification,
                    "conversation_id": run.conversation_id,
                    "title": subject["title"] or workflow.get_label(),
                    "question": run.question,
                    "subject_label": (
                        workflow.get_subject_label() if subject["subject_id"] else None
                    ),
                }
            )
        )
    return questions


async def list_chat_questions(
    session: AsyncSession, account: Account
) -> list[schemas.InboxChatQuestion]:
    questions = Message.select_open_questions(account.id).with_only_columns(
        Message.id,
        Message.conversation_id.label("conversation"),
        Message.created_at.label("asked_at"),
        Message.question["question"].as_string().label("title"),
    )
    return [
        schemas.InboxChatQuestion.model_validate(row) for row in await session.execute(questions)
    ]


def select_lesson_proposals(account: Account) -> Select:
    """The proposed lessons of the agents that the account can change. A proposal that a
    web chat of the account asks about is a chat question, not a second item."""
    asked = (
        Message.select_open_questions(account.id)
        .with_only_columns(Message.id)
        .where(Message.lesson_id == Lesson.id)
        .order_by(None)
    )
    proposals = (
        select(
            Lesson.id,
            Lesson.agent_id,
            Agent.name.label("agent_name"),
            Lesson.text,
            Account.username.label("corrected_by"),
            Lesson.created_at.label("asked_at"),
            Lesson.outside_read.is_not(None).label("is_flagged"),
            Lesson.replaces,
        )
        .join(Agent, Agent.id == Lesson.agent_id)
        .join(Account, Account.id == Lesson.corrected_by)
        .where(
            Lesson.state == LessonState.PROPOSED,
            Agent.is_active,
            Agent.kind == AgentKind.PUBLISHED,
            Agent.is_visible_to(account),
            ~asked.exists(),
        )
    )
    # Account.can_edit, as a filter.
    if not account.is_admin:
        proposals = proposals.where(Agent.owner_id == account.id)
    return proposals


async def list_lesson_proposals(
    session: AsyncSession, account: Account
) -> list[schemas.InboxLesson]:
    rows = await session.execute(select_lesson_proposals(account))
    return [schemas.InboxLesson.model_validate(row) for row in rows]


def join_logins(notices: Select) -> Select:
    """``notices``, each with the name of its login: the provider of the subscription, the
    service of the sign-in, or the site of the browser profile."""
    labels = {Audience.provider(provider.id): provider.label for provider in get_providers()}
    labels |= {
        Audience.service(service.slug): service.title for service in registry.service_registry.all()
    }
    # A service that the installation no longer loads has no title.
    slug = func.split_part(VaultSecret.audience, ":", 2)
    name = func.coalesce(BrowserProfile.site, case(labels, value=VaultSecret.audience, else_=slug))
    return (
        notices.outerjoin(VaultSecret, VaultSecret.id == Notification.subscription_id)
        .outerjoin(BrowserProfile, BrowserProfile.id == Notification.profile_id)
        .add_columns(name.label("login_label"))
    )


async def list_login_notices(session: AsyncSession, account: Account) -> list[schemas.InboxNotice]:
    notices = Notification.select_open_notices(account).with_only_columns(
        Notification.id,
        Notification.created_at.label("asked_at"),
        case((Notification.read_at.is_(None), Notification.id)).label("unread_notification"),
        Notification.reason,
        Notification.body,
        Notification.profile_id,
        VaultSecret.refresh_token_expires_at.label("login_expires_at"),
    )
    rows = await session.execute(join_logins(notices))
    return [schemas.InboxNotice.model_validate(row) for row in rows]


def select_workflow_updates(account: Account, names: list[str]) -> Select:
    """The failures that nothing has replaced, and the runs that wait for a quota."""
    current = Run.get_inbox_runs(account, names)
    waiting = and_(current.c.state == RunState.RUNNING, Run.phase == "waiting_for_quota")
    failed = and_(
        current.c.state.in_((RunState.FAILED, RunState.ORPHANED)),
        # ``get_inbox_runs`` gives only the current run of a row.
        or_(current.c.subject_id.is_not(None), ~Run.has_newer_start()),
    )
    reason = case((current.c.state == RunState.RUNNING, "run.quota_wait"), else_="run.failed")
    unread = Notification.get_unread_id(
        account,
        Notification.run_id == current.c.run_id,
        Notification.reason == reason,
    )
    return (
        select(
            Run,
            current.c.kind,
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


async def list_workflow_updates(
    session: AsyncSession, account: Account
) -> list[schemas.WorkflowUpdate]:
    statement = select_workflow_updates(account, await account.list_workflow_names())
    found = (await session.execute(statement)).all()
    app_server_rows = await read_run_rows(session, found, account)
    deleted = await pages.list_deleted_rows(found, app_server_rows)
    rows = [
        row
        for row in found
        # Nobody can act on the failure of a deleted row.
        if row.Run.is_running or (row.Run.app, row.subject_type, row.subject_id) not in deleted
    ]
    subjects = await pages.list_subject_fields(rows, account, app_server_rows)
    retryable = await Run.list_retryable_ids(session, [row.Run for row in rows], account)
    names_with_page = workflow_pages.list_names_with_page(account)
    failures = {
        row.kind: [row.Run]
        for row in rows
        if row.kind in names_with_page
        and row.Run.state == RunState.FAILED
        and row.Run.workflow.manifest.inputs
    }
    reconnects = await workflow_pages.list_reconnects(
        session, account, [registry.get_workflow(kind).manifest for kind in failures], failures
    )
    tasks = await RunTask.list_tasks([row.Run for row in rows])
    updates = []
    for row, subject in zip(rows, subjects, strict=True):
        run = row.Run
        if run.is_running:
            state = {"at": row.finished_at or run.updated_at, "resumes_at": run.phase_ends_at}
            if row.model:
                state["provider"] = await provider_label(session, row.model.partition("/")[0])
        else:
            state = {"at": run.updated_at, "failure": run.failure or row.last_error}
        updates.append(
            schemas.WorkflowUpdate.model_validate(
                {
                    **subject,
                    **state,
                    "run": run.id,
                    "workflow": run.kind if run.kind in names_with_page else None,
                    "started_at": run.created_at,
                    "started_by": run.started_by,
                    "app": run.app,
                    "title": subject["title"] or run.label,
                    "subject_label": (
                        run.workflow.get_subject_label() if subject["subject_id"] else None
                    ),
                    "unread_notification": row.unread_notification,
                    "reconnect": reconnects.get(run.kind),
                    "can_retry": run.id in retryable,
                    **tasks.get(run.id, {}),
                }
            )
        )
    return updates


async def list_finished_updates(
    session: AsyncSession, account: Account
) -> list[schemas.FinishedUpdate]:
    """Nothing else calls a person to the web chat of a workflow. The result thus stays in
    the Inbox until the person opens the chat."""
    results = await session.execute(Notification.select_unread_results(account))
    return [
        schemas.FinishedUpdate(
            id=notice, conversation=run.conversation_id, title=run.label, at=created_at
        )
        for notice, created_at, run in results
    ]


async def list_file_updates(session: AsyncSession, account: Account) -> list[schemas.FileUpdate]:
    files = await workflow_pages.list_files_to_fix(session, account)
    return [schemas.FileUpdate.model_validate(file) for file in files]


async def list_skill_updates(session: AsyncSession) -> list[schemas.SkillUpdate]:
    failures = await session.execute(SkillCollection.select_sync_failures())
    return [schemas.SkillUpdate.model_validate(row) for row in failures]


async def list_answers(
    session: AsyncSession, account: Account, *, before: tuple[datetime, str] | None, limit: int
) -> list[schemas.InboxAnswer]:
    names = await account.list_workflow_names()
    statement = Run.select_answers(account, names, before=before, limit=limit)
    rows = (await session.execute(statement)).all()
    app_server_rows = await read_run_rows(session, rows, account)
    subjects = await pages.list_subject_fields(rows, account, app_server_rows)
    answers = []
    for row, subject in zip(rows, subjects, strict=True):
        workflow = registry.get_workflow(row.kind)
        ask = row.ask
        context = ask.get("context")
        # A saved question must not offer the actions of its context again.
        if context and (stack := ui.Stack.from_context(context)):
            context = stack.to_markdown()
        answers.append(
            schemas.InboxAnswer.model_validate(
                {
                    **row._asdict(),
                    **subject,
                    "app": workflow.app,
                    # The item keeps the name that its row had at the answer.
                    "title": row.subject_key or workflow.get_label(),
                    "subject_label": workflow.get_subject_label(),
                    "question": ask.get("label"),
                    "context": context or None,
                    "questions": ask.get("questions", []),
                    "editable_texts": ask.get("editable_texts", []),
                    "is_approval": bool(ask.get("approves")) or row.action == "approve",
                    "answers": row.answers or {},
                    "changed_fields": row.changed_fields or {},
                }
            )
        )
    return answers


async def list_resolved_notices(
    session: AsyncSession, account: Account, *, before: tuple[datetime, str] | None, limit: int
) -> list[schemas.ResolvedNotice]:
    notices = Notification.select_resolved_notices(account, before=before, limit=limit)
    rows = await session.execute(join_logins(notices))
    return [schemas.ResolvedNotice.model_validate(row) for row in rows]
