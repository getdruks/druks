"""Give each agent channel its own instructions."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from uuid_utils import uuid7


revision: str = "dc5cc853c9a9"
down_revision: str | Sequence[str] | None = "ddab315beb4b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    channels = op.create_table(
        "agent_channels",
        sa.Column("agent_id", sa.String(), nullable=False),
        sa.Column(
            "source",
            sa.Enum(
                "web",
                "whatsapp",
                "slack",
                "msteams",
                "github",
                "call",
                "mcp",
                name="conversationsource",
                native_enum=False,
                create_constraint=True,
                length=64,
            ),
            nullable=False,
        ),
        sa.Column("room_id", sa.String(), nullable=True),
        sa.Column("connection_id", sa.String(), nullable=True),
        sa.Column("instructions", sa.Text(), server_default="", nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.CheckConstraint(
            "(source = 'slack' AND room_id IS NOT NULL AND connection_id IS NULL) OR "
            "(source <> 'slack' AND connection_id IS NOT NULL AND room_id IS NULL)",
            name="agent_channels_address_check",
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["connection_id"], ["vault.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_id", "source"),
        sa.UniqueConstraint("connection_id"),
        sa.UniqueConstraint("room_id"),
    )
    connection = op.get_bind()
    agents = connection.execute(
        sa.text(
            "SELECT id, channel_id, number_id FROM agents "
            "WHERE channel_id IS NOT NULL OR number_id IS NOT NULL"
        )
    )
    for agent_id, room_id, connection_id in agents:
        if room_id:
            connection.execute(
                channels.insert().values(
                    id=str(uuid7()), agent_id=agent_id, source="slack", room_id=room_id
                )
            )
        if connection_id:
            connection.execute(
                channels.insert().values(
                    id=str(uuid7()),
                    agent_id=agent_id,
                    source="whatsapp",
                    connection_id=connection_id,
                )
            )
    op.drop_constraint(op.f("agents_channel_id_key"), "agents", type_="unique")
    op.drop_constraint(op.f("agents_number_id_key"), "agents", type_="unique")
    op.drop_constraint(op.f("agents_number_id_fkey"), "agents", type_="foreignkey")
    op.drop_column("agents", "number_id")
    op.drop_column("agents", "channel_id")


def downgrade() -> None:
    op.add_column("agents", sa.Column("channel_id", sa.String(), nullable=True))
    op.add_column("agents", sa.Column("number_id", sa.String(), nullable=True))
    op.create_foreign_key(
        op.f("agents_number_id_fkey"), "agents", "vault", ["number_id"], ["id"], ondelete="RESTRICT"
    )
    op.create_unique_constraint(op.f("agents_number_id_key"), "agents", ["number_id"])
    op.create_unique_constraint(op.f("agents_channel_id_key"), "agents", ["channel_id"])
    op.execute("""
        UPDATE agents SET channel_id = room_id
        FROM agent_channels WHERE agents.id = agent_channels.agent_id AND source = 'slack'
    """)
    op.execute("""
        UPDATE agents SET number_id = connection_id
        FROM agent_channels WHERE agents.id = agent_channels.agent_id AND source = 'whatsapp'
    """)
    op.drop_table("agent_channels")
