"""Keep the workflows that a person lets use a browser profile

Revision ID: e636dceb11da
Revises: c41e7a9d2b60
Create Date: 2026-12-25 20:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "e636dceb11da"
down_revision: str | Sequence[str] | None = "c41e7a9d2b60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "browser_profiles",
        sa.Column("workflows", postgresql.JSONB(), server_default="[]", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("browser_profiles", "workflows")
