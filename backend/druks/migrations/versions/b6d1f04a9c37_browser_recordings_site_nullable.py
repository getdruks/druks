"""A recording of a browser with no site has no site.

Revision ID: b6d1f04a9c37
Revises: 3c7b91df6a28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b6d1f04a9c37"
down_revision: str | Sequence[str] | None = "3c7b91df6a28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("browser_recordings", "site", nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM browser_recordings WHERE site IS NULL")
    op.alter_column("browser_recordings", "site", nullable=False)
