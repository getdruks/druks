"""Druks starts Set up Druks, a pinned conversation, for each new operator. A flag marks the
conversation, and an account has at most one."""

import sqlalchemy as sa
from alembic import op

revision = "b40c6579c723"
down_revision = "bd7afb09da35"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_conversations",
        sa.Column("is_onboarding", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_index(
        "chat_conversations_onboarding_idx",
        "chat_conversations",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("is_onboarding"),
    )


def downgrade() -> None:
    op.drop_index("chat_conversations_onboarding_idx", table_name="chat_conversations")
    op.drop_column("chat_conversations", "is_onboarding")
