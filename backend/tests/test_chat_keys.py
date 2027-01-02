import pytest
from conftest import header_app
from druks.accounts.context import current_account_id, current_key_scope
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents.models import Agent
from druks.chat.constants import CHAT_KEY_NAME, CONVERSATION_HEADER
from druks.chat.models import Conversation, Reminder
from druks.chat.service import blocks_key
from druks.mcp.constants import BEARER_HEADER
from druks.mcp.enums import Toolkit
from druks.mcp.inbound import get_druks_account_token
from druks.redis import get_client
from druks.schedules.models import Schedule
from druks.testing import asgi_client

BLOCKS = {"blocks": '[Facts([Fact("Planted by", "Writer")], title="Note")]'}
NOT_FOUND = {"error": "HTTP_404", "detail": "Conversation not found."}


async def make_agent(druks_db, owner: Account, name: str) -> Agent:
    return await Agent.create(
        druks_db,
        owner=owner,
        name=name,
        description="Helps.",
        instructions="Help the person.",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        is_private=True,
    )


async def start_turn(druks_db, owner: Account, agent: Agent | None = None) -> Conversation:
    """A chat whose first message is delivered, so that a turn runs in it."""
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Hi", agent_id=agent.id if agent else None
    )
    await (await conversation.get_unanswered_message(druks_db)).mark_delivered(druks_db)
    return conversation


async def chat_key(druks_db, conversation: Conversation) -> dict:
    """The headers of a tool call from the box of ``conversation``."""
    key = await get_druks_account_token(
        druks_db,
        conversation.account_id,
        Toolkit.ALL,
        name=CHAT_KEY_NAME,
        scoped_to=conversation.scoped_to,
    )
    return {BEARER_HEADER: key.secrets["value"]}


@pytest.fixture
async def owner(druks_db):
    return await Account.get_or_create(druks_db, "owner@example.com")


@pytest.fixture
async def writer(druks_db, owner):
    return await make_agent(druks_db, owner, "Writer")


@pytest.fixture
async def shopper_chat(druks_db, owner):
    return await start_turn(druks_db, owner, await make_agent(druks_db, owner, "Shopper"))


async def test_a_chat_key_acts_only_in_the_chats_of_its_box(
    druks_db, tmp_path, owner, writer, shopper_chat
):
    writer_chat = await start_turn(druks_db, owner, writer)
    second_writer_chat = await start_turn(druks_db, owner, writer)
    bot_chat = await start_turn(druks_db, owner)
    writer_key = await chat_key(druks_db, writer_chat)
    bot_key = await chat_key(druks_db, bot_chat)
    _, own_token = await PersonalAccessToken.create(druks_db, account_id=owner.id, name="mine")
    await druks_db.commit()

    async def show(key: dict, conversation_id: str):
        return await client.put(
            "/api/apps/chat/blocks",
            json=BLOCKS,
            headers={**key, CONVERSATION_HEADER: conversation_id},
        )

    async with asgi_client(header_app(tmp_path)) as client:
        planted = await show(writer_key, shopper_chat.id)
        unknown = await show(writer_key, "no-such-chat")
        stored = await get_client().get(
            blocks_key(shopper_chat.id, (await shopper_chat.get_unanswered_message(druks_db)).id)
        )
        in_the_same_box = await show(writer_key, second_writer_chat.id)
        from_the_bot_box = [await show(bot_key, bot_chat.id), await show(bot_key, writer_chat.id)]
        with_no_box = await show({"Authorization": f"Bearer {own_token}"}, shopper_chat.id)

    # The chat of another box answers as a chat that does not exist.
    assert [(response.status_code, response.json()) for response in (planted, unknown)] == [
        (404, NOT_FOUND)
    ] * 2
    assert not stored
    assert in_the_same_box.status_code == 204
    assert [response.status_code for response in from_the_bot_box] == [204, 404]
    assert with_no_box.status_code == 204


async def test_a_chat_key_changes_no_reminder_or_schedule_of_another_box(
    druks_db, tmp_path, owner, writer, shopper_chat
):
    writer_chat = await start_turn(druks_db, owner, writer)
    second_writer_chat = await start_turn(druks_db, owner, writer)
    reminder = Reminder.create(
        druks_db, shopper_chat, owner, body="Buy milk", send_at=None, delay_seconds=300, cron=""
    )
    schedule = await Schedule.create(
        druks_db,
        account=owner,
        agent_id=shopper_chat.agent_id,
        conversation_id=shopper_chat.id,
        tool="list_schedules",
        arguments={},
        cron="0 9 * * *",
        tool_names=["list_schedules"],
    )
    headers = {**await chat_key(druks_db, writer_chat), CONVERSATION_HEADER: writer_chat.id}
    await druks_db.commit()
    nudge = {"body": "Stand up", "delay_seconds": 300}
    change = {"tool": "list_schedules", "arguments": {}, "for_each": [], "cron": "0 10 * * *"}

    async with asgi_client(header_app(tmp_path)) as client:
        refusals = [
            await client.post(
                "/api/apps/chat/reminders",
                json={**nudge, "conversation_id": shopper_chat.id},
                headers=headers,
            ),
            await client.delete(f"/api/apps/chat/reminders/{reminder.id}", headers=headers),
            await client.patch(
                f"/api/apps/chat/reminders/{reminder.id}",
                json={"cron": "0 9 * * 1"},
                headers=headers,
            ),
            await client.put(f"/api/schedules/{schedule.id}", json=change, headers=headers),
            await client.delete(f"/api/schedules/{schedule.id}", headers=headers),
        ]
        made = await client.post(
            "/api/apps/chat/reminders",
            json={**nudge, "conversation_id": second_writer_chat.id},
            headers=headers,
        )
        cancelled = await client.delete(
            f"/api/apps/chat/reminders/{made.json()['id']}", headers=headers
        )

    assert [response.status_code for response in refusals] == [404] * 5
    assert (made.status_code, cancelled.status_code) == (201, 204)
    assert [each.id for each in await Reminder.list_for_account(druks_db, owner.id)] == [
        reminder.id
    ]
    await druks_db.refresh(schedule)
    assert schedule.cron == "0 9 * * *"


@pytest.mark.parametrize("is_room", [False, True])
async def test_a_chat_key_lists_only_the_chats_of_its_box(
    druks_db, tmp_path, owner, writer, shopper_chat, is_room
):
    writer_chat = await start_turn(druks_db, owner, writer)
    Reminder.create(
        druks_db, shopper_chat, owner, body="Buy milk", send_at=None, delay_seconds=300, cron=""
    )
    if is_room:
        destination = {"source": "slack", "room_id": "C1"}
    else:
        destination = {"conversation_id": shopper_chat.id}
    await Schedule.create(
        druks_db,
        account=owner,
        agent_id=shopper_chat.agent_id,
        **destination,
        tool="list_schedules",
        arguments={},
        cron="0 9 * * *",
        tool_names=["list_schedules"],
    )
    headers = await chat_key(druks_db, writer_chat)
    await druks_db.commit()

    async with asgi_client(header_app(tmp_path)) as client:
        conversations, reminders, schedules = [
            (await client.get(path, headers=headers)).json()
            for path in (
                "/api/apps/chat/conversations",
                "/api/apps/chat/reminders",
                "/api/schedules",
            )
        ]

    assert [conversation["id"] for conversation in conversations] == [writer_chat.id]
    assert (reminders, schedules) == ([], [])


async def test_a_chat_key_does_not_limit_the_chats_of_another_account(druks_db, owner, writer):
    # A number's admin reaches the chats of the people who write to the number. Those
    # chats run in the boxes of the number's account.
    other = await Account.get_or_create(druks_db, "number@example.com")
    their_chat = await Conversation.create(
        druks_db, account_id=other.id, body="Hi", agent_id=writer.id
    )
    own_chat = await Conversation.create(
        druks_db, account_id=owner.id, body="Hi", agent_id=writer.id
    )
    # A request with the key of the owner's box for the Bot.
    account_token = current_account_id.set(owner.id)
    key_scope_token = current_key_scope.set("chat")
    try:
        found = [
            await Conversation.get_or_none(druks_db, chat.id) for chat in (their_chat, own_chat)
        ]
    finally:
        current_key_scope.reset(key_scope_token)
        current_account_id.reset(account_token)

    assert found == [their_chat, None]
