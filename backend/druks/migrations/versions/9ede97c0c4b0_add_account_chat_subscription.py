"""Add the subscription that a person chooses for their own chats with Chat.

Revision ID: 9ede97c0c4b0
Revises: 3f6c6b5eec37
"""

import sqlalchemy as sa
from alembic import op

revision: str = "9ede97c0c4b0"
down_revision: str | None = "3f6c6b5eec37"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("chat_subscription", sa.String(), nullable=True))
    op.create_check_constraint(
        "accounts_chat_subscription_allowed", "accounts", "chat_subscription IN ('anthropic', 'openai')"
    )


def downgrade() -> None:
    op.drop_constraint("accounts_chat_subscription_allowed", "accounts", type_="check")
    op.drop_column("accounts", "chat_subscription")
