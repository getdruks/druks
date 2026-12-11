"""A person allows an agent to use a browser profile in their chats."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5f8a2c61e94"
down_revision: str | Sequence[str] | None = "c43baccf78c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "browser_permissions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "account_id",
            sa.String(),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            sa.String(),
            sa.ForeignKey("browser_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "agent_id", sa.String(), sa.ForeignKey("agents.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "browser_permissions_key",
        "browser_permissions",
        ["account_id", "profile_id", "agent_id"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    op.drop_table("browser_permissions")
