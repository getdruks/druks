import asyncio
import os

import psycopg
import pytest
from dbos import DBOS
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat import constants, service
from druks.chat.enums import ConversationKind, MessageRole, MessageState
from druks.chat.models import Conversation
from druks.chat.workflows import ProposeLesson
from druks.database import configure_session, session_scope
from druks.durable.engine import configure_engine, get_dbos_client, init_dbos, launch, shutdown
from druks.models import Base
from druks.settings import Settings, configure_settings, get_settings
from druks.testing import init_db, worker_name
from sqlalchemy import NullPool, create_engine
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session

# The wait for a review is a delayed DBOS workflow. Only a launched engine on a database
# with real commits runs it, and only a second launch shows what a restart does to it.

PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DB = worker_name("druks_lesson_review_durable_test")
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DB}"
QUIET_SECONDS = 4


def _pg_up() -> bool:
    try:
        psycopg.connect(f"{PG_BASE}/postgres", connect_timeout=2).close()
        return True
    except psycopg.Error:
        return False


pytestmark = [
    pytest.mark.skipif(not _pg_up(), reason="test Postgres not reachable"),
    pytest.mark.asyncio(loop_scope="module"),
]


@pytest.fixture(scope="module", autouse=True)
async def engine():
    original_settings = get_settings()
    admin = psycopg.connect(f"{PG_BASE}/postgres", autocommit=True)
    admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
    admin.execute(f"CREATE DATABASE {DB}")
    admin.close()

    schema_engine = create_engine(URL)
    init_db(schema_engine)
    with Session(schema_engine) as session:
        session.add(Account(username="op@example.com", is_default=True))
        session.commit()
    schema_engine.dispose()
    created = create_async_engine(URL, poolclass=NullPool)
    configure_engine(created)
    configure_session(created)
    configure_settings(Settings(database_url=URL))  # pyright: ignore[reportCallIssue]
    # An earlier module can leave a client that it built on its own database.
    get_dbos_client.cache_clear()
    init_dbos()
    await launch()
    try:
        yield created
    finally:
        shutdown()
        await created.dispose()
        configure_settings(original_settings)


@pytest.fixture
def reviews(monkeypatch):
    """The reviews that start, each as its conversation and the message it reads up to."""
    started = []

    async def start(cls, *, subject, conversation_id, until_message_id):
        started.append((conversation_id, until_message_id))
        return "run"

    monkeypatch.setattr(ProposeLesson, "start", classmethod(start))
    monkeypatch.setattr(constants, "LESSON_REVIEW_QUIET_SECONDS", QUIET_SECONDS)
    return started


async def _conversation(engine, *, kind=ConversationKind.DEFAULT) -> Conversation:
    """A conversation of the operator with a saved agent, in which they asked and the agent
    answered."""
    async with session_scope(engine) as session:
        owner = await Account.get_default(session)
        # Each test has an agent of its own: agent names are unique.
        suffix = os.urandom(4).hex()
        agent = Agent(
            name=f"Release manager {suffix}",
            slug=f"release-manager-{suffix}",
            description="Releases apps.",
            instructions="Open the release pull request.",
            skills=[],
            harness="claude",
            model="anthropic/claude-opus-4-7",
            owner_id=owner.id,
            is_private=False,
        )
        session.add(agent)
        await session.flush()
        conversation = await Conversation.create(
            session, account_id=owner.id, body="Draft the notes.", agent_id=agent.id
        )
        conversation.kind = kind
        await conversation.create_message(
            session, "Here are the notes.", role=MessageRole.ASSISTANT
        )
        return conversation


async def _write(engine, conversation, body, role=MessageRole.USER, *, is_internal=False) -> str:
    async with session_scope(engine) as session:
        conversation = await session.get(Conversation, conversation.id)
        message = await conversation.create_message(
            session, body, role=role, is_internal=is_internal
        )
        return message.id


def _reviews_of(reviews, conversation) -> list[str]:
    """The messages that the reviews of the conversation read up to. A wait of an earlier
    test can end during a later one."""
    return [until for conversation_id, until in reviews if conversation_id == conversation.id]


async def _wait_for_review(reviews, conversation) -> None:
    deadline = asyncio.get_event_loop().time() + QUIET_SECONDS * 5
    while not _reviews_of(reviews, conversation) and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)


async def test_a_reply_gets_one_review_once_the_agent_answered_and_the_chat_went_quiet(
    engine, reviews, monkeypatch
):
    conversation = await _conversation(engine)
    await _write(engine, conversation, "No, write them in English.")
    # An earlier delivery of the same reply waits for its review already, and its wait
    # would end during the next turn.
    await service.queue_review(conversation.id)
    # The wait of the delivery is much longer than the turn. A slow machine must not end it.
    monkeypatch.setattr(constants, "LESSON_REVIEW_QUIET_SECONDS", QUIET_SECONDS * 3)
    answers = []

    async def acknowledge_messages(conversation_id):
        return True

    async def deliver_turns(conversation_id):
        await asyncio.sleep(QUIET_SECONDS * 1.25)
        answers.append(
            await _write(engine, conversation, "Here they are in English.", MessageRole.ASSISTANT)
        )

    monkeypatch.setattr(service, "acknowledge_messages", acknowledge_messages)
    monkeypatch.setattr(service, "deliver_turns", deliver_turns)

    handle = await DBOS.start_workflow_async(service.deliver, conversation.id)
    await handle.get_result()

    assert _reviews_of(reviews, conversation) == []
    await _wait_for_review(reviews, conversation)
    assert _reviews_of(reviews, conversation) == answers


async def test_a_new_message_starts_the_quiet_time_again(engine, reviews):
    conversation = await _conversation(engine)
    await _write(engine, conversation, "No, write them in English.")
    await service.queue_review(conversation.id)
    # Together the two waits pass the quiet time. Each leaves time for a slow machine.
    await asyncio.sleep(QUIET_SECONDS * 0.5)
    correction = await _write(engine, conversation, "Always write them in English.")
    await service.queue_review(conversation.id)
    await asyncio.sleep(QUIET_SECONDS * 0.6)

    assert _reviews_of(reviews, conversation) == []
    await _wait_for_review(reviews, conversation)
    assert _reviews_of(reviews, conversation) == [correction]


async def test_a_run_report_does_not_put_the_review_off(engine, reviews, monkeypatch):
    conversation = await _conversation(engine)
    await _write(engine, conversation, "No, write them in English.")
    answer = await _write(engine, conversation, "Here they are.", MessageRole.ASSISTANT)
    async with session_scope(engine) as session:
        for message in await (
            await session.get(Conversation, conversation.id)
        ).list_pending_messages(session):
            message.state = MessageState.REPLIED
    await service.queue_review(conversation.id)
    await asyncio.sleep(QUIET_SECONDS * 0.5)
    # Druks reports a run to the agent in a message of the person's role.
    await _write(engine, conversation, "The run finished.", is_internal=True)

    async def deliver_turns(conversation_id):
        await asyncio.sleep(QUIET_SECONDS * 0.75)
        await _write(engine, conversation, "The run is done.", MessageRole.ASSISTANT)

    monkeypatch.setattr(service, "deliver_turns", deliver_turns)
    handle = await DBOS.start_workflow_async(service.deliver, conversation.id)
    await handle.get_result()

    await _wait_for_review(reviews, conversation)
    assert _reviews_of(reviews, conversation) == [answer]


async def test_a_conversation_that_never_goes_quiet_gets_its_review_at_the_limit(
    engine, reviews, monkeypatch
):
    monkeypatch.setattr(constants, "LESSON_REVIEW_WAIT_LIMIT_SECONDS", QUIET_SECONDS * 1.5)
    conversation = await _conversation(engine)
    await _write(engine, conversation, "No, write them in English.")

    # Each wait restarts well within the quiet time, so only the limit ends it.
    for _ in range(8):
        await service.queue_review(conversation.id)
        await asyncio.sleep(QUIET_SECONDS * 0.5)
        if _reviews_of(reviews, conversation):
            break

    assert _reviews_of(reviews, conversation)


async def test_the_wait_survives_a_restart_and_a_recovered_delivery_waits_for_it_again(
    engine, reviews
):
    conversation = await _conversation(engine)
    until = await _write(engine, conversation, "No, write them in English.")
    await service.queue_review(conversation.id)

    shutdown()
    init_dbos()
    await launch()
    await service.queue_review(conversation.id)
    await _wait_for_review(reviews, conversation)
    # Room for a second review that should not come.
    await asyncio.sleep(QUIET_SECONDS)

    assert _reviews_of(reviews, conversation) == [until]


async def test_a_deleted_conversation_gets_no_review_after_its_wait(engine, reviews):
    conversation = await _conversation(engine)
    await _write(engine, conversation, "No, write them in English.")
    await service.queue_review(conversation.id)
    async with session_scope(engine) as session:
        (await session.get(Conversation, conversation.id)).deleted_at = Base.utc_now()
    await asyncio.sleep(QUIET_SECONDS * 3)

    assert _reviews_of(reviews, conversation) == []


async def test_a_preview_and_a_conversation_where_only_the_agent_wrote_get_no_review(
    engine, reviews
):
    preview = await _conversation(engine, kind=ConversationKind.PREVIEW)
    await _write(engine, preview, "No, write them in English.")
    reviewed = await _conversation(engine)
    async with session_scope(engine) as session:
        conversation = await session.get(Conversation, reviewed.id)
        conversation.reviewed_message_id = await conversation.get_newest_message_id(session)
    await _write(engine, reviewed, "The release is out.", role=MessageRole.ASSISTANT)
    # Druks reports a run to the agent in a message of the person's role.
    await _write(engine, reviewed, "The run finished.", is_internal=True)

    for conversation in (preview, reviewed):
        await service.queue_review(conversation.id)
    await asyncio.sleep(QUIET_SECONDS * 3)

    assert _reviews_of(reviews, preview) + _reviews_of(reviews, reviewed) == []
