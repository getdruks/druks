"""A browser profile belongs to one person, and its site is the key. The stored logins
from before are deleted: each person signs in again."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c43baccf78c6"
down_revision: str | Sequence[str] | None = "2edf45e42021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM browser_sessions")
    op.drop_constraint("browser_sessions_name_key", "browser_sessions", type_="unique")
    op.drop_column("browser_sessions", "name")
    op.add_column(
        "browser_sessions",
        sa.Column(
            "account_id",
            sa.String(),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
    )
    op.add_column("browser_sessions", sa.Column("is_shared", sa.Boolean(), nullable=False))
    op.add_column("browser_sessions", sa.Column("is_read_only", sa.Boolean(), nullable=False))
    op.add_column(
        "browser_sessions", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.drop_constraint("browser_sessions_status_check", "browser_sessions", type_="check")
    op.create_check_constraint(
        "browser_sessions_status_check",
        "browser_sessions",
        "status IN ('needs_login', 'ready', 'stale')",
    )
    op.create_check_constraint(
        "browser_sessions_site_lower_check", "browser_sessions", "site = lower(site)"
    )
    op.create_index(
        "browser_sessions_account_site_key",
        "browser_sessions",
        ["account_id", "site"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "browser_sessions_shared_site_key",
        "browser_sessions",
        ["site"],
        unique=True,
        postgresql_where=sa.text("is_shared AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    raise NotImplementedError(
        "Browser profiles cannot be downgraded: a site can have a profile for each person, "
        "and the old table keys one login by name. Restore a database backup from before "
        "this migration."
    )
