"""A lesson records who retired it or rolled it back, and when."""

import sqlalchemy as sa
from alembic import op

revision = "b7d2e9f4a6c1"
down_revision = "a3f5c8e1d2b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_lessons",
        sa.Column(
            "retired_by",
            sa.String(),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.add_column(
        "agent_lessons", sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("agent_lessons", "retired_at")
    op.drop_column("agent_lessons", "retired_by")
