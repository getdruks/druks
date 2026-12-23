"""Index when agent calls, chat turns and sandbox boxes ended, for the usage of the
installation.

Revision ID: c3f8a1d6e925
Revises: a6d2e9c4b371
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3f8a1d6e925"
down_revision: str | Sequence[str] | None = "a6d2e9c4b371"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("agent_calls_finished_idx", "agent_calls", ["finished_at"])
    op.create_index(
        "chat_messages_turn_finished_idx",
        "chat_messages",
        ["turn_finished_at"],
        postgresql_where=sa.text("turn_finished_at IS NOT NULL"),
    )
    op.create_index(
        "sandbox_boxes_end_idx", "sandbox_boxes", [sa.text("coalesce(ended_at, expires_at)")]
    )


def downgrade() -> None:
    op.drop_index("sandbox_boxes_end_idx", table_name="sandbox_boxes")
    op.drop_index("chat_messages_turn_finished_idx", table_name="chat_messages")
    op.drop_index("agent_calls_finished_idx", table_name="agent_calls")
