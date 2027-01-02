"""A process keeps its own pointer to the release that it runs, so no row says when a worker
last started with a release."""

import sqlalchemy as sa
from alembic import op

revision = "f4a7c92d1e08"
down_revision = "a7d3f0c95e18"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("releases", "activated_at")


def downgrade() -> None:
    op.add_column("releases", sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True))
