"""An account keeps the time when its person finished the step that Set up Druks requires:
a model that runs their chats. A person writes in Set up Druks only after that step, so
the first message of an account there gives the time for the accounts that Druks has."""

import sqlalchemy as sa
from alembic import op

revision = "7911e4f17272"
down_revision = "85d1f13d8d84"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "accounts", sa.Column("onboarded_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute(
        """
        UPDATE accounts SET onboarded_at = (
            SELECT min(chat_messages.created_at)
            FROM chat_messages
            JOIN chat_conversations ON chat_conversations.id = chat_messages.conversation_id
            WHERE chat_conversations.account_id = accounts.id
              AND chat_conversations.kind = 'onboarding'
              AND chat_messages.role = 'user'
        )
        """
    )


def downgrade() -> None:
    op.drop_column("accounts", "onboarded_at")
