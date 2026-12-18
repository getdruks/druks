"""A conversation records the newest message that the last review of its agent's lessons
read."""

import sqlalchemy as sa
from alembic import op

revision = "d4e8a2c6f1b9"
down_revision = "c7d2e9f4a1b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_conversations",
        sa.Column(
            "reviewed_message_id",
            sa.String(),
            sa.ForeignKey(
                "chat_messages.id",
                ondelete="SET NULL",
                name="chat_conversations_reviewed_message_id_fkey",
            ),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("chat_conversations", "reviewed_message_id")
