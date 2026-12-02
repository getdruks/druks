"""Keep the schedule that started a run."""

import sqlalchemy as sa
from alembic import op

revision = "8d4e6f9a120b"
down_revision = "6c6d9d4c120a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("durable_runs", sa.Column("schedule_id", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("durable_runs", "schedule_id")
