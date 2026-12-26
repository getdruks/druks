"""Keep a failed sync on its collection and link each admin's notice to it."""

import sqlalchemy as sa
from alembic import op

revision = "0f6da34e2b81"
down_revision = "71e3d8b42af6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("skill_collections", sa.Column("sync_failure", sa.String()))
    op.add_column("skill_collections", sa.Column("sync_failed_at", sa.DateTime(timezone=True)))
    op.add_column(
        "notifications",
        sa.Column(
            "collection_id", sa.String(), sa.ForeignKey("skill_collections.id", ondelete="SET NULL")
        ),
    )


def downgrade() -> None:
    op.drop_column("notifications", "collection_id")
    op.drop_column("skill_collections", "sync_failed_at")
    op.drop_column("skill_collections", "sync_failure")
