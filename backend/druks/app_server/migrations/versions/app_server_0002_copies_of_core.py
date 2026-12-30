"""copies of the accounts, the sign-ins and the files of core

Core sends the rows that a request names. A column that core does not send can be null. The
primary key is the only unique index, because two copies can come from different times.

Revision ID: app_server_0002
Revises: app_server_0001
Create Date: 2026-12-28 21:10:04.118203
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "app_server_0002"
down_revision: str | Sequence[str] | None = "app_server_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS citext")
    op.create_table(
        "accounts",
        sa.Column("username", postgresql.CITEXT(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=True),
        sa.Column("timezone", sa.String(), nullable=False),
        sa.Column("theme", sa.String(), nullable=True),
        sa.Column("notification_channel_id", sa.String(), nullable=True),
        sa.Column("chat_subscription", sa.String(), nullable=True),
        sa.Column("dock_apps", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("onboarded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "vault",
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), nullable=True),
        sa.Column("audience", sa.String(), nullable=False),
        sa.Column("header", sa.String(), nullable=True),
        # The model reads empty bytes as no secrets, and cannot read null.
        sa.Column("secrets", sa.LargeBinary(), server_default="", nullable=False),
        sa.Column("identity", postgresql.JSONB(), nullable=False),
        sa.Column("identity_status", sa.String(), nullable=True),
        sa.Column("identity_error", sa.String(), nullable=True),
        sa.Column("scopes", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("apps", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refresh_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_refreshed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(), nullable=True),
        sa.Column("id", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "files",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("content_type", sa.String(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("app", sa.String(), nullable=False),
        sa.Column("uploaded_by", sa.String(), nullable=True),
        # The apps database has no ``agent_calls``.
        sa.Column("agent_call_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["uploaded_by"], ["accounts.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("files")
    op.drop_table("vault")
    op.drop_table("accounts")
