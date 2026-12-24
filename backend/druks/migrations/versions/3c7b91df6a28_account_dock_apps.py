"""Keep the app order of each account in its dock.

Revision ID: 3c7b91df6a28
Revises: e5b2c7d9a1f4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "3c7b91df6a28"
down_revision: str | Sequence[str] | None = "e5b2c7d9a1f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("dock_apps", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("accounts", "dock_apps")
