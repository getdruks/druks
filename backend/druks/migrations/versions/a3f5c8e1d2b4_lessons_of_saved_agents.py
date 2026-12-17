"""A saved agent keeps the lessons that people taught it, one row each. An agent call and a
chat turn record which accepted lessons they read."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a3f5c8e1d2b4"
down_revision = "ab83bf3027d6"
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
        sa.Column("is_edited", sa.Boolean(), nullable=False),
        sa.Column("is_flagged", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("agent_lessons_agent_idx", "agent_lessons", ["agent_id", "state"])
    for table in ("agent_calls", "chat_messages"):
        op.add_column(
            table,
            sa.Column(
                "lessons",
                postgresql.JSONB(),
                server_default=sa.text("'[]'::jsonb"),
                nullable=False,
            ),
        )


def downgrade() -> None:
    for table in ("chat_messages", "agent_calls"):
        op.drop_column(table, "lessons")
    op.drop_index("agent_lessons_agent_idx", table_name="agent_lessons")
    op.drop_table("agent_lessons")
