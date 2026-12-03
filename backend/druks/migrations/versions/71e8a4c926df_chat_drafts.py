"""Keep each agent preview with its unsaved draft."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "71e8a4c926df"
down_revision = "91d4e7a6c2b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_conversations", sa.Column("draft_key", sa.String(), nullable=True))
    op.add_column(
        "chat_conversations", sa.Column("draft", postgresql.JSONB(none_as_null=True), nullable=True)
    )
    op.create_index(
        "chat_conversations_draft_idx",
        "chat_conversations",
        ["account_id", "draft_key"],
        unique=True,
        postgresql_where=sa.text("draft_key IS NOT NULL AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("chat_conversations_draft_idx", table_name="chat_conversations")
    op.drop_column("chat_conversations", "draft")
    op.drop_column("chat_conversations", "draft_key")
