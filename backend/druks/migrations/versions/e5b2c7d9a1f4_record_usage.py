"""Record the harness of each agent call, and the tokens and the end of each chat turn.

Revision ID: e5b2c7d9a1f4
Revises: 8f3c1a7d5e26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e5b2c7d9a1f4"
down_revision: str | Sequence[str] | None = "8f3c1a7d5e26"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_calls", sa.Column("harness", sa.String(), nullable=True))
    op.create_index("agent_calls_finished_idx", "agent_calls", ["finished_at"])

    op.add_column("chat_messages", sa.Column("token_usage", postgresql.JSONB(), nullable=True))
    op.add_column(
        "chat_messages", sa.Column("turn_finished_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        "chat_messages_turn_finished_idx",
        "chat_messages",
        ["turn_finished_at"],
        postgresql_where=sa.text("turn_finished_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("chat_messages_turn_finished_idx", table_name="chat_messages")
    op.drop_column("chat_messages", "turn_finished_at")
    op.drop_column("chat_messages", "token_usage")
    op.drop_index("agent_calls_finished_idx", table_name="agent_calls")
    op.drop_column("agent_calls", "harness")
