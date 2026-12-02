"""Keep deleted agents, conversations, and schedules."""

import sqlalchemy as sa
from alembic import op

revision = "91d4e7a6c2b8"
down_revision = "8d4e6f9a120b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("agents", "chat_conversations", "schedules"):
        op.add_column(table, sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "chat_messages_file_idx",
        "chat_messages",
        ["file"],
        postgresql_where=sa.text("file IS NOT NULL"),
    )
    op.create_index(
        "chat_conversations_session_file_idx",
        "chat_conversations",
        ["session_file"],
        postgresql_where=sa.text("session_file IS NOT NULL"),
    )
    op.drop_index("agents_name_lower_key", table_name="agents")
    op.create_index(
        "agents_name_lower_key",
        "agents",
        [sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("chat_conversations_user_idx", table_name="chat_conversations")
    op.create_index(
        "chat_conversations_user_idx",
        "chat_conversations",
        ["connection_id", "account_id", "user_id", "thread_id", "agent_id"],
        unique=True,
        postgresql_where=sa.text("connection_id IS NOT NULL AND deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.drop_index("chat_conversations_onboarding_idx", table_name="chat_conversations")
    op.create_index(
        "chat_conversations_onboarding_idx",
        "chat_conversations",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("is_onboarding AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    raise RuntimeError(
        "Soft deletion cannot be downgraded: retained rows can share names and conversation "
        "identities with active rows. Restore a database backup from before this migration."
    )
