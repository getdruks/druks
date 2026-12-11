"""The table of stored browser state takes the name browser_profiles. A browser profile
belongs to one person, or to nobody as the shared profile of its site, and its site is
the key. The profiles from before are deleted: each person signs in again. A person
allows the agent of one chat to use a profile, for a time. A key can act in the chats of
one box only."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7a4c9b2d613"
down_revision: str | Sequence[str] | None = "2edf45e42021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM browser_sessions")
    op.rename_table("browser_sessions", "browser_profiles")
    op.execute(
        "ALTER TABLE browser_profiles "
        "RENAME CONSTRAINT browser_sessions_pkey TO browser_profiles_pkey"
    )
    op.execute(
        "ALTER TABLE browser_profiles RENAME CONSTRAINT "
        "browser_sessions_payload_format_check TO browser_profiles_payload_format_check"
    )
    op.drop_constraint("browser_sessions_name_key", "browser_profiles", type_="unique")
    op.drop_column("browser_profiles", "name")
    # A shared profile has no account.
    op.add_column(
        "browser_profiles",
        sa.Column(
            "account_id",
            sa.String(),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.add_column("browser_profiles", sa.Column("is_read_only", sa.Boolean(), nullable=False))
    op.add_column(
        "browser_profiles", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.drop_constraint("browser_sessions_status_check", "browser_profiles", type_="check")
    op.create_check_constraint(
        "browser_profiles_status_check",
        "browser_profiles",
        "status IN ('needs_login', 'ready', 'stale')",
    )
    op.create_check_constraint(
        "browser_profiles_site_lower_check", "browser_profiles", "site = lower(site)"
    )
    op.create_index(
        "browser_profiles_account_site_key",
        "browser_profiles",
        ["account_id", "site"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "browser_profiles_shared_site_key",
        "browser_profiles",
        ["site"],
        unique=True,
        postgresql_where=sa.text("account_id IS NULL AND deleted_at IS NULL"),
    )
    op.create_table(
        "browser_permissions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.String(),
            sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            sa.String(),
            sa.ForeignKey("browser_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "browser_permissions_key",
        "browser_permissions",
        ["conversation_id", "profile_id"],
        unique=True,
    )
    op.add_column("personal_access_tokens", sa.Column("scoped_to", sa.String(), nullable=True))
    # A key with one of these names is scoped to no box. Each box mints the key of its own
    # name at its next turn, and each schedule at its next call.
    op.execute(
        "UPDATE personal_access_tokens SET revoked_at = now() "
        "WHERE name IN ('druks.chat MCP', 'druks.schedules MCP') AND revoked_at IS NULL"
    )


def downgrade() -> None:
    raise NotImplementedError(
        "Browser profiles cannot be downgraded: a site can have a profile for each person, "
        "and the old table keys one profile by name. Restore a database backup from before "
        "this migration."
    )
