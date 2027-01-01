from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat.enums import MessageRole
from druks.chat.models import Conversation
from sqlalchemy import text


async def test_the_upgrade_moves_a_room_schedule_to_its_room(druks_db):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    agent = Agent(
        name="Scout",
        slug="scout",
        description="",
        instructions="",
        skills=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        is_private=False,
    )
    druks_db.add(agent)
    await druks_db.flush()
    room = await Conversation.create(druks_db, account_id=owner.id, agent_id=agent.id)
    room.kind, room.source, room.thread_id = "schedule", "slack", "C1"
    await room.create_message(druks_db, "Report", role=MessageRole.ASSISTANT)
    chat = await Conversation.create(druks_db, account_id=owner.id, agent_id=agent.id)
    await chat.create_message(druks_db, "Run finished", is_internal=True)
    first = await chat.create_message(druks_db, "What happened?")
    await chat.create_message(druks_db, "Tell me more.")
    await druks_db.flush()
    migration = import_module("druks.migrations.versions.a92fd7c50b18_schedule_destination")

    def migrate(connection):
        connection.execute(text("DROP INDEX IF EXISTS durable_runs_schedule_idx"))
        connection.execute(text("ALTER TABLE chat_conversations DROP COLUMN IF EXISTS written_at"))
        connection.execute(
            text(
                "ALTER TABLE schedules DROP COLUMN agent_id, DROP COLUMN source, "
                "DROP COLUMN room_id, ALTER COLUMN conversation_id SET NOT NULL"
            )
        )
        connection.execute(
            text(
                "INSERT INTO schedules "
                "(id, account_id, conversation_id, tool, arguments, cron, created_at) "
                "VALUES (:id, :owner, :chat, 'list_schedules', '{}', '0 9 * * *', now())"
            ),
            [
                {"id": "room", "owner": owner.id, "chat": room.id},
                {"id": "chat", "owner": owner.id, "chat": chat.id},
            ],
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        assert connection.execute(
            text("SELECT agent_id, source, room_id, conversation_id FROM schedules ORDER BY id")
        ).all() == [(agent.id, None, None, chat.id), (agent.id, "slack", "C1", None)]
        # The conversation that stood for the room keeps its messages as a web chat.
        assert connection.execute(
            text(
                "SELECT kind, source, connection_id, thread_id, written_at "
                "FROM chat_conversations WHERE id = :id"
            ),
            {"id": room.id},
        ).one() == ("workflow", "web", None, "", None)
        assert (
            connection.scalar(
                text("SELECT written_at FROM chat_conversations WHERE id = :id"), {"id": chat.id}
            )
            == first.created_at
        )

    await (await druks_db.connection()).run_sync(migrate)
