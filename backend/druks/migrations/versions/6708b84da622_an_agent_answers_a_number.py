"""A saved agent can answer the number of a public Bot. A number has at most one agent."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6708b84da622"
down_revision: str | Sequence[str] | None = "b4e8c1d7a392"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agents", sa.Column("number_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "agents_number_id_fkey",
        "agents",
        "vault",
        ["number_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint("agents_number_id_key", "agents", ["number_id"])


def downgrade() -> None:
    op.drop_constraint("agents_number_id_key", "agents", type_="unique")
    op.drop_constraint("agents_number_id_fkey", "agents", type_="foreignkey")
    op.drop_column("agents", "number_id")
