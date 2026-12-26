"""Keep who changed a setting and when."""

import sqlalchemy as sa
from alembic import op

revision = "0c264beb8d17"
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


def downgrade() -> None:
    op.drop_column("settings_overrides", "updated_at")
    op.drop_column("settings_overrides", "updated_by_account_id")
