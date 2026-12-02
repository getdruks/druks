"""Mark what a conversation is for with one kind, not a flag for each."""

import sqlalchemy as sa
from alembic import op

revision = "374ba383bafc"
down_revision = "71e8a4c926df"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_conversations",
        sa.Column("kind", sa.String(), server_default=sa.text("'default'"), nullable=False),
    )
    op.execute("UPDATE chat_conversations SET kind = 'schedule' WHERE is_internal")
    op.execute("UPDATE chat_conversations SET kind = 'onboarding' WHERE is_onboarding")
    op.execute("UPDATE chat_conversations SET kind = 'preview' WHERE draft_key IS NOT NULL")
    op.drop_index("chat_conversations_onboarding_idx", table_name="chat_conversations")
    op.drop_column("chat_conversations", "is_internal")
    op.drop_column("chat_conversations", "is_onboarding")
    op.create_index(
        "chat_conversations_onboarding_idx",
        "chat_conversations",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'onboarding' AND deleted_at IS NULL"),
    )
    op.create_check_constraint(
        "chat_conversations_draft_key_check",
        "chat_conversations",
        "(kind = 'preview') = (draft_key IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("chat_conversations_draft_key_check", "chat_conversations")
    op.drop_index("chat_conversations_onboarding_idx", table_name="chat_conversations")
    for flag in ("is_internal", "is_onboarding"):
        op.add_column(
            "chat_conversations",
            sa.Column(flag, sa.Boolean(), server_default=sa.text("false"), nullable=False),
        )
    op.execute(
        "UPDATE chat_conversations "
        "SET is_internal = (kind = 'schedule'), is_onboarding = (kind = 'onboarding')"
    )
    op.drop_column("chat_conversations", "kind")
    op.create_index(
        "chat_conversations_onboarding_idx",
        "chat_conversations",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("is_onboarding AND deleted_at IS NULL"),
    )
