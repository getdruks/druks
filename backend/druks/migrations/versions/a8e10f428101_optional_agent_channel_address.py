"""Let an agent channel wait for its address."""

from collections.abc import Sequence

from alembic import op

revision: str = "a8e10f428101"
down_revision: str | Sequence[str] | None = "81dc565ffff9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("agent_channels_address_check", "agent_channels", type_="check")
    op.create_check_constraint(
        "agent_channels_address_check",
        "agent_channels",
        "(source = 'slack' AND connection_id IS NULL) OR (source <> 'slack' AND room_id IS NULL)",
    )


def downgrade() -> None:
    op.execute("DELETE FROM agent_channels WHERE room_id IS NULL AND connection_id IS NULL")
    op.drop_constraint("agent_channels_address_check", "agent_channels", type_="check")
    op.create_check_constraint(
        "agent_channels_address_check",
        "agent_channels",
        "(source = 'slack' AND room_id IS NOT NULL AND connection_id IS NULL) OR "
        "(source <> 'slack' AND connection_id IS NOT NULL AND room_id IS NULL)",
    )
