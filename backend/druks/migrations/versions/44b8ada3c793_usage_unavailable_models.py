"""Keep the models that a provider reports as unavailable, each with the time that it is
available again."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "44b8ada3c793"
down_revision: str | Sequence[str] | None = "ee87e0a546bd"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "usage_scrapes",
        sa.Column("unavailable_models", postgresql.JSONB(), server_default="{}", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("usage_scrapes", "unavailable_models")
