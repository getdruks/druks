"""Keep the effort that a person chooses for an agent."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c398c3e0d156"
down_revision: str | Sequence[str] | None = "949f22116d68"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agents", sa.Column("effort", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("agents", "effort")
