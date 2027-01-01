from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.catalog import Catalog
from druks.durable.models import Artifact, Run
from druks.durable.schemas import get_display_label
from druks.events.feed import FeedDestinations
from druks.events.models import Event

if TYPE_CHECKING:
    from druks.accounts.models import Account
    from druks.apps import App
    from druks.catalog.records import AppRecord


async def list_topics(
    session: AsyncSession,
    app: str | None,
    *,
    apps: "Sequence[AppRecord]",
    account: "Account | None",
) -> list[dict[str, str]]:
    catalog = await Catalog.current(session)
    statement = (
        Event.get_history(apps=apps, account=account, catalog=catalog, app=app)
        .with_only_columns(Event.app, Event.type)
        .distinct()
        .order_by(Event.app, Event.type)
    )
    return [{"app": owner, "topic": topic} for owner, topic in await session.execute(statement)]


async def get_destinations(session: AsyncSession, event: Event) -> FeedDestinations:
    """Whether the subject, run, and artifact that one Activity row recorded still exist."""
    catalog = await Catalog.current(session)
    subjects = {
        (subject.app, subject.subject_type): subject for subject in catalog.subjects_of(event.app)
    }
    subject = subjects.get((event.subject_app, event.subject_type))
    is_subject_available = False
    if subject and event.subject_id:
        is_subject_available = await subject.has_row(session, event.subject_id, catalog)
    run_id = await session.scalar(select(Run.id).where(Run.id == event.payload.get("run")))
    artifact_id = await session.scalar(
        select(Artifact.id).where(Artifact.id == event.payload.get("artifact_id"))
    )
    return FeedDestinations(
        is_subject_available=is_subject_available,
        is_run_available=bool(run_id),
        is_artifact_available=bool(artifact_id),
    )


async def get_activity_for_subjects(
    session: AsyncSession,
    app: "type[App]",
    limits: dict[tuple[str, str, str], int],
    account: "Account | None",
) -> dict[tuple[str, str, str], list[dict]]:
    """What happened to each subject in ``limits``, newest first: at most as many entries
    as its limit, and none for a subject that ``account`` cannot see. A subject is the app
    that defines it, its type and its id. An entry of a related subject, as
    ``list_related_subjects`` gives them, has its key and identity in ``row``."""
    subject_classes = {
        (subject.subject_app, subject.subject_type): subject for subject in app.subjects()
    }
    workflows = (await Catalog.current(session)).workflows
    activity = {}
    for identity, limit in limits.items():
        subject_app, subject_type, subject_id = identity
        entries = activity[identity] = []
        # A page can name a subject that no workflow of this app runs on. This app has no
        # facts about it.
        subject_class = subject_classes.get((subject_app, subject_type))
        if not subject_class:
            continue
        subject = await subject_class.get_or_none(id=subject_id)
        if not subject or not subject.is_visible_to(account):
            continue
        related = {
            (row.subject_app, row.subject_type, str(row.id)): row
            for row in await subject.list_related_subjects(account)
        }
        statement = Event.select_activity(app.name, [identity, *related], limit)
        for event in await session.scalars(statement):
            kind = event.payload["kind"]
            entry = {
                "when": event.created_at.isoformat(),
                "topic": event.type,
                "facts": event.payload,
                "workflow_label": get_display_label(kind),
                "subject_label": get_display_label(event.subject_type),
            }
            # An old fact can outlive its workflow, or what its workflow was about.
            if workflow := workflows.get(kind):
                entry["workflow_label"] = workflow.label
                entry["subject_label"] = workflow.subject_label or entry["subject_label"]
            if row := related.get((event.subject_app, event.subject_type, event.subject_id)):
                entry["row"] = {
                    "key": row.key,
                    "subject": {
                        "subject_app": event.subject_app,
                        "subject_type": event.subject_type,
                        "subject_id": event.subject_id,
                    },
                }
            entries.append(entry)
    return activity
