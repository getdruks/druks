"""Keep what a chat reply asks the person to start."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "ab83bf3027d6"
down_revision = "c47d0b9e52a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_messages", sa.Column("unconfirmed_starts", postgresql.JSONB(none_as_null=True))
    )


def downgrade() -> None:
    op.drop_column("chat_messages", "unconfirmed_starts")
