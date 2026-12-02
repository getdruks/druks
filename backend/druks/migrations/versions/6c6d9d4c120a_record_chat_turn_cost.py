"""Record the cost in dollars of each chat turn on its message."""

import sqlalchemy as sa
from alembic import op

revision = "6c6d9d4c120a"
down_revision = "b40c6579c723"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column("cost_usd", sa.Float(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("chat_messages", "cost_usd")
