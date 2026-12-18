"""A chat message records the lesson of a saved agent that it asks the person about, or
tells the agent's owner of."""

import sqlalchemy as sa
from alembic import op

revision = "e6b3c9d1a7f2"
down_revision = "d4e8a2c6f1b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column(
            "lesson_id",
            sa.String(),
            sa.ForeignKey("agent_lessons.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "chat_messages_lesson_idx",
        "chat_messages",
        ["lesson_id"],
        postgresql_where=sa.text("lesson_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("chat_messages_lesson_idx", table_name="chat_messages")
    op.drop_column("chat_messages", "lesson_id")
