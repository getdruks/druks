"""The message that a chat turn answered keeps the turn's tokens by kind and when the agent
settled."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "3e33592bfb79"
down_revision = "b4e7d2a9c813"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_messages", sa.Column("token_usage", postgresql.JSONB(), nullable=True))
    op.add_column(
        "chat_messages", sa.Column("turn_finished_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("chat_messages", "turn_finished_at")
    op.drop_column("chat_messages", "token_usage")
