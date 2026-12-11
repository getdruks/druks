"""A project repo keeps the machine that the operator chose for its rig."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "91217beb8be6"
down_revision: str | Sequence[str] | None = "a7d41c9e52b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "project_repos",
        sa.Column("rig_machine", sa.String(), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("project_repos", "rig_machine")
