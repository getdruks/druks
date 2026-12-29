from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from druks.agents.models import Agent
from druks.secrets.models import VaultSecret
from sqlalchemy import text


async def test_each_address_stays_with_its_agent_in_both_directions(druks_db):
    agent = Agent(
        name="Reception",
        slug="reception",
        description="",
        instructions="",
        skills=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        is_private=False,
    )
    number = VaultSecret(kind="session", audience="service:waha", secrets={})
    druks_db.add_all([agent, number])
    await druks_db.flush()
    migration = import_module("druks.migrations.versions.dc5cc853c9a9_agent_channels")

    def migrate(connection):
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            connection.execute(
                text("UPDATE agents SET channel_id = 'C1', number_id = :number WHERE id = :agent"),
                {"number": number.id, "agent": agent.id},
            )
            migration.upgrade()
            channels = connection.execute(
                text(
                    "SELECT agent_id, source, room_id, connection_id, instructions "
                    "FROM agent_channels ORDER BY source"
                )
            ).all()
            assert channels == [
                (agent.id, "slack", "C1", None, ""),
                (agent.id, "whatsapp", None, number.id, ""),
            ]
            migration.downgrade()
            assert connection.execute(
                text("SELECT channel_id, number_id FROM agents WHERE id = :agent"),
                {"agent": agent.id},
            ).one() == ("C1", number.id)

    await (await druks_db.connection()).run_sync(migrate)
