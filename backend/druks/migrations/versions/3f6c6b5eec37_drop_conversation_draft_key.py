"""Find a preview by its draft agent, not by a key that the browser makes."""

import sqlalchemy as sa
from alembic import op

revision = "3f6c6b5eec37"
down_revision = "a0874cf514f9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("chat_conversations_draft_key_check", "chat_conversations")
    op.drop_index("chat_conversations_draft_idx", table_name="chat_conversations")
    op.drop_column("chat_conversations", "draft_key")


def downgrade() -> None:
    op.add_column("chat_conversations", sa.Column("draft_key", sa.String(), nullable=True))
    op.execute("UPDATE chat_conversations SET draft_key = id WHERE kind = 'preview'")
    op.create_index(
        "chat_conversations_draft_idx",
        "chat_conversations",
        ["account_id", "draft_key"],
        unique=True,
        postgresql_where=sa.text("draft_key IS NOT NULL AND deleted_at IS NULL"),
    )
    op.create_check_constraint(
        "chat_conversations_draft_key_check",
        "chat_conversations",
        "(kind = 'preview') = (draft_key IS NOT NULL)",
    )
