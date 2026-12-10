"""Keep where the script of a Watcher file stopped, for each vault row that it polls.

Revision ID: b7c3e9d2a614
Revises: 2ea19a205700
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b7c3e9d2a614"
down_revision: str | Sequence[str] | None = "2ea19a205700"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "watcher_positions",
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column(
            "secret_id",
            sa.String(),
            sa.ForeignKey("vault.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("position", postgresql.JSONB(), nullable=True),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("watcher_positions")
