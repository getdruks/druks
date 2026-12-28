"""A saved agent keeps the lessons that people taught it, one row each. A chat turn
records which accepted lessons it read. A chat message records the lesson that it
asks about, and a conversation the newest message that the last review of its agent's lessons
read."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a3f5c8e1d2b4"
down_revision = "0f6da34e2b81"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_lessons",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "agent_id",
            sa.String(),
            sa.ForeignKey("agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column(
            "replaces",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.String(),
            sa.ForeignKey("chat_conversations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "corrected_by",
            sa.String(),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "decided_by",
            sa.String(),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "retired_by",
            sa.String(),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_edited", sa.Boolean(), nullable=False),
        sa.Column("outside_read", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("agent_lessons_agent_idx", "agent_lessons", ["agent_id", "state"])
    op.add_column(
        "chat_messages",
        sa.Column(
            "lessons_used",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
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
    op.drop_index("chat_messages_lesson_idx", table_name="chat_messages")
    op.drop_column("chat_messages", "lesson_id")
    op.drop_column("chat_messages", "lessons_used")
    op.drop_index("agent_lessons_agent_idx", table_name="agent_lessons")
    op.drop_table("agent_lessons")
