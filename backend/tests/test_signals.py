from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from druks import registry
from druks.apps.exceptions import SignalNotJson, SignalValueRefused, SubscriberDeclarationError
from druks.db import db_session
from druks.durable import deliveries, engine
from druks.registry import EventRegistry
from druks.signals import publish, subscribe
from druks.webhooks import WebhookEvent
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize
from sqlalchemy.ext.asyncio import AsyncSession


async def _note(body: str = "probe") -> Note:
    return await Note.create(body=body)


@pytest.mark.asyncio
async def test_subscriber_failure_propagates_to_the_publisher(monkeypatch):
    # The DBOS retry of a lifecycle step relies on publish failing loudly in a run; a
    # swallowed subscriber error would silently lose the event.
    monkeypatch.setattr(engine, "get_workflow_id", lambda: "run")

    @subscribe("test.subscriber_failure")
    async def boom(**_: object) -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await publish(AsyncSession(), "test.subscriber_failure")


@pytest.mark.parametrize("workflow_id", [None, "run"])
async def test_a_value_that_is_not_json_is_refused_where_it_is_published(monkeypatch, workflow_id):
    monkeypatch.setattr(engine, "get_workflow_id", lambda: workflow_id)
    received = []

    @subscribe("test.not_json")
    async def receive(**published: object) -> None:
        received.append(published)

    for value in (datetime.now(UTC), float("nan"), {1, 2}):
        with pytest.raises(SignalNotJson, match=r"test\.not_json"):
            await publish(AsyncSession(), "test.not_json", value=value)

    assert received == []


async def test_a_value_that_does_not_fit_its_event_is_refused_where_it_is_published(monkeypatch):
    events = EventRegistry()
    monkeypatch.setattr("druks.webhooks.base.event_registry", events)
    monkeypatch.setattr(registry, "event_registry", events)

    class Timed(WebhookEvent):
        name = "test.timed"

        at: datetime

    enqueue = AsyncMock()
    monkeypatch.setattr(deliveries, "enqueue", enqueue)
    session = AsyncSession()

    with pytest.raises(SignalValueRefused, match=r"'at' of the event 'test\.timed'"):
        await publish(session, "test.timed", at="yesterday")
    enqueue.assert_not_awaited()

    await publish(session, "test.timed", at=datetime(2027, 1, 2, tzinfo=UTC))
    enqueue.assert_awaited_once_with(session, "test.timed", {"at": "2027-01-02T00:00:00Z"})


@pytest.mark.asyncio
async def test_subject_subscriber_receives_the_row(druks_db):
    item = await _note()
    received = []

    @subscribe("test.subject_row", subject=Note)
    async def receive(*, subject: Note) -> None:
        received.append(subject)

    await publish(druks_db, "test.subject_row", subject=item.identity)

    assert received == [item]


@pytest.mark.asyncio
async def test_deleted_subject_skips_the_subscriber(druks_db):
    item = await _note()
    identity = item.identity
    received = []

    @subscribe("test.deleted_subject", subject=Note)
    async def receive(*, subject: Note) -> None:
        received.append(subject)

    await db_session().delete(item)
    await db_session().flush()
    await publish(druks_db, "test.deleted_subject", subject=identity)

    assert received == []


@pytest.mark.asyncio
async def test_another_subjects_event_skips_the_subscriber(druks_db):
    item = await _note()
    received = []

    @subscribe("test.other_subject", subject=Note)
    async def receive(*, subject: Note) -> None:
        received.append(subject)

    await publish(druks_db, "test.other_subject", subject={"type": "repo", "id": item.id})
    await publish(druks_db, "test.other_subject", subject=None)

    assert received == []


@pytest.mark.asyncio
async def test_a_subject_of_another_app_with_the_same_type_and_id_skips_the_subscriber(druks_db):
    item = await _note()
    received = []

    @subscribe("test.other_app", subject=Note)
    async def receive(*, subject: Note) -> None:
        received.append(subject)

    await publish(druks_db, "test.other_app", subject={**item.identity, "app": "notebook"})

    assert received == []


@pytest.mark.asyncio
async def test_workflow_filter_narrows_to_that_workflow(druks_db):
    # The body names the fact it came for; the kind it was matched on is routing,
    # so it never reaches the signature. Summarize declares its subject, so the
    # filter narrows to notes too and the body is handed the row.
    item = await _note()
    received = []

    @subscribe("test.workflow_filter", workflow=Summarize)
    async def receive(*, subject: Note, ticket: str, **_: object) -> None:
        received.append((subject, ticket))

    await publish(
        druks_db,
        "test.workflow_filter",
        kind="field_notes.other",
        subject=item.identity,
        ticket="ENG-1",
    )
    await publish(
        druks_db, "test.workflow_filter", kind=Summarize.kind, subject=None, ticket="ENG-2"
    )
    await publish(
        druks_db, "test.workflow_filter", kind=Summarize.kind, subject=item.identity, ticket="ENG-3"
    )

    assert received == [(item, "ENG-3")]


def test_a_workflows_subject_and_an_explicit_one_are_never_written_together():
    with pytest.raises(SubscriberDeclarationError, match="already declares"):

        @subscribe("test.both_spellings", workflow=Summarize, subject=Note)
        async def receive(*, subject: Note, **_: object) -> None: ...


def test_a_subject_filter_must_name_a_subject_class():
    with pytest.raises(SubscriberDeclarationError, match="not a Subject or StoredSubject"):

        @subscribe("test.not_a_subject", subject=Summarize)
        async def receive(**_: object) -> None: ...


def test_a_subscriber_asking_for_routing_fails_at_declaration():
    with pytest.raises(SubscriberDeclarationError, match=r"\['kind', 'run'\]"):

        @subscribe("test.routing_in_signature")
        async def receive(*, run: str, kind: str, **_: object) -> None: ...


async def test_a_run_resolves_its_subject_through_the_declaration(druks_db):
    item = await _note()
    workflow = Summarize()
    workflow._subject = item.identity

    assert await workflow.subject is item
