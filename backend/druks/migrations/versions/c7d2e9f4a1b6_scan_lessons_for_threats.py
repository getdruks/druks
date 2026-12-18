"""A lesson keeps the threats that the scan found when it was proposed. An agent call and a
chat turn record the accepted lessons that the scan kept out, with their threats."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c7d2e9f4a1b6"
down_revision = "b7d2e9f4a6c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_lessons",
        sa.Column(
            "threats",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    for table in ("agent_calls", "chat_messages"):
        op.add_column(
            table,
            sa.Column(
                "withheld_lessons",
                postgresql.JSONB(),
                server_default=sa.text("'{}'::jsonb"),
                nullable=False,
            ),
        )


def downgrade() -> None:
    for table in ("chat_messages", "agent_calls"):
        op.drop_column(table, "withheld_lessons")
    op.drop_column("agent_lessons", "threats")
