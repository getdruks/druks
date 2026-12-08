"""A work item keeps the blocker's PR that its branch follows, and the commit that its
branch sits on."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "2ea19a205700"
down_revision: str | Sequence[str] | None = "6708b84da622"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("work_items", sa.Column("base_pr_number", sa.Integer(), nullable=True))
    op.add_column("work_items", sa.Column("base_sha", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("work_items", "base_sha")
    op.drop_column("work_items", "base_pr_number")
