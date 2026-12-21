"""Keep what the models of a provider cost, to price a Codex call."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "5d3b8e1f7a42"
down_revision = "246eff3349d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "provider_catalogs",
        sa.Column(
            "prices",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("provider_catalogs", "prices")
