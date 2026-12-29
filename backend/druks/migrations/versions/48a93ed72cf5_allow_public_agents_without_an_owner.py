"""Allow public agents without an owner.

Revision ID: 48a93ed72cf5
Revises: b8cb96c09748
"""

from collections.abc import Sequence

from alembic import op


revision: str = "48a93ed72cf5"
down_revision: str | Sequence[str] | None = "b8cb96c09748"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("agents", "owner_id", nullable=True)
    op.create_check_constraint(
        "agents_private_owner_check", "agents", "NOT is_private OR owner_id IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_constraint("agents_private_owner_check", "agents", type_="check")
    op.execute(
        "UPDATE agents SET owner_id = (SELECT id FROM accounts WHERE is_default) "
        "WHERE owner_id IS NULL"
    )
    op.alter_column("agents", "owner_id", nullable=False)
