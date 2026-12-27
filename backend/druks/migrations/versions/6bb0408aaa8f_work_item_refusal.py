"""A work item keeps the reason that its last dispatch started no build."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6bb0408aaa8f"
down_revision: str | Sequence[str] | None = "0f6da34e2b81"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("work_items", sa.Column("refusal", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("work_items", "refusal")
