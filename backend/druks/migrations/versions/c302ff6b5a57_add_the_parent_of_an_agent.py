"""An agent can be shown under one other agent on the Agents page."""

import sqlalchemy as sa
from alembic import op

revision = "c302ff6b5a57"
down_revision = "a3f5c8e1d2b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agents",
        sa.Column("parent_id", sa.String(), sa.ForeignKey("agents.id", ondelete="RESTRICT")),
    )


def downgrade() -> None:
    op.drop_column("agents", "parent_id")
