"""Keep the apps that a guest can use on each channel."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "81dc565ffff9"
down_revision: str | Sequence[str] | None = "dc5cc853c9a9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "agent_channels",
        sa.Column(
            "guest_apps", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_column("agent_channels", "guest_apps")
