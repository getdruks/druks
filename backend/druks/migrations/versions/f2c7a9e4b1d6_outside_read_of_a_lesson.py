"""A lesson keeps what its conversation read from outside the installation, which flags it,
in place of the flag alone. Nothing set the flag yet, so no row carries one. A lesson also
keeps the message that its review ended at."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f2c7a9e4b1d6"
down_revision = "e6b3c9d1a7f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_lessons",
        sa.Column("outside_read", postgresql.JSONB(), nullable=True),
    )
    op.drop_column("agent_lessons", "is_flagged")
    op.add_column(
        "agent_lessons",
        sa.Column(
            "reviewed_message_id",
            sa.String(),
            sa.ForeignKey(
                "chat_messages.id",
                ondelete="SET NULL",
                name="agent_lessons_reviewed_message_id_fkey",
            ),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("agent_lessons", "reviewed_message_id")
    op.add_column(
        "agent_lessons",
        sa.Column("is_flagged", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.execute("UPDATE agent_lessons SET is_flagged = outside_read IS NOT NULL")
    op.alter_column("agent_lessons", "is_flagged", server_default=None)
    op.drop_column("agent_lessons", "outside_read")
