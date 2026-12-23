"""Record the harness that ran each agent call."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4e7d2a9c813"
down_revision: str | Sequence[str] | None = "8f3c1a7d5e26"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_calls", sa.Column("harness", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_calls", "harness")
