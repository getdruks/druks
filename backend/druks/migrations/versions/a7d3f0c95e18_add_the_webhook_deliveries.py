"""Keep the webhook deliveries that Druks accepted."""

import sqlalchemy as sa
from alembic import op

revision = "a7d3f0c95e18"
down_revision = "d2c84e6f9b15"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "webhook_deliveries",
        sa.Column("provider", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("webhook_deliveries")
