"""Keep the model, the subscription and the token count of each chat turn, for the usage page."""

import sqlalchemy as sa
from alembic import op

revision = "246eff3349d5"
down_revision = "ab83bf3027d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column("token_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("chat_messages", sa.Column("model", sa.String()))
    op.add_column(
        "chat_messages",
        sa.Column("subscription_id", sa.String(), sa.ForeignKey("vault.id", ondelete="RESTRICT")),
    )
    op.create_index(
        "chat_messages_subscription_delivered_idx",
        "chat_messages",
        ["subscription_id", "delivered_at"],
        postgresql_where=sa.text("model IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("chat_messages_subscription_delivered_idx", table_name="chat_messages")
    op.drop_column("chat_messages", "subscription_id")
    op.drop_column("chat_messages", "model")
    op.drop_column("chat_messages", "token_count")
