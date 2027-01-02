from collections import Counter
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Select, and_, case, func, null, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.agents.enums import AgentKind
from druks.agents.models import Agent
from druks.browser.models import BrowserProfile
from druks.catalog import Catalog
from druks.catalog.records import WorkflowRecord
from druks.chat.enums import ConversationKind, ConversationSource
from druks.chat.models import Conversation, Message
from druks.chat.workflows import RunTask
from druks.durable.constants import CREDIT_WAIT_PHASE, QUOTA_WAIT_PHASE
from druks.durable.dbos_state import event_expression
from druks.durable.enums import RunState
from druks.durable.models import AgentCall, Artifact, Run
from druks.harnesses.providers import get_providers, provider_label
from druks.lessons.enums import LessonState
from druks.lessons.models import Lesson
from druks.manifests.questions import Question
from druks.manifests.workflow_pages import WorkflowReads, list_files_to_fix
from druks.notifications.constants import CREDIT_WAIT_REASON, QUOTA_WAIT_REASON
from druks.notifications.models import Notification
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.skills.models import SkillCollection

from . import schemas
from .rows import AppFileRows, list_subject_fields

# The phase of a run that waits, and the reason of the notification that tells of that wait.
_WAIT_REASONS = {
    QUOTA_WAIT_PHASE: QUOTA_WAIT_REASON,
    CREDIT_WAIT_PHASE: CREDIT_WAIT_REASON,
}


async def get_waiting_counts(session: AsyncSession, account: Account) -> schemas.WaitingCounts:
    catalog = await Catalog.current(session)
    workflows = await account.list_usable_workflows()
    owners = {workflow.kind: workflow.app for workflow in workflows}
    current = Run.get_inbox_runs(account, workflows, catalog)
    owner = case(owners, value=current.c.kind) if owners else null()
    waiting = (
        select(
            owner.label("app"),
            current.c.subject_app,
            current.c.subject_type,
            current.c.subject_id,
        )
        .where(current.c.state == RunState.PARKED)
        .cte()
    )
    app_files = {
        name: app
        for name, app in catalog.apps.items()
        if app.has_app_file and name in owners.values()
    }
    # Inbox counts every question for the caller, even on a row the caller cannot see.
    counts = [select(waiting.c.app, null().label("page"), func.count()).group_by(waiting.c.app)]
    # An App file gets its tile count from its pages. Each visible row counts once.
    for app in app_files.values():
        counts.extend(AppFileRows(app, catalog, account).list_page_count_queries(waiting))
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

    return schemas.WaitingCounts(total=total, by_app=by_app, by_page=by_page)


async def list_workflow_questions(
    session: AsyncSession, account: Account
) -> list[schemas.InboxWorkflowQuestion]:
    catalog = await Catalog.current(session)
    current = Run.get_inbox_runs(account, await account.list_usable_workflows(), catalog)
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
            Run,
            Artifact.title.label("artifact_title"),
            current.c.subject_app,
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
    subjects = await list_subject_fields(session, runs, account)
    questions = []
    for run, subject in zip(runs, subjects, strict=True):
        workflow = catalog.workflows[run.kind]
        question = "Review"
        if run.Run.input_request.get("label"):
            question = (await Question.read(session, run.Run)).words
        elif run.artifact_title:
            question = f"Review: {run.artifact_title}"
        questions.append(
            schemas.InboxWorkflowQuestion.model_validate(
                {
                    **subject,
                    "run": run.run_id,
                    "app": workflow.app,
                    "asked_at": run.input_requested_at,
                    "unread_notification": run.unread_notification,
                    "conversation_id": run.conversation_id,
                    "title": subject["title"] or workflow.label,
                    "question": question,
                    "subject_label": workflow.subject_label if subject["subject_id"] else None,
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


def join_logins(notices: Select, catalog: Catalog) -> Select:
    """``notices``, each with the name of its login: the provider of the subscription, the
    service of the sign-in, or the site of the browser profile."""
    labels = {Audience.provider(provider.id): provider.label for provider in get_providers()}
    labels |= {Audience.service(service.slug): service.title for service in catalog.list_services()}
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
    rows = await session.execute(join_logins(notices, await Catalog.current(session)))
    return [schemas.InboxNotice.model_validate(row) for row in rows]


def select_workflow_updates(
    account: Account, workflows: Sequence[WorkflowRecord], catalog: Catalog
) -> Select:
    """The failures that nothing has replaced, and the runs that wait for a quota or for
    credit on an API key."""
    current = Run.get_inbox_runs(account, workflows, catalog)
    waiting = and_(current.c.state == RunState.RUNNING, Run.phase.in_(_WAIT_REASONS))
    failed = and_(
        current.c.state.in_((RunState.FAILED, RunState.ORPHANED)),
        # ``get_inbox_runs`` gives only the current run of a row.
        or_(current.c.subject_id.is_not(None), ~Run.has_newer_start()),
    )
    reason = case(
        (current.c.state == RunState.RUNNING, case(_WAIT_REASONS, value=Run.phase)),
        else_="run.failed",
    )
    unread = Notification.get_unread_id(
        account,
        Notification.run_id == current.c.run_id,
        Notification.reason == reason,
    )
    return (
        select(
            Run,
            current.c.kind,
            current.c.subject_app,
            current.c.subject_type,
            current.c.subject_id,
            current.c.subject_key,
            AgentCall.last_error,
            event_expression(Run.id, "phase_model").label("phase_model"),
            event_expression(Run.id, "phase_started_at").label("phase_started_at"),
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
    catalog = await Catalog.current(session)
    workflows = await account.list_usable_workflows()
    statement = select_workflow_updates(account, workflows, catalog)
    rows = (await session.execute(statement)).all()
    subjects = await list_subject_fields(session, rows, account)
    retryable = await Run.list_retryable_ids(session, [row.Run for row in rows], account)
    reads = WorkflowReads(session, account, catalog)
    names_with_page = reads.names_with_page
    failures = {
        row.kind: [row.Run]
        for row in rows
        if row.kind in names_with_page
        and row.Run.state == RunState.FAILED
        and catalog.workflows[row.kind].manifest.inputs
    }
    reconnects = await reads.list_reconnects(
        [catalog.workflows[kind].manifest for kind in failures], failures
    )
    tasks = RunTask.list_tasks([row.Run for row in rows])
    updates = []
    for row, subject in zip(rows, subjects, strict=True):
        run = row.Run
        workflow = catalog.workflows[row.kind]
        if run.is_running:
            state = {"at": row.phase_started_at or run.updated_at, "phase": run.phase}
            # A run keeps the end of its last timed phase, and a wait for credit has none.
            if run.phase == QUOTA_WAIT_PHASE:
                state["resumes_at"] = run.phase_ends_at
            if row.phase_model:
                provider_id = row.phase_model.partition("/")[0]
                state["provider"] = await provider_label(session, provider_id)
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
                    "app": workflow.app,
                    "title": subject["title"] or workflow.label,
                    "subject_label": workflow.subject_label if subject["subject_id"] else None,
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
            id=notice,
            conversation=run.conversation_id,
            title=await run.get_label(),
            at=created_at,
        )
        for notice, created_at, run in results
    ]


async def list_file_updates(session: AsyncSession, account: Account) -> list[schemas.FileUpdate]:
    files = await list_files_to_fix(session, account)
    return [schemas.FileUpdate.model_validate(file) for file in files]


async def list_skill_updates(session: AsyncSession) -> list[schemas.SkillUpdate]:
    failures = await session.execute(SkillCollection.select_sync_failures())
    return [schemas.SkillUpdate.model_validate(row) for row in failures]


async def list_answers(
    session: AsyncSession, account: Account, *, before: tuple[datetime, str] | None, limit: int
) -> list[schemas.InboxAnswer]:
    workflows = await account.list_usable_workflows()
    catalog = await Catalog.current(session)
    statement = Run.select_answers(account, workflows, catalog, before=before, limit=limit)
    rows = (await session.execute(statement)).all()
    subjects = await list_subject_fields(session, rows, account)
    answers = []
    for row, subject in zip(rows, subjects, strict=True):
        workflow = catalog.workflows[row.kind]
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
                    "title": row.subject_key or workflow.label,
                    "subject_label": workflow.subject_label,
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
    rows = await session.execute(join_logins(notices, await Catalog.current(session)))
    return [schemas.ResolvedNotice.model_validate(row) for row in rows]
