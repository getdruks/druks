"""Keep what the Inbox and the Watchers page read: who changed a setting, the login of a
notice with who signed in again, and the failed sync of a skill collection."""

import sqlalchemy as sa
from alembic import op

revision = "0f6da34e2b81"
down_revision = "d2b7f41c9e38"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "settings_overrides",
        sa.Column(
            "updated_by_account_id", sa.String(), sa.ForeignKey("accounts.id", ondelete="RESTRICT")
        ),
    )
    op.add_column("settings_overrides", sa.Column("updated_at", sa.DateTime(timezone=True)))
    op.add_column("skill_collections", sa.Column("sync_failure", sa.String()))
    op.add_column("skill_collections", sa.Column("sync_failed_at", sa.DateTime(timezone=True)))
    op.add_column(
        "notifications",
        sa.Column("subscription_id", sa.String(), sa.ForeignKey("vault.id", ondelete="RESTRICT")),
    )
    op.add_column(
        "notifications",
        sa.Column(
            "profile_id", sa.String(), sa.ForeignKey("browser_profiles.id", ondelete="RESTRICT")
        ),
    )
    op.add_column(
        "notifications",
        sa.Column("resolved_by", sa.String(), sa.ForeignKey("accounts.id", ondelete="RESTRICT")),
    )
    op.add_column("notifications", sa.Column("resolved_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("notifications", "resolved_at")
    op.drop_column("notifications", "resolved_by")
    op.drop_column("notifications", "profile_id")
    op.drop_column("notifications", "subscription_id")
    op.drop_column("skill_collections", "sync_failed_at")
    op.drop_column("skill_collections", "sync_failure")
    op.drop_column("settings_overrides", "updated_at")
    op.drop_column("settings_overrides", "updated_by_account_id")
