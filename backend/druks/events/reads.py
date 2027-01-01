from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.durable.models import Artifact, Run
from druks.durable.schemas import get_display_label
from druks.events.feed import FeedDestinations
from druks.events.models import Event
from druks.registry import get_app, get_workflow

if TYPE_CHECKING:
    from druks.accounts.models import Account
    from druks.apps import App


async def list_topics(
    session: AsyncSession,
    app: str | None,
    *,
    apps: "Sequence[type[App]]",
    account: "Account | None",
) -> list[dict[str, str]]:
    statement = (
        Event.get_history(apps=apps, account=account, app=app)
        .with_only_columns(Event.app, Event.type)
        .distinct()
        .order_by(Event.app, Event.type)
    )
    return [{"app": owner, "topic": topic} for owner, topic in await session.execute(statement)]


async def get_destinations(session: AsyncSession, event: Event) -> FeedDestinations:
    """Whether the subject, run, and artifact that one Activity row recorded still exist."""
    has_subject = False
    if event.subject_id:
        has_subject = await get_app(event.app).has_subject(
            session, event.subject_type, event.subject_id
        )
    run_id = await session.scalar(select(Run.id).where(Run.id == event.payload.get("run")))
    artifact_id = await session.scalar(
        select(Artifact.id).where(Artifact.id == event.payload.get("artifact_id"))
    )
    return FeedDestinations(
        is_subject_available=has_subject,
        is_run_available=bool(run_id),
        is_artifact_available=bool(artifact_id),
    )


async def get_activity_for_subjects(
    session: AsyncSession,
    app: "type[App]",
    limits: dict[tuple[str, str], int],
    account: "Account | None",
) -> dict[tuple[str, str], list[dict]]:
    """What happened to each subject in ``limits``, newest first: at most as many entries
    as its limit, and none for a subject that ``account`` cannot see."""
    activity = {identity: [] for identity in limits}
    related_keys = await list_related_keys(app, list(limits), account)
    for identity, keys in related_keys.items():
        activity[identity] = await list_activity(session, app, identity, keys, limits[identity])
    return activity


async def list_related_keys(
    app: "type[App]", identities: Sequence[tuple[str, str]], account: "Account | None"
) -> dict[tuple[str, str], dict[tuple[str, str], str]]:
    """The key of each related subject, as ``list_related_subjects`` gives them, by its
    identity, for each subject of ``identities`` that ``account`` sees. A subject that it
    cannot see has no entry."""
    subject_classes = {subject.subject_type: subject for subject in app.subjects()}
    related_keys = {}
    for subject_type, subject_id in identities:
        # A page can name a subject of another app. This app has no facts about it.
        if subject_class := subject_classes.get(subject_type):
            subject = await subject_class.get_or_none(id=subject_id)
            if subject and subject.is_visible_to(account):
                related_keys[subject_type, subject_id] = {
                    (row.subject_type, str(row.id)): row.key
                    for row in await subject.list_related_subjects(account)
                }
    return related_keys


async def list_activity(
    session: AsyncSession,
    app: "type[App]",
    identity: tuple[str, str],
    related_keys: dict[tuple[str, str], str],
    limit: int,
) -> list[dict]:
    """The newest ``limit`` entries of the subject ``identity`` and of its related subjects.
    An entry of a related subject has its key and identity in ``row``."""
    entries = []
    statement = Event.select_activity(app.name, [identity, *related_keys], limit)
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
        if workflow := get_workflow(kind):
            entry["workflow_label"] = workflow.get_label()
            entry["subject_label"] = workflow.get_subject_label() or entry["subject_label"]
        subject = (event.subject_type, event.subject_id)
        if subject in related_keys:
            entry["row"] = {
                "key": related_keys[subject],
                "subject": {"subject_type": event.subject_type, "subject_id": event.subject_id},
            }
        entries.append(entry)
    return entries
