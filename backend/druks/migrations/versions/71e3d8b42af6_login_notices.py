"""Keep the login of a notice, and who ended its cause."""

import sqlalchemy as sa
from alembic import op

revision = "71e3d8b42af6"
down_revision = "0c264beb8d17"
branch_labels = None
depends_on = None


def upgrade() -> None:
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
    op.add_column("notifications", sa.Column("login_name", sa.String()))
    op.add_column("notifications", sa.Column("login_expires_at", sa.DateTime(timezone=True)))
    op.add_column(
        "notifications",
        sa.Column("closed_by", sa.String(), sa.ForeignKey("accounts.id", ondelete="RESTRICT")),
    )
    op.add_column("notifications", sa.Column("closed_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("notifications", "closed_at")
    op.drop_column("notifications", "closed_by")
    op.drop_column("notifications", "login_expires_at")
    op.drop_column("notifications", "login_name")
    op.drop_column("notifications", "profile_id")
    op.drop_column("notifications", "subscription_id")
