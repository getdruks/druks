"""A chat reply keeps the harness that wrote it. The adapter of that harness gave the
reply's tool calls their shape."""

import sqlalchemy as sa
from alembic import op

revision = "85d1f13d8d84"
down_revision = "9ede97c0c4b0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_messages", sa.Column("harness", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("chat_messages", "harness")
