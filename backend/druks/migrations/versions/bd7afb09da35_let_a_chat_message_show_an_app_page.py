"""A chat message can show an app page. The message keeps the page's address, and the web
chat reads the page each time it draws the message."""

import sqlalchemy as sa
from alembic import op

revision = "bd7afb09da35"
down_revision = "3fe77df7738d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_messages", sa.Column("shown_page", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("chat_messages", "shown_page")
