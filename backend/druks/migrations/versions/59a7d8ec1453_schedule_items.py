"""Keep the list of calls on a schedule and the row that started each run."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "59a7d8ec1453"
down_revision: str | Sequence[str] | None = "31ea29ba740f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "schedules", sa.Column("for_each", postgresql.JSONB(), server_default="[]", nullable=False)
    )
    op.add_column("durable_runs", sa.Column("schedule_item", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("durable_runs", "schedule_item")
    op.drop_column("schedules", "for_each")
